#!/usr/bin/python3 -I
"""Encrypted backup of plans, notes, documents and unpushed commits.

  knowledge-backup.py run [--hook]        back up what changed (SessionEnd)
  knowledge-backup.py status [--hook]     warn when backups are not landing (SessionStart)
  knowledge-backup.py restore --into DIR  the private key on stdin, or typed at a hidden prompt
      [--from DIR] [--clone NAME=URL ...] when this machine has no backup-sources.json

Sources, recipient key and destination: ~/.claude-knowledge/backup-sources.json.
State (archive names and content hashes, never a path or content): ~/.claude-knowledge/state.json.

Rules this file keeps:
- Sources are only read. Git refs are copied into a throwaway repository, never written.
- Nothing is written unencrypted: the archive is streamed into `age`.
- An archive is never replaced or deleted.
- Content counts as stored only when Google Drive has given its archive a server id.
- A source that cannot be read is a failure, never "nothing changed".

Python 3.9, standard library only.
"""
import argparse
import contextlib
import ctypes
import datetime
import errno
import fcntl
import getpass
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import zlib

HOME = os.path.expanduser("~")
BASE = os.environ.get("KNOWLEDGE_BACKUP_HOME") or os.path.join(HOME, ".claude-knowledge")
CONFIG = os.path.join(BASE, "backup-sources.json")
STATE = os.path.join(BASE, "state.json")
TMP = os.path.join(BASE, "tmp")
LOCK = os.path.join(BASE, "lock")

ITEM_ID = "com.google.drivefs.item-id#S"
PENDING_LIMIT = 24 * 3600
STALE_LIMIT = 2 * 24 * 3600
SMALL = 1_000_000
CLOUD_ONLY = 0x40000000  # SF_DATALESS: the name is on this Mac, the content is not
KEY = re.compile(rb"AGE-SECRET-KEY-[0-9A-Z-]{20,}")

SKIP_DIRS = {".git", "node_modules", ".next", "dist", "build", "vendor", ".venv", "target", ".terraform"}
DOC_EXT = {".md", ".docx", ".pdf", ".xlsx", ".pptx"}
TEXT_EXT = {
    ".sh", ".bash", ".py", ".pl", ".js", ".mjs", ".ts", ".tsx", ".go", ".awk", ".jq", ".sql",
    ".txt", ".tsv", ".csv", ".tmpl", ".tpl", ".html", ".svg", ".patch", ".diff",
}
TEXT_FOLDERS = {"plans", "docs", "research", "reports"}
# The extension lists already leave out .env*, .pem, .key, *.tfstate and *.tfvars. This also
# refuses a secret-bearing name that carries an allowed extension, such as `.env.txt`.
NEVER = re.compile(r"^\.env|\.env\.|\.pem|\.p12|\.pfx|\.key\.|tfstate|tfvars|kubeconfig|^id_(rsa|ed25519)", re.I)


class Failure(Exception):
    """A backup problem with a message that is safe to show."""


def now():
    return int(time.time())


def stamp(seconds):
    return datetime.datetime.fromtimestamp(seconds).strftime("%Y-%m-%d %H:%M")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def write_private(path, text):
    handle, temporary = tempfile.mkstemp(dir=BASE, prefix=".state-")
    with os.fdopen(handle, "w") as out:
        out.write(text)
        out.flush()
        os.fsync(out.fileno())
    os.replace(temporary, path)


def load_config():
    try:
        with open(CONFIG) as source:
            config = json.load(source)
    except (OSError, ValueError) as error:
        raise Failure("cannot read %s (%s)" % (CONFIG, type(error).__name__))
    for key in ("recipient", "destination", "repositories", "folders"):
        if key not in config:
            raise Failure("%s has no %r" % (CONFIG, key))
    if not re.fullmatch(r"age1[0-9a-z]{20,}", config["recipient"]):
        raise Failure("the recipient is not an age public key (age1...)")
    return config


def load_state():
    if not os.path.exists(STATE):
        return {"archives": [], "last_run": None, "last_ok": None, "last_session_start": None}
    with open(STATE) as source:
        return json.load(source)


def save_state(state):
    write_private(STATE, json.dumps(state))


@contextlib.contextmanager
def locked(wait):
    handle = open(LOCK, "a")
    deadline = time.time() + wait
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except OSError:
            if time.time() >= deadline:
                handle.close()
                yield False
                return
            time.sleep(0.2)
    try:
        yield True
    finally:
        handle.close()


# ---------------------------------------------------------------- git


def git(repository, *arguments, stdin=None, check=True):
    environment = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    environment["GIT_OPTIONAL_LOCKS"] = "0"
    done = subprocess.run(
        ["git", "-C", repository, *arguments], input=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=environment,
    )
    if check and done.returncode != 0:
        reason = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise Failure("git %s failed in %s: %s" % (arguments[0], repository, reason[-1] if reason else "no message"))
    return done.stdout


def lines(data):
    return [line for line in data.decode("utf-8", "surrogateescape").splitlines() if line]


def worktrees(repository):
    found, current = [], {}
    for line in git(repository, "worktree", "list", "--porcelain").decode("utf-8", "surrogateescape").splitlines() + [""]:
        if not line:
            if current:
                found.append(current)
            current = {}
        else:
            key, _, value = line.partition(" ")
            current[key] = value
    return found


def snapshot_git(entry):
    """What this repository holds that its remote does not, as refs plus the commits behind them."""
    path = entry["path"]
    base = "refs/remotes/%s/%s" % (entry.get("remote", "origin"), entry.get("branch", "main"))
    refs = {}
    for line in lines(git(path, "for-each-ref", "--format=%(objectname) %(refname)")):
        name, ref = line.split(" ", 1)
        refs[ref] = name
    if base not in refs:
        raise Failure("%s has no %s" % (path, base))
    for index, tree in enumerate(worktrees(path)):
        if "HEAD" in tree and set(tree["HEAD"]) != {"0"}:
            label = re.sub(r"[^A-Za-z0-9_-]", "-", os.path.basename(tree["worktree"]))
            refs["refs/backup/worktrees/%d-%s" % (index, label)] = tree["HEAD"]
    # Only the newest stash is a ref; the older ones live in its reflog.
    if "refs/stash" in refs:
        for index, name in enumerate(lines(git(path, "reflog", "show", "--format=%H", "refs/stash"))):
            refs["refs/backup/stash/%d" % index] = name
    tips = "\n".join(sorted(set(refs.values()))).encode()
    remote_tips = [n for r, n in refs.items() if r.startswith("refs/remotes/")]
    exclude = ("\n".join("^" + n for n in sorted(set(remote_tips)))).encode()
    unpushed = sorted(lines(git(path, "rev-list", "--stdin", stdin=tips + b"\n" + exclude + b"\n")))
    shallow_file = lines(git(path, "rev-parse", "--path-format=absolute", "--git-path", "shallow"))[0]
    shallow = []
    if os.path.exists(shallow_file):
        with open(shallow_file) as source:
            shallow = source.read().split()
    return {
        "refs": refs, "base": refs[base], "unpushed": unpushed, "shallow": shallow,
        "fingerprint": sha256("\n".join(unpushed).encode()),
    }


def bundle(entry, snap, full):
    """A git bundle, made in a throwaway repository that borrows this one's objects."""
    objects = lines(git(entry["path"], "rev-parse", "--path-format=absolute", "--git-path", "objects"))[0]
    if full:
        chosen = snap["refs"]
    else:
        missing = set(snap["unpushed"])
        chosen = {r: n for r, n in snap["refs"].items() if n in missing}
    if not chosen:
        return b""
    with tempfile.TemporaryDirectory(dir=TMP) as scratch:
        git(TMP, "init", "-q", "--bare", scratch)
        os.makedirs(os.path.join(scratch, "objects", "info"), exist_ok=True)
        with open(os.path.join(scratch, "objects", "info", "alternates"), "w") as out:
            out.write(objects + "\n")
        if snap["shallow"]:
            with open(os.path.join(scratch, "shallow"), "w") as out:
                out.write("\n".join(snap["shallow"]) + "\n")
        commands = "".join("create %s %s\n" % (ref, name) for ref, name in sorted(chosen.items()))
        git(scratch, "update-ref", "--stdin", stdin=commands.encode("utf-8", "surrogateescape"))
        limits = [] if full else ["--not", snap["base"]]
        return git(scratch, "bundle", "create", "--quiet", "-", "--all", *limits)


# ---------------------------------------------------------------- files


def wanted(relative, name, size, whole):
    if NEVER.search(name):
        return False
    extension = os.path.splitext(name)[1].lower()
    if extension in DOC_EXT:
        return True
    if extension not in TEXT_EXT or size >= SMALL:
        return False
    return whole or bool(set(relative.lower().split(os.sep)[:-1]) & TEXT_FOLDERS)


def collect(roots):
    """[(sha, size, mtime, source, relative path)], {sha: absolute path}, [problems]."""
    rows, content, problems = [], {}, []
    others = {os.path.realpath(root) for _, root, _ in roots}
    for source, root, whole in roots:
        errors = []
        root = os.path.realpath(root)
        if not os.path.isdir(root):
            problems.append("%s: not a folder, or not readable" % source)
            continue
        for folder, folders, files in os.walk(root, onerror=errors.append):
            folders[:] = [
                f for f in folders
                if f not in SKIP_DIRS and os.path.join(folder, f) not in others
            ]
            for name in files:
                path = os.path.join(folder, name)
                relative = os.path.relpath(path, root)
                try:
                    info = os.lstat(path)
                    if not stat.S_ISREG(info.st_mode) or not wanted(relative, name, info.st_size, whole):
                        continue
                    with open(path, "rb") as opened:
                        data = opened.read()
                except FileNotFoundError:
                    continue  # removed by another session while we were walking
                except OSError as error:
                    errors.append(error)
                    continue
                digest = sha256(data)
                rows.append((digest, len(data), int(info.st_mtime), source, relative))
                content.setdefault(digest, path)
        real = [e for e in errors if not isinstance(e, FileNotFoundError)]
        if real:
            problems.append("%s: %d unreadable (%s)" % (source, len(real), type(real[0]).__name__))
    rows.sort(key=lambda row: (row[3], row[4]))
    return rows, content, problems


# ---------------------------------------------------------------- archives


def drive_id(path):
    done = subprocess.run(
        ["/usr/bin/xattr", "-p", ITEM_ID, path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )
    return done.returncode == 0 and bool(done.stdout.strip())


def refresh(state, destination):
    """Confirm uploads. Returns the archives that count as stored."""
    stored = []
    for archive in state["archives"]:
        path = os.path.join(destination, archive["name"])
        try:
            present = os.stat(path).st_size == archive["size"]
        except FileNotFoundError:
            present = False
        archive["present"] = present
        if present and not archive.get("uploaded") and drive_id(path):
            archive["uploaded"] = now()
        if present and archive.get("uploaded"):
            stored.append(archive)
    return stored


def write_archive(config, meta, manifest, content, wanted_blobs, bundles):
    age = config.get("age", "/opt/homebrew/bin/age")
    partial = os.path.join(TMP, "archive.partial")
    if os.path.exists(partial):
        os.unlink(partial)
    process = subprocess.Popen(
        [age, "--encrypt", "--recipient", config["recipient"], "--output", partial],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    )
    kept = []
    try:
        with tarfile.open(fileobj=process.stdin, mode="w|", format=tarfile.PAX_FORMAT) as tar:
            def add(name, data):
                # Bundles, Word and PDF files are compressed already; packing them again only costs time.
                sample = data[:65536]
                if len(zlib.compress(sample, 1)) < 0.8 * len(sample):
                    name, data = name + ".z", zlib.compress(data, 6)
                member = tarfile.TarInfo(name)
                member.size, member.mode, member.mtime = len(data), 0o600, meta["created"]
                tar.addfile(member, io.BytesIO(data))

            add("meta.json", json.dumps(meta).encode())
            add("manifest.jsonl", manifest)
            for name, data in bundles.items():
                add("bundles/%s.bundle" % name, data)
            for digest in wanted_blobs:
                try:
                    with open(content[digest], "rb") as source:
                        data = source.read()
                except FileNotFoundError:
                    continue
                if sha256(data) == digest:  # else it changed since the walk; the next run takes it
                    add("blobs/" + digest, data)
                    kept.append(digest)
        process.stdin.close()
    except BrokenPipeError:
        pass
    message = process.stderr.read().decode("utf-8", "replace").strip()
    if process.wait() != 0:
        raise Failure("age failed: %s" % (message.splitlines() or ["no message"])[0])
    with open(partial, "rb") as source:
        data = source.read()
    if not data.startswith(b"age-encryption.org/v1\n"):
        raise Failure("age did not write an encrypted file")
    return partial, len(data), sha256(data), kept


def run(hook):
    config = load_config()
    destination = config["destination"]
    began = time.time()
    with locked(15 if hook else 60) as mine:
        if not mine:
            print("another backup is running; it, or the next one, covers this session")
            return 0
        state = load_state()
        state["last_run"] = {"started": now(), "result": "running"}
        save_state(state)
        try:
            summary, problems = back_up(config, destination, state)
        except Failure as error:
            summary, problems = "", [str(error)]
        except Exception as error:  # noqa: BLE001  the state must say "failed", whatever happened
            summary, problems = "", ["unexpected %s" % type(error).__name__]
        state["last_run"].update(result="failed" if problems else "ok", ended=now(), problems=problems)
        if not problems:
            state["last_ok"] = now()
        save_state(state)
    print("%s%s (%.1f s)" % ("FAILED: " + "; ".join(problems) + ". " if problems else "OK: ", summary, time.time() - began))
    return 1 if problems else 0


def back_up(config, destination, state):
    os.makedirs(TMP, mode=0o700, exist_ok=True)
    for leftover in os.listdir(TMP):
        path = os.path.join(TMP, leftover)
        shutil.rmtree(path) if os.path.isdir(path) else os.unlink(path)
    try:
        os.listdir(destination)
    except OSError as error:
        raise Failure("the Google Drive folder cannot be read (%s)" % type(error).__name__)

    roots, snaps, problems = [], {}, []
    for entry in config["repositories"]:
        roots.append((entry["name"], entry["path"], False))
        try:
            for tree in worktrees(entry["path"])[1:]:
                if "prunable" not in tree:
                    name = entry["name"] + "@" + os.path.basename(tree["worktree"])
                    while name in [taken for taken, _, _ in roots]:
                        name += "-2"
                    roots.append((name, tree["worktree"], False))
            snaps[entry["name"]] = (entry, snapshot_git(entry))
        except (Failure, OSError) as error:
            problems.append("%s: %s" % (entry["name"], error if isinstance(error, Failure) else type(error).__name__))
    for entry in config["folders"]:
        roots.append((entry["name"], entry["path"], bool(entry.get("all_text"))))
    names = [name for name, _, _ in roots]
    if len(set(names)) != len(names):
        raise Failure("two sources have the same name")

    rows, content, unreadable = collect(roots)
    problems += unreadable
    if not rows:
        raise Failure("; ".join(problems) or "no document found in any source")
    manifest = "".join(
        json.dumps({"sha": r[0], "size": r[1], "mtime": r[2], "source": r[3], "path": r[4]}) + "\n" for r in rows
    ).encode()
    fingerprint = sha256(json.dumps(
        [[(r[0], r[3], r[4]) for r in rows], {n: s["fingerprint"] for n, (_, s) in snaps.items()}]
    ).encode())

    stored = refresh(state, destination)
    have = {digest for archive in stored for digest in archive["blobs"]}
    present = [a for a in state["archives"] if a["present"]]
    if present and present[-1]["fingerprint"] == fingerprint:
        waiting = "" if present[-1].get("uploaded") else "; the last archive is still uploading"
        return "nothing changed, %d files%s" % (len(rows), waiting), problems

    bundles, git_state, git_meta = {}, {}, {}
    for name, (entry, snap) in snaps.items():
        done = {a["git"][name]["fingerprint"] for a in stored if name in a["git"]}
        full = not any(a["git"].get(name, {}).get("full") for a in stored)
        git_meta[name] = {k: snap[k] for k in ("base", "unpushed", "shallow", "fingerprint")}
        if not full and snap["fingerprint"] in done:
            continue
        data = bundle(entry, snap, full)
        if data:
            bundles[name] = data
        git_state[name] = {"fingerprint": snap["fingerprint"], "full": full}

    created = now()
    label = datetime.datetime.utcfromtimestamp(created).strftime("%Y%m%dT%H%M%SZ")
    final = os.path.join(destination, "knowledge-%s.tar.age" % label)
    if os.path.exists(final):
        raise Failure("an archive with this name already exists")
    meta = {
        "format": 1, "created": created, "complete": not problems, "problems": problems,
        "bundles": {n: git_state[n]["full"] for n in bundles}, "git": git_meta,
    }
    new = sorted(set(content) - have)
    partial, size, digest, kept = write_archive(config, meta, manifest, content, new, bundles)
    os.rename(partial, final)  # same volume: the file appears in the Drive folder whole
    state["archives"].append({
        "name": os.path.basename(final), "sha256": digest, "size": size, "created": created,
        "fingerprint": fingerprint if len(kept) == len(new) else "changed-during-the-run",
        "blobs": kept, "git": git_state, "uploaded": None, "present": True,
    })
    return "%s, %.1f MB, %d files listed, %d new, %d git bundles" % (
        os.path.basename(final), size / 1e6, len(rows), len(kept), len(bundles)), problems


# ---------------------------------------------------------------- status


def status(hook):
    warnings = []
    try:
        config = load_config()
        with locked(1) as mine:
            state = load_state()
            stored = refresh(state, config["destination"])
            last = state.get("last_run")
            if last and last["result"] == "failed":
                warnings.append("the last run (%s) failed: %s" % (stamp(last["started"]), "; ".join(last["problems"])))
            elif last and last["result"] == "running" and mine:
                warnings.append("the last run (%s) was stopped before it finished" % stamp(last["started"]))
            waiting = [a for a in state["archives"] if a["present"] and not a.get("uploaded")]
            if waiting and now() - waiting[0]["created"] > PENDING_LIMIT:
                warnings.append("Google Drive has not uploaded %s since %s; is it running?" % (
                    waiting[0]["name"], stamp(waiting[0]["created"])))
            missing = [a for a in state["archives"] if not a["present"]]
            if missing:
                warnings.append("%d archive(s) are missing from the Drive folder, or changed size" % len(missing))
            ok, seen = state.get("last_ok"), state.get("last_session_start")
            # Quiet after a holiday: old is a problem only if a session has started since.
            if ok is None or (seen and seen > ok and now() - ok > STALE_LIMIT):
                warnings.append("no successful backup since %s" % (stamp(ok) if ok else "the start"))
            if mine and hook:
                state["last_session_start"] = now()
            if mine:
                save_state(state)
    except Failure as error:
        warnings.append(str(error))
    except Exception as error:  # noqa: BLE001  a silent status check would hide a broken backup
        warnings.append("the status check itself failed (%s)" % type(error).__name__)
    text = "Knowledge backup: " + "; ".join(warnings) + ". Run: ~/.claude/hooks/knowledge-backup.py run"
    if hook:
        if warnings:
            print(json.dumps({
                "systemMessage": text,
                "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text},
            }))
        return 0
    if warnings:
        print("WARN " + text)
        return 1
    print("OK: %d archives, %d uploaded, last run %s" % (len(state["archives"]), len(stored), stamp(state["last_ok"])))
    return 0


# ---------------------------------------------------------------- restore


def read_key():
    """The private key lines of what came in. What came in is never shown, only whether it holds a key."""
    if sys.stdin.isatty():
        given = getpass.getpass("Paste the private key (hidden): ").encode()
    else:
        given = sys.stdin.buffer.read()
    keys = KEY.findall(given)
    if not keys:
        raise Failure("what came in is not an age private key (no AGE-SECRET-KEY- line); copy the key again. "
                      "No archive was tried")
    return b"\n".join(keys) + b"\n"


def allow_cloud_files():
    """Let this process, and `age` under it, open files that Google Drive keeps in the cloud only.

    macOS then fetches them. Where that is switched off, as in Claude Code's shell, opening one fails with EDEADLK.
    """
    with contextlib.suppress(AttributeError):  # only macOS has the call
        ctypes.CDLL(None).setiopolicy_np(3, 0, 2)  # IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES, this process, on


def decrypt(path, identity, age):
    """(members, None), or (None, what is wrong with the archive)."""
    try:
        with open(path, "rb") as source:  # fetches a cloud-only file, and tells a read error from a wrong key
            while source.read(1 << 20):
                pass
    except OSError as error:
        return None, "cannot be read (%s; is Google Drive running and online?)" % errno.errorcode.get(error.errno, "error")
    done = subprocess.run([age, "--decrypt", "--identity", "-", path], input=identity, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE)
    if done.returncode != 0:
        return None, "made for another key" if b"no identity matched" in done.stderr else "damaged"
    members = {}
    with tarfile.open(fileobj=io.BytesIO(done.stdout), mode="r:") as tar:
        for member in tar.getmembers():
            data = tar.extractfile(member).read()
            members[re.sub(r"\.z$", "", member.name)] = zlib.decompress(data) if member.name.endswith(".z") else data
    return members, None


def restore(source, into, clones, age):
    """Rebuild the newest manifest from every archive. Prints counts and a verdict only."""
    if os.path.exists(into) and os.listdir(into):
        raise Failure("%s is not empty" % into)
    archives = sorted(n for n in os.listdir(source) if re.fullmatch(r"knowledge-\d{8}T\d{6}Z\.tar\.age", n))
    if not archives:
        raise Failure("no archive in %s" % source)
    identity = read_key()
    os.makedirs(into, mode=0o700, exist_ok=True)
    allow_cloud_files()
    away = sum(bool(getattr(os.stat(os.path.join(source, n)), "st_flags", 0) & CLOUD_ONLY) for n in archives)
    if away:
        print("fetching %d of %d archives from Google Drive; this can take minutes" % (away, len(archives)), flush=True)
    blobs, bad, latest, bundles, closed = {}, [], None, [], {}
    for name in archives:
        members, problem = decrypt(os.path.join(source, name), identity, age)
        if members is None:
            closed.setdefault(problem, []).append(name)
            continue
        for member, data in members.items():
            if member.startswith("blobs/"):
                if sha256(data) != member[6:]:
                    bad.append("%s holds a damaged file" % name)
                blobs[member[6:]] = data
            elif member.startswith("bundles/"):
                bundles.append((name, member[8:-7], data))
        latest = (name, json.loads(members["meta.json"]), members["manifest.jsonl"])
    del identity
    for problem, names in closed.items():
        bad.append("%s: %d of %d archives (%s)" % (
            problem, len(names), len(archives), ", ".join(names[:3]) + (", ..." if len(names) > 3 else "")))
    if latest is None:
        raise Failure("; ".join(bad))
    name, meta, manifest = latest
    rows = [json.loads(line) for line in manifest.splitlines()]
    absent = 0
    for row in rows:
        data = blobs.get(row["sha"])
        if data is None:
            absent += 1
            continue
        target = os.path.normpath(os.path.join(into, "files", row["source"], row["path"]))
        if not target.startswith(os.path.join(into, "files") + os.sep):
            raise Failure("a manifest path leaves the restore folder")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as out:
            out.write(data)
        os.utime(target, (row["mtime"], row["mtime"]))
    if absent:
        bad.append("%d files of the manifest have no content in any archive" % absent)
    print("archives read: %d of %d; newest: %s; complete: %s" % (
        len(archives) - sum(map(len, closed.values())), len(archives), name, meta["complete"]))
    print("files restored: %d of %d" % (len(rows) - absent, len(rows)))
    if not meta["complete"]:
        bad.append("the newest archive was made while a source was unreadable")
    for repository, facts in sorted(meta["git"].items()):
        bad += restore_git(repository, facts, [b for b in bundles if b[1] == repository], into, clones.get(repository))
    print("VERDICT: " + ("FAIL: " + "; ".join(bad) if bad else "PASS"))
    return 1 if bad else 0


def restore_git(repository, facts, bundles, into, url):
    if not url:
        return ["no --clone given for %s, its commits were not checked" % repository]
    clone, bad = os.path.join(into, "git", repository), []
    os.makedirs(os.path.dirname(clone), exist_ok=True)
    git(into, "clone", "-q", "--bare", url, clone)
    loaded = 0
    for index, (archive, _, data) in enumerate(bundles):
        path = os.path.join(into, "one.bundle")
        with open(path, "wb") as out:
            out.write(data)
        try:
            git(clone, "bundle", "verify", "-q", path)
            git(clone, "fetch", "-q", path, "+refs/*:refs/restored/%d/*" % index)
            loaded += 1
        except Failure as error:
            bad.append("%s: the %s bundle does not load (%s)" % (archive, repository, error))
        os.unlink(path)
    have = set(lines(git(clone, "cat-file", "--batch-check=%(objectname) %(objecttype)",
                         stdin="\n".join(facts["unpushed"]).encode() + b"\n"))) if facts["unpushed"] else set()
    found = sum(1 for name in facts["unpushed"] if name + " commit" in have)
    if found and found == len(facts["unpushed"]):
        try:
            git(clone, "rev-list", "--objects", "--stdin", stdin="\n".join(facts["unpushed"]).encode() + b"\n")
        except Failure:
            bad.append("%s: some objects behind the restored commits are missing" % repository)
    print("%s: %d of %d bundles loaded; commits not on the remote: %d of %d; list sha256 %s" % (
        repository, loaded, len(bundles), found, len(facts["unpushed"]), facts["fingerprint"][:16]))
    if found != len(facts["unpushed"]):
        bad.append("%s: %d commits missing" % (repository, len(facts["unpushed"]) - found))
    return bad


def main():
    parser = argparse.ArgumentParser(description="Encrypted backup of plans, notes, documents and unpushed commits.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "status"):
        commands.add_parser(name).add_argument("--hook", action="store_true")
    back = commands.add_parser("restore")
    back.add_argument("--from", dest="source")
    back.add_argument("--into", required=True)
    back.add_argument("--clone", action="append", default=[], metavar="NAME=URL")
    back.add_argument("--age", default="/opt/homebrew/bin/age")
    options = parser.parse_args()
    os.umask(0o077)
    try:
        if options.command == "run":
            return run(options.hook)
        if options.command == "status":
            return status(options.hook)
        config = load_config() if os.path.exists(CONFIG) else {"repositories": []}
        clones = {entry["name"]: entry["url"] for entry in config["repositories"] if "url" in entry}
        clones.update(item.split("=", 1) for item in options.clone)
        source = options.source or config.get("destination")
        if not source:
            raise Failure("no --from, and no %s to read it from" % CONFIG)
        return restore(os.path.expanduser(source), os.path.abspath(os.path.expanduser(options.into)), clones,
                       options.age)
    except Failure as error:
        print("FAILED: %s" % error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

"""kb setup: the pinned scanner, the push hook, and on request the session hooks in Claude Code's user settings."""
import difflib
import hashlib
import io
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile

from .common import Problem, git, git_lines


def cache():
    return os.environ.get("KB_CACHE") or os.path.join(os.path.expanduser("~"), ".cache", "kb")


def platform_id():
    system = {"Darwin": "darwin", "Linux": "linux"}.get(platform.system())
    machine = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x64", "AMD64": "x64"}.get(platform.machine())
    if system == "darwin" and machine == "x64":
        # An Intel Python on Apple silicon says x86_64; the machine itself knows better.
        chip = subprocess.run(["/usr/sbin/sysctl", "-n", "hw.optional.arm64"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        machine = "arm64" if chip.stdout.strip() == b"1" else machine
    if not system or not machine:
        raise Problem("no pinned scanner for %s %s" % (platform.system(), platform.machine()))
    return "%s-%s" % (system, machine)


def scanner(config):
    """(path of the pinned scanner on this machine, its entry in knowledge.yaml)."""
    name = platform_id()
    for item in config["scanner"]["platforms"]:
        if item["id"] == name:
            return os.path.join(cache(), "betterleaks", config["scanner"]["version"], name, "betterleaks"), item
    raise Problem("knowledge.yaml pins no scanner for %s" % name)


def digest(path):
    with open(path, "rb") as source:
        return hashlib.sha256(source.read()).hexdigest()


def install_scanner(config, out):
    path, item = scanner(config)
    if os.path.isfile(path) and digest(path) == item["binary_sha256"]:
        print("scanner: %s is installed" % config["scanner"]["version"], file=out)
        return
    if not item["url"].startswith("https://"):
        raise Problem("the scanner's url must be https")
    # curl reads the system's certificates; not every Python on a developer's machine has any.
    done = subprocess.run(["curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https", "--retry", "3", "--max-time", "120", item["url"]],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if done.returncode != 0:
        raise Problem("the scanner could not be downloaded: %s" % done.stderr.decode("utf-8", "replace").strip())
    archive = done.stdout
    if hashlib.sha256(archive).hexdigest() != item["archive_sha256"]:
        raise Problem("the scanner's archive has another checksum than knowledge.yaml pins; it was not unpacked")
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        member = tar.getmember("betterleaks")
        if not member.isfile():
            raise Problem("the scanner's archive holds no regular file betterleaks")
        binary = tar.extractfile(member).read()
    if hashlib.sha256(binary).hexdigest() != item["binary_sha256"]:
        raise Problem("the scanner has another checksum than knowledge.yaml pins; it was not installed")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=os.path.dirname(path))
    with os.fdopen(handle, "wb") as target:
        target.write(binary)
    os.chmod(temporary, 0o755)
    os.replace(temporary, path)
    print("scanner: installed %s for %s" % (config["scanner"]["version"], item["id"]), file=out)


def push_hook(repo, out):
    git(repo, "config", "core.hooksPath", ".githooks")
    if git_lines(repo, "config", "core.hooksPath") != [".githooks"]:
        raise Problem("core.hooksPath could not be set")
    print("push hook: on", file=out)


def session_hooks(repo, out, yes, settings=None):
    """Back up at the end of a session, warn at the start of one. The change is shown first."""
    settings = settings or os.path.join(os.path.expanduser("~"), ".claude", "settings.json")
    script = os.path.join(os.path.dirname(settings), "hooks", "knowledge-backup.py")
    source = os.path.join(repo, "tools", "hooks", "knowledge-backup.py")
    settings, before = os.path.realpath(settings), "{}\n"
    if os.path.exists(settings):
        with open(settings, encoding="utf-8") as opened:
            before = opened.read()
    try:
        value = json.loads(before)
    except ValueError:
        raise Problem("%s is not valid JSON; it was not changed" % settings) from None
    # A timeout in the settings gives a SessionEnd hook 60 s at most.
    for event, command, limit in (("SessionEnd", "run --hook", 60), ("SessionStart", "status --hook", 20)):
        entries = value.setdefault("hooks", {}).setdefault(event, [])
        if not any("knowledge-backup.py" in hook.get("command", "") for entry in entries for hook in entry.get("hooks", [])):
            entries.append({"hooks": [{"type": "command", "command": "%s %s" % (script, command), "timeout": limit}]})
    after = json.dumps(value, indent=2, ensure_ascii=False) + "\n"
    same = json.loads(before) == value
    if same and os.path.exists(script) and digest(script) == digest(source):
        print("session hooks: on", file=out)
        return
    if not same:
        print("".join(difflib.unified_diff(before.splitlines(True), after.splitlines(True), settings, settings, n=1)), file=out)
    print("copy %s to %s" % (source, script), file=out)
    if not yes:
        if not sys.stdin.isatty() or input("Make this change? [y/N] ").strip().lower() != "y":
            print("session hooks: not changed (run `kb setup --session-hooks --yes` to accept)", file=out)
            return
    os.makedirs(os.path.dirname(script), exist_ok=True)
    shutil.copyfile(source, script + ".new")
    os.chmod(script + ".new", 0o700)
    os.replace(script + ".new", script)
    if not same:
        if os.path.exists(settings):
            shutil.copy2(settings, settings + ".before-kb")
        with open(settings + ".new", "w", encoding="utf-8") as target:
            target.write(after)
        os.replace(settings + ".new", settings)
    print("session hooks: on. What to back up, and for whom to encrypt it, is in ~/.claude-knowledge/backup-sources.json", file=out)

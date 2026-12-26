"""kb import: bring documents in from the `sources` of knowledge.yaml.

It only reads the sources and writes to a folder outside every repository, so that what it produced can be checked
and approved before any of it is committed. Every file of every source ends as one row of the manifest: where it
went, or why it did not.
"""
import datetime
import hashlib
import json
import os
import re

from . import check as rules
from . import documents
from .common import Problem, git, git_lines, git_names

SKIP = {".git", "node_modules", ".next", "dist", "build", "vendor", ".venv", "target", ".terraform"}
COLUMNS = ["source", "repo", "path", "sha256", "action", "destination", "reason"]


def glob(pattern):
    """`**` crosses folders, `*` and `?` do not; a pattern without either names one file."""
    out, at = "", 0
    while at < len(pattern):
        if pattern.startswith("**/", at):
            out, at = out + "(?:.*/)?", at + 3
        elif pattern.startswith("**", at):
            out, at = out + ".*", at + 2
        elif pattern[at] in "*?":
            out, at = out + ("[^/]*" if pattern[at] == "*" else "[^/]"), at + 1
        else:
            out, at = out + re.escape(pattern[at]), at + 1
    return re.compile(out + r"\Z", re.S)


class Origin:
    """The files of one repository at a commit (`git`), or of a folder as it is now (`snapshot`)."""

    def __init__(self, entry, base):
        self.id, self.kind = entry["id"], entry["kind"]
        self.path = os.path.normpath(os.path.join(base, os.path.expanduser(entry["path"])))
        if not os.path.isdir(self.path):
            raise Problem("%s: there is no folder %s" % (self.id, self.path))
        self.sha = ""
        if self.kind == "git":
            self.sha = git_lines(self.path, "rev-parse", "origin/%s" % entry.get("branch", "main"))[0]
            self.files = git_names(self.path, "ls-tree", "-r", "-z", "--name-only", "--full-tree", self.sha)
            shallow = git_lines(self.path, "rev-parse", "--path-format=absolute", "--git-path", "shallow")[0]
            self.edge = open(shallow).read().split() if os.path.exists(shallow) else []
        else:
            self.files = []
            for folder, folders, names in os.walk(self.path, onerror=self._unreadable):
                folders[:] = sorted(f for f in folders if f not in SKIP)
                self.files += [os.path.relpath(os.path.join(folder, n), self.path) for n in sorted(names)]

    def _unreadable(self, error):
        raise Problem("%s cannot be read: %s" % (self.id, error))

    def read(self, path):
        if self.kind == "git":
            return git(self.path, "cat-file", "blob", "%s:%s" % (self.sha, path))
        full = os.path.join(self.path, path)
        if os.path.islink(full):
            raise Problem("%s: %s is a symbolic link" % (self.id, path))
        with open(full, "rb") as source:
            return source.read()

    def changed(self, path):
        """The date of the last change. A shallow clone does not know it for older files: then the date in the name."""
        named = re.search(r"(?:^|/)[A-Za-z-]*(2[0-9])([01][0-9])([0-3][0-9])-", path)
        if self.kind == "git":
            commit, date = git_lines(self.path, "log", "-1", "--format=%H %cs", self.sha, "--", path)[0].split(" ")
            if commit not in self.edge or not named:
                return date
        elif not named:
            return datetime.date.fromtimestamp(os.stat(os.path.join(self.path, path)).st_mtime).isoformat()
        return "20%s-%s-%s" % named.groups()

    def label(self, path, data):
        return "%s:%s@%s" % (self.id, path, self.sha[:12] if self.sha else "sha256-" + hashlib.sha256(data).hexdigest()[:12])


def target_path(destination, inner):
    """A destination that is a Markdown file is the name itself; otherwise it is a folder."""
    return destination if destination.endswith(".md") else destination.rstrip("/") + "/" + inner


def slug(value):
    return re.sub(r"[^a-z0-9._/-]+", "-", value.lower()).strip("-./")


def describe(kind, destination, data, origin, path):
    """The front matter of an imported file."""
    body = data.decode("utf-8")
    old = {}
    try:
        head, rest, _ = documents.split(body)
    except Problem:
        head, rest = None, body
    if head is not None:
        body, old = rest, dict(re.findall(r"^(title|status|description):[ \t]*(.+?)[ \t]*$", head, re.M))
    if kind == "note":
        body = note(os.path.basename(destination)[:-3], old.get("description", "").strip("\"'"), body, origin.changed(path))
    inside = destination.split("/", 1)[1][:-3]
    if kind == "plan" and destination.count("/") > 1:
        kind, inside = ("plan", inside.split("/")[0]) if destination.endswith("/plan.md") and destination.count("/") == 2 else ("plan-part", inside)
    title = re.search(r"^#[ \t]+(.+?)[ \t]*#*$", body, re.M)
    meta = {"id": "%s:%s" % ("plan" if kind == "plan-part" else kind, slug(inside)), "type": kind,
            "title": (title.group(1) if title else old.get("title", "").strip("\"'") or os.path.basename(inside)).strip(),
            "status": "unverified" if kind == "plan" else "active", "updated": origin.changed(path), "source": origin.label(path, data)}
    if kind == "plan-part":
        del meta["status"]
    return documents.join(meta, body)


def note(name, description, body, date):
    """A memory note says that it is a copy and of which day: nobody updates it here."""
    if not re.search(r"^# ", body, re.M):
        words = re.sub(r"^(project|feedback|reference|env)_", "", name).replace("-", " ").replace("_", " ")
        body = "# %s\n\n%s\n" % (words[:1].upper() + words[1:], body.lstrip("\n"))
    title, rest = re.split(r"(?<=\n)|\Z", body[body.index("# "):], maxsplit=1)
    return "%s\n> Copy of a working note of Claude, last changed %s, taken once and not updated here. Check it before you rely on it.\n%s%s" % (
        title, date, "\n%s\n" % description if description else "", "\n" + rest.lstrip("\n"))


def load_table(path, columns):
    if not path:
        return []
    with open(path, "rb") as source:
        return rules.table({path: ("100644", source.read())}, path, columns)


def ingest(repo, config, target, exceptions, redactions):
    """Fill `target`. Returns the manifest rows and [problems]. Nothing is written when there is a problem."""
    if os.path.exists(target) and os.listdir(target):
        raise Problem("%s is not empty" % target)
    if os.path.realpath(target).startswith(os.path.realpath(repo) + os.sep):
        raise Problem("the staging folder must be outside this repository")
    base = os.path.dirname(git_lines(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")[0])
    origins = {e["id"]: Origin(e, base) for e in config["repos"]}
    decided = {(r[0], r[1]): (r[2], r[3]) for r in load_table(exceptions, ["repo", "path", "action", "reason"])}
    cuts = {}
    for name, path, old, new in load_table(redactions, ["repo", "path", "remove", "write"]):
        cuts.setdefault((name, path), []).append((json.loads(old), json.loads(new)))
    rows, problems, written, claimed, used, same = [], [], {}, {}, set(), {}

    for rule in config["sources"]:
        origin = origins[rule["repo"]]
        root = "" if rule["root"] == "." else rule["root"].rstrip("/") + "/"
        include, exclude = [glob(p) for p in rule["include"]], [glob(p) for p in rule.get("exclude", [])]
        for path in origin.files:
            inner = path[len(root):]
            if not path.startswith(root) or not any(p.match(inner) for p in include) or any(p.match(inner) for p in exclude):
                continue
            if (origin.id, path) in claimed:
                problems.append("%s:%s is matched by the rules %s and %s" % (origin.id, path, claimed[(origin.id, path)], rule["name"]))
                continue
            claimed[(origin.id, path)] = rule["name"]
            data = origin.read(path)
            digest = hashlib.sha256(data).hexdigest()
            used.add((origin.id, path))

            def leave(action, reason):
                rows.append([rule["name"], origin.id, path, digest, action, "-", reason])

            if (origin.id, path) in decided:
                leave(*decided[(origin.id, path)])
                continue
            if digest in same:
                leave("duplicate", "the same content as %s" % same[digest])
                continue
            for old, new in cuts.get((origin.id, path), []):
                if old.encode() not in data:
                    problems.append("%s:%s no longer holds a passage that was to be removed" % (origin.id, path))
                data = data.replace(old.encode(), new.encode())
            markdown, destination = path.endswith(".md"), target_path(rule["destination"], inner)
            if not markdown and rule["other_files"] != "keep":
                if rule["other_files"] == "archive" and rules.is_text(data):
                    destination = "archive/%s/%s" % (rule["name"], inner)
                elif rule["other_files"] == "refuse":
                    problems.append("%s:%s is not Markdown, and %s refuses other files" % (origin.id, path, rule["name"]))
                    continue
                else:
                    leave("left", "not Markdown, not text" if rule["other_files"] == "archive" else "not Markdown")
                    continue
            if markdown and not rules.is_text(data):
                problems.append("%s:%s is not UTF-8 text" % (origin.id, path))
                continue
            if destination in written:
                problems.append("%s:%s and %s both go to %s" % (origin.id, path, written[destination][1], destination))
                continue
            if markdown and destination.split("/")[0] in documents.TYPES:
                data = describe(rule["type"], destination, data, origin, path).encode()
            written[destination] = (data, "%s:%s" % (origin.id, path))
            same[digest] = "%s:%s" % (origin.id, path)
            rows.append([rule["name"], origin.id, path, digest, "moved" if origin.kind == "git" else "copied", destination,
                         "passages removed" if (origin.id, path) in cuts else "whole"])
    for key in sorted(set(decided) | set(cuts)):
        if key not in used:
            problems.append("%s:%s is decided about, but no rule reads it" % key)
    folders = {"/".join(d.split("/")[:2]) for d in written if d.startswith("plans/") and d.count("/") > 1}
    problems += ["%s has no plan.md" % f for f in sorted(folders) if f + "/plan.md" not in written]
    if not problems:
        for destination, (data, _) in written.items():
            full = os.path.join(target, destination)
            os.makedirs(os.path.dirname(full), mode=0o700, exist_ok=True)
            with open(full, "wb") as out:
                out.write(data)
    return rows, problems


def unmatched(repo, config, roots):
    """Files under `roots` ([(repo id, folder)]) that no rule reads: what an import would silently leave behind."""
    base = os.path.dirname(git_lines(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")[0])
    origins = {e["id"]: Origin(e, base) for e in config["repos"]}
    found = []
    for name, folder in roots:
        for path in origins[name].files:
            if not path.startswith(folder):
                continue
            hit = False
            for rule in config["sources"]:
                root = "" if rule["root"] == "." else rule["root"].rstrip("/") + "/"
                if rule["repo"] == name and path.startswith(root):
                    hit = hit or any(glob(p).match(path[len(root):]) for p in rule["include"] + rule.get("exclude", []))
            if not hit:
                found.append((name, path))
    return found


def write_manifest(path, rows):
    with open(path, "w", encoding="utf-8", errors="surrogateescape") as out:
        out.write("\t".join(COLUMNS) + "\n")
        out.writelines("\t".join(row) + "\n" for row in sorted(rows, key=lambda r: (r[1], r[2])))


def write_tables(target, rows):
    """meta/manifest.tsv, and meta/path-map.tsv: where a file that older text names by its old path is now."""
    folder = os.path.join(target, "meta")
    os.makedirs(folder, mode=0o700, exist_ok=True)
    write_manifest(os.path.join(folder, "manifest.tsv"), rows)
    with open(os.path.join(folder, "path-map.tsv"), "w", encoding="utf-8", errors="surrogateescape") as out:
        out.write("repo\told\tnew\n")
        out.writelines("%s\t%s\t%s\n" % (row[1], row[2], row[5]) for row in sorted(rows, key=lambda r: (r[1], r[2])) if row[5] != "-")

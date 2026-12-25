"""kb check: the rules a change must meet before it is committed or pushed."""
import hashlib
import os
import re

from . import documents, private
from .common import Problem, git, text

APPROVED, VALUES = "meta/approved.tsv", "meta/values.tsv"


def read(repo, revision=None):
    """{path: (mode, bytes)} of the index, or of a commit. Not the working tree: what is checked is what is published."""
    if revision:
        rows = [r.split("\t", 1) for r in text(git(repo, "ls-tree", "-r", "-z", "--full-tree", revision)).split("\0") if r]
        entries = [(head.split(" ")[0], head.split(" ")[2], path) for head, path in rows]
    else:
        rows = [r.split("\t", 1) for r in text(git(repo, "ls-files", "-s", "-z")).split("\0") if r]
        entries = []
        for head, path in rows:
            mode, name, stage = head.split(" ")
            if stage != "0":
                raise Problem("%s has an unresolved merge conflict" % path)
            entries.append((mode, name, path))
    blobs = [e for e in entries if e[0] != "160000"]
    data = git(repo, "cat-file", "--batch", stdin="".join(name + "\n" for _, name, _ in blobs).encode())
    content, at = {}, 0
    for mode, _, path in blobs:
        end = data.index(b"\n", at)
        size = int(data[at:end].split()[2])
        content[path] = (mode, data[end + 1:end + 1 + size])
        at = end + size + 2
    content.update({path: (mode, b"") for mode, _, path in entries if mode == "160000"})
    return content


def table(files, path, columns):
    """Rows of a tab-separated file whose first line names its columns."""
    if path not in files:
        return []
    lines = files[path][1].decode("utf-8", "replace").split("\n")
    if lines[0].split("\t") != columns or lines[-1] != "":
        raise Problem("%s must start with the line %s and end with a newline" % (path, " <tab> ".join(columns)))
    rows = [line.split("\t") for line in lines[1:-1]]
    for number, row in enumerate(rows, 2):
        if len(row) != len(columns) or not all(cell.strip() for cell in row):
            raise Problem("%s:%d: needs %d filled columns" % (path, number, len(columns)))
    return rows


def is_text(data):
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return b"\0" not in data


def gate(path, data, document, config):
    """Why this file needs the owner's approval, or None."""
    for prefix in config["gated_paths"]:
        if path == prefix or (prefix.endswith("/") and path.startswith(prefix)):
            return "everything under %s" % prefix if prefix.endswith("/") else prefix
    if path == VALUES:
        return "the list of approved private values"
    if not is_text(data):
        return "a file that is not text"
    if document and document.meta and document.meta.get("restricted"):
        return "a plan with a restricted companion"
    return None


def check(files, config):
    """[(rule, message)], empty when everything holds."""
    found, loaded = [], {}

    def bad(rule, message):
        found.append((rule, message))

    try:
        approved = {(row[0], row[1]) for row in table(files, APPROVED, ["sha256", "path", "date", "note"])}
        values = {(row[0], private.key(row[0], row[1])) for row in table(files, VALUES, ["kind", "value", "why"])}
    except Problem as error:
        return [("table", str(error))]
    for path, (mode, data) in sorted(files.items()):
        if mode not in ("100644", "100755"):
            bad("kind", "%s: only regular files are allowed" % path)
            continue
        document = None
        if documents.is_markdown(path):
            try:
                document = loaded[path] = documents.load(path, data)
            except Problem as error:
                bad("front-matter", str(error))
        if is_text(data):
            source = data.decode("utf-8")
            if re.search(r"^(<{7} |>{7} )", source, re.M):
                bad("conflict", "%s: a merge conflict marker is left in the file" % path)
            if not path.startswith("mirror/") and path != VALUES:
                for kind, number, value in private.find(source):
                    if (kind, private.key(kind, value)) not in values:
                        bad("private-value", "%s:%d: a value of kind %s that %s does not list" % (path, number, kind, VALUES))
        reason = None if path.startswith("mirror/") and is_text(data) else gate(path, data, document, config)
        if reason and (hashlib.sha256(data).hexdigest(), path) not in approved:
            bad("not-approved", "%s: the owner has not approved this content (%s)" % (path, reason))
    _front_matter(loaded, bad)
    return found


def _front_matter(loaded, bad):
    owners, replaced, parents = {}, set(), set()
    for path, d in loaded.items():
        if d.folder not in documents.TYPES:
            continue
        if d.meta is None:
            bad("front-matter", "%s: no front matter" % path)
            continue
        part = d.meta.get("type") == "plan-part"
        for key in documents.REQUIRED:
            if key not in d.meta and not (part and key == "status"):
                bad("front-matter", "%s: no %s" % (path, key))
        for key, value in d.meta.items():
            if key not in documents.REQUIRED + documents.OPTIONAL:
                bad("front-matter", "%s: unknown key %s" % (path, key))
            elif key in documents.LISTS:
                if not isinstance(value, list) or not all(isinstance(v, (str, int)) and not isinstance(v, bool) for v in value):
                    bad("front-matter", "%s: %s must be a list like [a, b]" % (path, key))
            elif not isinstance(value, str) or not value.strip():
                bad("front-matter", "%s: %s must be a text" % (path, key))
        kind, status, name = d.meta.get("type"), d.meta.get("status"), d.meta.get("id")
        if kind is not None and kind not in documents.TYPES[d.folder]:
            bad("front-matter", "%s: type %s does not belong in %s/" % (path, kind, d.folder))
        if part and status is not None:
            bad("front-matter", "%s: a plan-part has the status of its plan.md, not its own" % path)
        elif status is not None and status not in documents.STATUSES:
            bad("front-matter", "%s: unknown status %s" % (path, status))
        if "updated" in d.meta and not re.fullmatch(r"20\d\d-[01]\d-[0-3]\d", str(d.meta["updated"])):
            bad("front-matter", "%s: updated must be a date like 2026-12-21" % path)
        if isinstance(name, str):
            if not documents.ID.match(name):
                bad("front-matter", "%s: the id %s is not like plan:some-name" % (path, name))
            elif name in owners:
                bad("duplicate-id", "%s: the id %s already belongs to %s" % (path, name, owners[name]))
            owners.setdefault(name, path)
        if kind == "plan":
            parents.add("/".join(path.split("/")[:2]))
        for value in d.meta.get("supersedes", []) if isinstance(d.meta.get("supersedes"), list) else []:
            replaced.add(str(value))
    for path, d in loaded.items():
        if d.folder not in documents.TYPES or not d.meta:
            continue
        if d.meta.get("status") == "superseded" and d.meta.get("id") not in replaced:
            bad("superseded", "%s: superseded, but no file names it in `supersedes`" % path)
        if d.meta.get("type") == "plan-part" and "/".join(path.split("/")[:2]) not in parents:
            bad("front-matter", "%s: a plan-part needs a plan in its folder" % path)
        for key in ("supersedes", "features"):
            for value in d.meta.get(key, []) if isinstance(d.meta.get(key), list) else []:
                target = str(value) if ":" in str(value) else "feature:%s" % value
                if target not in owners:
                    bad("reference", "%s: %s names %s, which does not exist" % (path, key, value))


def approve(repo, paths, note, today):
    """Record the owner's approval of what these files hold now."""
    if "\t" in note or "\n" in note or not note.strip():
        raise Problem("the note must be one line without tabs")
    target = os.path.join(repo, APPROVED)
    lines = []
    if os.path.exists(target):
        with open(target, encoding="utf-8") as source:
            lines = source.read().splitlines()[1:]
    for path in paths:
        full = os.path.join(repo, path)
        if os.path.islink(full) or not os.path.isfile(full):
            raise Problem("%s is not a file" % path)
        with open(full, "rb") as source:
            digest = hashlib.sha256(source.read()).hexdigest()
        lines = [line for line in lines if line.split("\t")[1] != path] + ["\t".join((digest, path, today, note))]
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, "w", encoding="utf-8") as out:
        out.write("\n".join(["sha256\tpath\tdate\tnote"] + sorted(lines, key=lambda line: line.split("\t")[1])) + "\n")
    return len(paths)

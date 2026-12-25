"""kb audit: for every document of a code repository, a proposal: does it move, stay and get mirrored, or stay for good?

It only proposes. A person decides, and writes the decision in knowledge.yaml (`sources`, `mirrors`).
"""
import os
import re

from . import private
from .check import is_text
from .common import git, git_lines, text

DOCUMENTS = {".md", ".mdx", ".docx", ".doc", ".pdf", ".pptx", ".xlsx"}
FOLDERS = {"docs", "plans", "research"}  # not "reports": that is also a common name for a part of the code
# Read by a tool or a reader where it is, whatever cites it.
FIXED_NAMES = re.compile(r"(?i)^(?:readme|claude|agents|gemini|skill|changelog|contributing|license|licence|notice|security|code_of_conduct)\b")
FIXED_FOLDERS = {".github", ".claude", ".cursor", ".codex", "testdata", "fixtures", "__tests__", "test", "tests", "third_party", "vendor", "node_modules",
                 "assets", "templates"}
WORD = re.compile(r"[\w@.+/-]+")  # one class, so a long line is read once
IGNORE_FILE = re.compile(r"^\.[\w-]*ignore$")  # names old findings by path; nobody opens the document from there
BIGGEST = 1_000_000  # a larger file is data, not code that cites a document


def is_document(path):
    folders, extension = path.split("/")[:-1], os.path.splitext(path)[1].lower()
    return extension in DOCUMENTS or bool(FOLDERS & set(folders))


def fixed(path):
    folders = path.split("/")[:-1]
    if FIXED_NAMES.match(os.path.basename(path)):
        return "a file tools and readers look for by its name"
    hit = next((f for f in folders if f in FIXED_FOLDERS), None)
    return "part of %s/" % hit if hit else None


def _blobs(repo, rows):
    """{path: bytes} of [(path, object name)]."""
    data, at, found = git(repo, "cat-file", "--batch", stdin="".join(name + "\n" for _, name in rows).encode()), 0, {}
    for path, _ in rows:
        end = data.index(b"\n", at)
        size = int(data[at:end].split()[2])
        found[path] = data[end + 1:end + 1 + size]
        at = end + size + 2
    return found


def audit(repo, revision):
    """[(proposal, path, reason, private values in it)], sorted by path. The proposals: move, mirror, stay."""
    sha = git_lines(repo, "rev-parse", "--verify", "%s^{commit}" % revision)[0]
    rows = []
    for row in text(git(repo, "ls-tree", "-r", "-l", "-z", "--full-tree", sha)).split("\0"):
        if row:
            head, path = row.split("\t", 1)
            mode, kind, name, size = head.split()
            if kind == "blob" and mode != "120000":
                rows.append((path, name, int(size)))
    documents = {path for path, _, _ in rows if is_document(path)}
    # A comment may name a document by less than its whole path: every ending that means one document only.
    endings = {}
    for path in documents:
        parts = path.split("/")
        for at in range(len(parts)):
            endings.setdefault("/".join(parts[at:]), set()).add(path)
    cited = {}
    for path, data in _blobs(repo, [(p, n) for p, n, size in rows if p not in documents and size <= BIGGEST and not IGNORE_FILE.match(os.path.basename(p))]).items():
        if not is_text(data):
            continue
        for name in {word.strip("./") for word in WORD.findall(data.decode("utf-8")) if "." in word}:
            hits = endings.get(name, ())
            if len(hits) == 1:
                cited.setdefault(next(iter(hits)), set()).add(path)
    found = []
    for path, data in sorted(_blobs(repo, [(p, n) for p, n, _ in rows if p in documents]).items()):
        reason, values = fixed(path), len(list(private.find(data.decode("utf-8")))) if is_text(data) else 0
        by = sorted(cited.get(path, ()))
        if reason:
            found.append(("stay", path, reason, values))
        elif by:
            found.append(("mirror", path, "cited by %s%s" % (by[0], " and %d more" % (len(by) - 1) if len(by) > 1 else ""), values))
        else:
            found.append(("move", path, "no code cites it" if is_text(data) else "no code cites it; not text, read it before it moves", values))
    return sha, found


def report(repo, revision, out):
    sha, found = audit(repo, revision)
    print("proposal\tpath\treason\tprivate_values", file=out)
    for row in found:
        print("%s\t%s\t%s\t%d" % row, file=out)
    return sha, {kind: sum(1 for row in found if row[0] == kind) for kind in ("move", "mirror", "stay")}

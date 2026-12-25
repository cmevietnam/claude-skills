"""Every Markdown file of the repository: its front matter, its body, and what its folder says about it."""
import json
import os
import re

from .common import Problem, git_names, text
from .miniyaml import dump_scalar, parse

STATUSES = ("active", "paused", "shipped", "superseded", "abandoned", "archived", "unverified")
# folder -> the types a file there may have
TYPES = {"docs": ("doc",), "features": ("feature",), "plans": ("plan", "plan-part"), "research": ("research",),
         "notes": ("note",), "business": ("business",)}
REQUIRED = ("id", "type", "title", "status", "updated", "source")
LISTS = ("supersedes", "implements", "decided_by", "features", "prs", "migrations", "code_paths")
OPTIONAL = LISTS + ("restricted",)
ID = re.compile(r"[a-z][a-z-]*:[a-z0-9][a-z0-9._/-]*$")


class Document:
    """`path` is the path in this repository. `meta` is None when the file carries no front matter."""

    def __init__(self, path, meta, body, first_line):
        self.path, self.meta, self.body, self.first_line = path, meta, body, first_line
        self.folder = path.split("/")[0]
        self.source_sha = ""

    @property
    def title(self):
        if self.meta and isinstance(self.meta.get("title"), str):
            return self.meta["title"]
        found = re.search(r"^#\s+(.+?)\s*#*$", self.body, re.M)
        return found.group(1) if found else os.path.basename(self.path)


def split(source):
    """(front matter source or None, body, line number of the body's first line)."""
    if not source.startswith("---\n"):
        return None, source, 1
    end = source.find("\n---\n", 3)
    if end < 0:
        raise Problem("the front matter that starts on line 1 never ends")
    head = source[4:end + 1]
    return head, source[end + 5:], head.count("\n") + 3


def load(path, data):
    try:
        source = data.decode("utf-8")
    except UnicodeDecodeError:
        raise Problem("%s: not UTF-8" % path)
    if path.split("/")[0] not in TYPES:  # a mirror, the archive or the repository's own pages
        return Document(path, None, source, 1)
    try:
        head, body, first = split(source)
        meta = parse(head, 2) if head is not None else None
    except Problem as error:
        raise Problem("%s: %s" % (path, error))
    return Document(path, meta, body, first)


def join(meta, body):
    keys = [k for k in REQUIRED + OPTIONAL if k in meta]
    return "---\n%s\n---\n\n%s" % ("\n".join("%s: %s" % (k, dump_scalar(meta[k])) for k in keys), body.lstrip("\n"))


def tracked(repo):
    """Files of the working tree git tracks or would add: what `kb save` could publish."""
    return sorted(set(git_names(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard")))


def is_markdown(path):
    return path.endswith(".md") and not path.startswith(("tools/", "tests/"))


def mirror_facts(repo):
    """{"mirror/<repo>/": the SOURCE.json next to it}"""
    facts, root = {}, os.path.join(repo, "mirror")
    for name in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        path = os.path.join(root, name, "SOURCE.json")
        if os.path.exists(path):
            with open(path, "rb") as source:
                facts["mirror/%s/" % name] = json.loads(text(source.read()))
    return facts

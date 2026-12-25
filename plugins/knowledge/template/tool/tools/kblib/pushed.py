"""What a commit or a push would add, read from git's own objects: the input of `kb scan` (tools/SCAN.md)."""
import re

from .common import Problem, git

SHA = re.compile(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
# A push sends the objects themselves, whatever a replacement or a graft makes git show here.
EXACT = {"GIT_NO_REPLACE_OBJECTS": "1", "GIT_GRAFT_FILE": "/dev/null", "GIT_OPTIONAL_LOCKS": "0"}
RAW = ("-z", "--raw", "--no-abbrev", "--no-renames", "--no-relative", "--ignore-submodules=none")
LINK, MODULE, DELETED = b"120000", b"160000", b"000000"


class Refused(Exception):
    """A verdict: (reason of the contract, detail). The detail never repeats what was read."""


class Added:
    """`blobs`, `commits` and `tags` are {sha: content}; `paths` {blob sha: [path]}; `names` every changed path."""

    def __init__(self):
        self.blobs, self.commits, self.tags, self.paths = {}, {}, {}, {}
        self.names, self.special, self.refs = [], [], []

    def path(self, name, mode, sha):
        if name not in self.names_seen:
            self.names_seen.add(name)
            self.names.append(name)
        if mode in (LINK, MODULE):
            self.special.append(name)
        if mode != MODULE:
            self.paths.setdefault(sha, [])
            if name not in self.paths[sha]:
                self.paths[sha].append(name)

    names_seen = property(lambda self: self.__dict__.setdefault("_seen", set()))


def run(repo, *arguments, stdin=None):
    try:
        return git(repo, *arguments, stdin=stdin, more=EXACT)
    except Problem:
        raise Refused("internal", "git %s failed" % arguments[0]) from None


def exists(repo, sha):
    """The type of an object of this clone, or None."""
    fields = run(repo, "cat-file", "--batch-check=%(objecttype)", stdin=sha + b"\n").split()
    return fields[0].decode() if len(fields) == 1 else None


def contents(repo, shas):
    """[(sha, type, content)] of these objects; trees are left out, their names are read as paths."""
    asked = b"".join(sha + b"\n" for sha in shas)
    wanted = []
    for row in run(repo, "cat-file", "--batch-check=%(objectname) %(objecttype)", stdin=asked).splitlines():
        sha, kind = row.split(b" ", 1)
        if kind not in (b"blob", b"commit", b"tag", b"tree"):
            raise Refused("internal", "an object cannot be read")
        if kind != b"tree":
            wanted.append(sha)
    data, at, found = run(repo, "cat-file", "--batch", stdin=b"".join(sha + b"\n" for sha in wanted)), 0, []
    for sha in wanted:
        end = data.index(b"\n", at)
        header = data[at:end].split(b" ")
        if header[0] != sha or len(header) != 3:
            raise Refused("internal", "an object cannot be read")
        size = int(header[2])
        content = data[end + 1:end + 1 + size]
        if len(content) != size:
            raise Refused("internal", "an object cannot be read")
        found.append((sha, header[1].decode(), content))
        at = end + size + 2
    return found


def changes(output, added):
    """Read `--raw -z` records, those of a merge included (one colon, mode and sha more for each parent)."""
    fields = output.split(b"\0")
    if fields.pop() != b"" or len(fields) % 2:
        raise Refused("internal", "an unknown answer of git diff")
    for head, name in zip(fields[::2], fields[1::2]):
        parents = len(head) - len(head.lstrip(b":"))
        words = head[parents:].split(b" ")
        if not parents or len(words) != 2 * (parents + 1) + 1:
            raise Refused("internal", "an unknown answer of git diff")
        mode, sha, status = words[parents], words[2 * parents + 1], words[-1]
        if status.startswith(b"U"):
            raise Refused("internal", "a merge conflict is not resolved")
        if mode != DELETED:
            added.path(name, mode, sha)


def staged(repo):
    added = Added()
    head = git(repo, "rev-parse", "--verify", "--quiet", "HEAD^{commit}", check=False, more=EXACT).strip()
    base = head or run(repo, "hash-object", "-t", "tree", "--stdin", stdin=b"").strip()
    changes(run(repo, "diff-index", "--cached", *RAW, base.decode(), "--"), added)
    added.blobs = {sha: content for sha, _, content in contents(repo, list(added.paths))}
    return added


def history(repo, tips):
    """Everything reachable from each tip and not from what is excluded with it: [(tip, [excluded arguments])]."""
    added, shas = Added(), {}
    for tip, excluded in tips:
        peeled = run(repo, "cat-file", "--batch-check=%(objecttype)", stdin=tip + b"^{}\n").strip()
        if peeled not in (b"commit", b"blob"):
            raise Refused("range-invalid", "it is not a commit or a file that this clone has")
        rows = run(repo, "rev-list", "--objects", "--no-object-names", tip.decode(), "--not", *excluded, "--")
        shas.update(dict.fromkeys(rows.split()))
    for sha, kind, content in contents(repo, list(shas)):
        {"blob": added.blobs, "commit": added.commits, "tag": added.tags}[kind][sha] = content
    if added.commits:  # -c: of a merge, only what none of its parents has
        changes(run(repo, "diff-tree", "--stdin", "--root", "-r", "-c", "--no-commit-id", *RAW, stdin=b"".join(c + b"\n" for c in added.commits)), added)
    return added


def revision(repo, name):
    """The object one plain revision names. An option, a list or a set of revisions is refused before git sees it."""
    if not name or name.startswith(("-", "^")) or re.search(r"[\s\0-\x1f\x7f]|\.\.|\^[@!-]", name):
        raise Refused("range-invalid", "write it as A..B or B, each one revision")
    sha = git(repo, "rev-parse", "--verify", "--quiet", name, check=False, more=EXACT).strip()
    if not SHA.match(sha) or not exists(repo, sha):
        raise Refused("range-invalid", "a revision that this clone does not have")
    return sha


def ranged(repo, given):
    first, dots, last = given.partition("..")
    if not dots:
        first, last = "", given
    elif not first or not last:
        raise Refused("range-invalid", "write it as A..B or B, each one revision")
    tip = revision(repo, last)
    if not first or re.fullmatch(r"0{40}|0{64}", first):
        return history(repo, [(tip, [])])
    return history(repo, [(tip, [revision(repo, first).decode()])])


def pushed(repo, lines):
    """The lines git gives a pre-push hook. The local ref may hold spaces (`git push origin ":/fix a bug:main"`)."""
    tips, refs = [], []
    for line in lines[:-1] if lines and lines[-1] == b"" else lines:
        words = line.rsplit(b" ", 3)
        if len(words) != 4 or not SHA.match(words[1]) or not SHA.match(words[3]):
            raise Refused("range-invalid", "a line that git does not write")
        _, sha, ref, remote = words
        if not sha.strip(b"0"):
            continue
        # What the remote says it has decides. Without an answer we can use, what we know of every remote.
        tips.append((sha, [remote.decode()] if remote.strip(b"0") and exists(repo, remote) else ["--remotes"]))
        refs.append(ref)
    added = history(repo, tips)
    added.refs = refs
    return added

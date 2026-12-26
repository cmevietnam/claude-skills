"""kb mirror: copy the documents that live with the code, as they are at one commit, into mirror/<repo>/. One way."""
import json
import os

from .check import is_text
from .common import Problem, git, git_lines

SOURCE = "SOURCE.json"


def _files(folder):
    return {os.path.relpath(os.path.join(at, name), folder) for at, _, names in os.walk(folder) for name in names}


def mirror(repo, config, name, checkout, revision, out):
    """Returns 0. A listed file that the commit does not have is an error: a renamed document must not vanish quietly."""
    entry = next((m for m in config["mirrors"] if m["repo"] == name), None)
    if not entry:
        raise Problem("knowledge.yaml mirrors nothing of %s" % name)
    sha, date = git_lines(checkout, "log", "-1", "--format=%H %cs", "%s^{commit}" % revision)[0].split(" ")
    wanted, missing = {}, []
    for path in entry["paths"]:
        if path != os.path.normpath(path) or path.startswith(("/", "../")) or path == SOURCE:
            raise Problem("knowledge.yaml: %s is not a path a mirror can have" % path)
        row = git_lines(checkout, "ls-tree", "--full-tree", sha, "--", path)
        if len(row) != 1 or row[0].split(" ")[0] not in ("100644", "100755"):
            missing.append(path)
            continue
        wanted[path] = git(checkout, "cat-file", "blob", "%s:%s" % (sha, path))
        if not is_text(wanted[path]):
            raise Problem("%s:%s is not text" % (name, path))
    if missing:
        raise Problem("%s has no file %s at %s: was it renamed? Correct `mirrors` in knowledge.yaml" % (name, ", ".join(missing), sha[:12]))
    folder = os.path.join(repo, "mirror", name)
    changed = 0
    for path in sorted(_files(folder) - set(wanted) - {SOURCE}):
        os.unlink(os.path.join(folder, path))
        changed += 1
    for path, content in wanted.items():
        full = os.path.join(folder, path)
        if os.path.isfile(full) and not os.path.islink(full):
            with open(full, "rb") as old:
                if old.read() == content:
                    continue
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as target:
            target.write(content)
        changed += 1
    facts = os.path.join(folder, SOURCE)
    if changed or not os.path.exists(facts):  # so that a day without a change makes no commit
        with open(facts, "w", encoding="utf-8") as target:
            json.dump({"repo": name, "sha": sha, "date": date}, target, indent=2)
            target.write("\n")
    print("mirror: %s at %s, %d files, %d changed" % (name, sha[:12], len(wanted), changed), file=out)
    return 0

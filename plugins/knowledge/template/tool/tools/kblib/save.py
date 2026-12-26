"""kb edit and kb save: one worktree per piece of work, and a push only after the check and the scan."""
import argparse
import os
import re

from . import check as rules
from . import index
from .common import Problem, git, git_lines

ATTEMPTS = 3


def shared_clone(repo):
    """The first worktree: the one everybody reads, and nobody edits."""
    return git_lines(repo, "worktree", "list", "--porcelain")[0][len("worktree "):]


def edit(repo, config, name, done, out):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,60}", name):
        raise Problem("a name is made of small letters, digits and hyphens")
    shared = shared_clone(repo)
    folder = os.path.normpath(os.path.join(shared, config["worktree_dir"], name))
    branch = "kb/" + name
    if done:
        return _finish(shared, folder, branch, out)
    if os.path.exists(folder):
        raise Problem("%s exists already; work there, or run `kb edit --done %s`" % (folder, name))
    git(shared, "fetch", "--quiet", "origin")
    git(shared, "worktree", "add", "--quiet", "--no-track", "-b", branch, folder, "origin/main")
    print("Edit in %s\nThen: %s --repo %s save -m \"...\"" % (folder, os.path.join(folder, "tools", "kb.py"), folder), file=out)
    return 0


def _finish(shared, folder, branch, out):
    if not os.path.isdir(folder):
        raise Problem("there is no worktree %s" % folder)
    git(shared, "fetch", "--quiet", "origin")
    if git(folder, "status", "--porcelain", "-uall").strip():
        raise Problem("%s has changes that are not saved" % folder)
    waiting = git_lines(folder, "rev-list", "HEAD", "--not", "origin/main")
    if waiting:
        raise Problem("%s has %d commits that are not on origin/main" % (folder, len(waiting)))
    git(shared, "worktree", "remove", folder)
    git(shared, "branch", "--quiet", "-D", branch)
    print("Removed %s" % folder, file=out)
    return 0


def report(found, out):
    for rule, message in found:
        print("  %s: %s" % (rule, message), file=out)
    print("kb check: %s" % ("FAIL %d problems" % len(found) if found else "PASS"), file=out)
    return bool(found)


def _pushable(repo, config, scan, out):
    """Every gate on the commits that would be pushed."""
    db, _ = index.build(repo, config)
    db.close()
    if report(rules.check(rules.read(repo, "HEAD"), config), out):
        return False
    return scan(repo, config, _options(range="origin/main..HEAD"), None, out) == 0


def _options(**given):
    return argparse.Namespace(**{"staged": False, "range": None, "push": False, **given})


def save(repo, config, message, scan, out):
    if os.path.realpath(shared_clone(repo)) == os.path.realpath(repo):
        raise Problem("this is the shared clone, which is only read; start with `kb edit <name>`")
    if git_lines(repo, "diff", "--name-only", "--diff-filter=U"):
        raise Problem("resolve the merge conflict first: edit the files, `git add` them, then save again")
    git(repo, "add", "--all")
    merging = os.path.exists(git_lines(repo, "rev-parse", "--path-format=absolute", "--git-path", "MERGE_HEAD")[0])
    if merging or git(repo, "diff", "--cached", "--name-only", "-z"):
        if report(rules.check(rules.read(repo), config), out) or scan(repo, config, _options(staged=True), None, out) != 0:
            print("Nothing was committed.", file=out)
            return 1
        git(repo, "commit", "--quiet", "-m", message)
    for attempt in range(1, ATTEMPTS + 1):
        git(repo, "fetch", "--quiet", "origin")
        if not git_lines(repo, "rev-list", "HEAD", "--not", "origin/main"):
            print("Nothing to save: origin/main has everything.", file=out)
            return 0
        git(repo, "merge", "--quiet", "--no-edit", "origin/main", check=False)
        conflicts = git_lines(repo, "diff", "--name-only", "--diff-filter=U")
        if conflicts:
            print("origin/main changed the same lines in: %s\nEdit them, `git add` them, then save again." % ", ".join(conflicts), file=out)
            return 1
        if git(repo, "status", "--porcelain", "-uno").strip() or git_lines(repo, "rev-list", "origin/main", "--not", "HEAD"):
            raise Problem("the merge with origin/main did not finish; run `git status` in %s" % repo)
        if not _pushable(repo, config, scan, out):
            print("Committed here, not pushed.", file=out)
            return 1
        try:
            git(repo, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        except Problem as error:
            git(repo, "fetch", "--quiet", "origin")
            if attempt == ATTEMPTS or not git_lines(repo, "rev-list", "origin/main", "--not", "HEAD"):
                raise Problem("the push was refused: %s" % error)
            continue  # somebody pushed first: merge again
        print("Saved: %s is on main." % git_lines(repo, "rev-parse", "--short", "HEAD")[0], file=out)
        refresh(repo, out)
        return 0
    return 1


def refresh(repo, out):
    """Fast-forward the shared clone. It is never merged or reset: a clone somebody edited is left alone, and said."""
    shared = shared_clone(repo)
    git(shared, "fetch", "--quiet", "origin")
    on_main = git_lines(shared, "rev-parse", "--abbrev-ref", "HEAD") == ["main"]
    try:
        if not on_main:
            raise Problem("it is not on main")
        git(shared, "merge", "--quiet", "--ff-only", "origin/main")
    except Problem as error:
        print("The shared clone %s was not updated: %s" % (shared, error), file=out)
        return 1
    return 0



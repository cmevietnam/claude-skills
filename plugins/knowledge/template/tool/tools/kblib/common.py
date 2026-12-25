"""Errors, git and small helpers every part shares."""
import os
import subprocess


class Problem(Exception):
    """A failure with a message meant for the person running the command."""


def git(repo, *arguments, stdin=None, check=True, more=None):
    """Run git in `repo` and return its raw output. GIT_* from the caller (a hook sets them) is dropped."""
    environment = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    environment.update({"LC_ALL": "C"}, **(more or {}))
    done = subprocess.run(["git", "-C", repo, *arguments], input=stdin, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env=environment)
    if check and done.returncode != 0:
        reason = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise Problem("git %s failed: %s" % (arguments[0], reason[-1] if reason else "exit %d" % done.returncode))
    return done.stdout


def text(data):
    return data.decode("utf-8", "surrogateescape")


def git_lines(repo, *arguments, **options):
    return [line for line in text(git(repo, *arguments, **options)).split("\n") if line]


def git_names(repo, *arguments, **options):
    """Output of a command run with -z."""
    return [name for name in text(git(repo, *arguments, **options)).split("\0") if name]


def top_level(folder):
    return git_lines(folder, "rev-parse", "--show-toplevel")[0]

"""A throwaway knowledge repository for the tests, with a bare repository as its remote."""
import hashlib
import io
import os
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

from kblib import check, config, save  # noqa: E402

# The settings the tests run on, never those of the repository they lie in: a project changes its own.
PROJECT = os.path.join(ROOT, "tests", "project")
# The settings of the repository itself. The plugin the tool comes from has none.
OWN = ROOT if os.path.exists(os.path.join(ROOT, "knowledge.yaml")) else PROJECT
SETTINGS = open(os.path.join(PROJECT, "knowledge.yaml"), encoding="utf-8").read()
ENVIRONMENT = dict({k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
                   GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")


def git(folder, *arguments):
    done = subprocess.run(["git", "-C", folder, *arguments], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENVIRONMENT)
    if done.returncode:
        raise AssertionError("git %s: %s" % (" ".join(arguments), done.stderr.decode()))
    return done.stdout.decode().strip()


def page(name, body="text\n", **meta):
    given = {"id": name, "type": name.split(":")[0], "title": name, "status": "active", "updated": "2026-12-21", "source": "here"}
    given.update(meta)
    return "---\n%s---\n\n%s" % ("".join("%s: %s\n" % row for row in given.items() if row[1] is not None), body)


class Knowledge:
    """`shared` is the clone everybody reads; `edit()` gives a worktree. The gates run for real, the scan is given."""

    def __init__(self, files=None):
        self.keep = tempfile.TemporaryDirectory()
        base = os.path.realpath(self.keep.name)
        self.base, self.remote, self.shared = base, os.path.join(base, "remote.git"), os.path.join(base, "app-knowledge")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.remote], check=True, env=ENVIRONMENT)
        subprocess.run(["git", "clone", "-q", self.remote, self.shared], check=True, env=ENVIRONMENT, stderr=subprocess.DEVNULL)
        git(self.shared, "checkout", "-q", "-B", "main")
        for key, value in (("user.name", "t"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            git(self.shared, "config", key, value)
        self.write(self.shared, {"knowledge.yaml": SETTINGS, ".gitignore": "/index/\n", **(files or {})})
        self.approve(self.shared, ["knowledge.yaml"])
        git(self.shared, "add", "-A")
        git(self.shared, "commit", "-q", "-m", "first")
        git(self.shared, "push", "-q", "-u", "origin", "main")
        self.config = config.load(self.shared)
        self.scans = []

    def close(self):
        self.keep.cleanup()

    @staticmethod
    def write(folder, files):
        for path, content in files.items():
            full = os.path.join(folder, path)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as out:
                out.write(content if isinstance(content, bytes) else content.encode())

    @staticmethod
    def approve(folder, paths):
        check.approve(folder, paths, "a test", "2026-12-21")

    def edit(self, name):
        save.edit(self.shared, self.config, name, False, io.StringIO())
        return os.path.join(self.base, "app-knowledge.worktrees", name)

    def scan(self, repo, config_, options, stdin, out, result=0):
        self.scans.append(options.range or ("staged" if options.staged else "push"))
        return result

    def save(self, folder, message="work", scan=None):
        out = io.StringIO()
        return save.save(folder, self.config, message, scan or self.scan, out), out.getvalue()

    def checked(self, folder=None, revision=None):
        return check.check(check.read(folder or self.shared, revision), self.config)


def sha(data):
    return hashlib.sha256(data).hexdigest()

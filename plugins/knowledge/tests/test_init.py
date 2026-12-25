"""kb-init: what a new knowledge repository holds, and what an update replaces and leaves alone."""
import os
import re
import subprocess
import sys
import tempfile
import unittest

PLUGIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GIVEN = ("--project", "shop", "--title", "Shop", "--knowledge-url", "git@github.com:example/shop-knowledge.git", "--code-url", "https://github.com/example/shop")
ENVIRONMENT = dict({k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
                   GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com", PYTHONDONTWRITEBYTECODE="1")


def run(*command):
    done = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENVIRONMENT)
    return done.returncode, done.stdout.decode()


def tree(folder):
    found = {}
    for at, folders, names in os.walk(folder):
        folders[:] = [f for f in folders if f not in (".git", "__pycache__", "index")]
        for name in names:
            with open(os.path.join(at, name), "rb") as source:
                found[os.path.relpath(os.path.join(at, name), folder)] = source.read()
    return found


class Init(unittest.TestCase):
    def setUp(self):
        keep = tempfile.TemporaryDirectory()
        self.addCleanup(keep.cleanup)
        self.base = os.path.realpath(keep.name)
        self.repo, self.code = os.path.join(self.base, "shop-knowledge"), os.path.join(self.base, "shop")

    def init(self, *arguments):
        return run(sys.executable, os.path.join(PLUGIN, "bin", "kb-init"), *arguments)

    def new(self, *more):
        code, said = self.init("new", self.repo, *GIVEN, *more)
        self.assertEqual(0, code, said)
        self.assertEqual(0, run("git", "-C", self.repo, "init", "-q", "-b", "main")[0])
        self.commit()

    def commit(self):
        self.assertEqual(0, run("git", "-C", self.repo, "add", "-A")[0])
        self.assertEqual(0, run("git", "-C", self.repo, "commit", "-q", "-m", "x")[0])

    def write(self, path, content):
        os.makedirs(os.path.dirname(os.path.join(self.repo, path)), exist_ok=True)
        with open(os.path.join(self.repo, path), "w", encoding="utf-8") as out:
            out.write(content)

    def kb(self, *arguments):
        return run(sys.executable, os.path.join(self.repo, "tools", "kb.py"), *arguments)

    def test_a_new_repository_works_and_names_only_its_own_project(self):
        self.new("--branch", "master")
        self.assertEqual((0, True), (lambda r: (r[0], "built: " in r[1]))(self.kb("build")))
        code, said = self.kb("check")
        self.assertEqual(1, code)
        self.assertEqual({"knowledge.yaml", ".betterleaks.toml", "meta/values.tsv"}, set(re.findall(r"not-approved: ([^:]+):", said)), "only the owner's approval is missing")
        self.assertIn("FAIL 3 problems", said)
        files = tree(self.repo)
        for path, content in files.items():
            if not path.startswith("tests/"):
                self.assertIsNone(re.search(rb"(?<!\$)\{\{\w+\}\}|app-knowledge|example/app\b", content), path)
        self.assertIn(b"ref: master\n", files[".github/workflows/sync-mirror.yml"])
        self.assertIn(b"${{ secrets.CODE_READ_KEY }}", files[".github/workflows/sync-mirror.yml"], "what GitHub fills in is left alone")
        for path in (".githooks/pre-push", "tools/kb.py"):
            self.assertTrue(os.access(os.path.join(self.repo, path), os.X_OK), path)

    def test_nothing_is_ever_replaced_by_new_or_code(self):
        os.makedirs(self.repo)
        self.write("mine.txt", "mine")
        code, said = self.init("new", self.repo, *GIVEN)
        self.assertEqual((1, True, ["mine.txt"]), (code, "not empty" in said, os.listdir(self.repo)))
        os.makedirs(os.path.join(self.code, "scripts"))
        with open(os.path.join(self.code, "scripts", "kb"), "w", encoding="utf-8") as out:
            out.write("mine")
        code, said = self.init("code", self.code, *GIVEN)
        self.assertEqual((1, True, {"scripts/kb": b"mine"}), (code, "scripts/kb" in said, tree(self.code)))

    def test_a_value_that_would_break_a_file_is_refused(self):
        for name, value in (("--project", "Shop"), ("--title", "a\nb"), ("--title", "{{x}}"), ("--code-url", "http://x/y"), ("--knowledge-url", "$(id)"), ("--branch", "a b")):
            given = list(GIVEN) + ["--branch", "main"]
            given[given.index(name) + 1] = value
            code, said = self.init("new", self.repo, *given)
            self.assertEqual((1, True, False), (code, "%s is not usable" % name in said, os.path.exists(self.repo)), (name, value))

    def test_update_replaces_the_tool_and_nothing_else(self):
        self.new()
        self.assertEqual(0, self.init("diff", self.repo)[0])
        mine = {"knowledge.yaml": "mine\n", "README.md": "mine\n", ".github/workflows/sync-mirror.yml": "mine\n", "docs/a.md": "mine\n", "meta/eval.yaml": "mine\n"}
        for path, content in dict(mine, **{"tools/kblib/index.py": "old\n", "tools/kblib/gone.py": "old\n", "tests/test_gone.py": "old\n", "tools/VERSION": "old\n"}).items():
            self.write(path, content)
        os.chmod(os.path.join(self.repo, ".githooks", "pre-push"), 0o644)
        self.commit()
        code, said = self.init("diff", self.repo)
        self.assertEqual((1, {"tools/kblib/index.py", "tools/VERSION", ".githooks/pre-push"}, {"tools/kblib/gone.py", "tests/test_gone.py"}),
                         (code, set(re.findall(r"^differs  (.+)$", said, re.M)), set(re.findall(r"^too many (.+)$", said, re.M))))
        code, said = self.init("update", self.repo)
        self.assertEqual((0, True), (code, "3 files changed, 2 removed" in said), said)
        self.assertEqual((0, True), (lambda r: (r[0], "the same as version" in r[1]))(self.init("diff", self.repo)))
        after = tree(self.repo)
        self.assertEqual(mine, {path: after[path].decode() for path in mine})

    def test_update_does_not_touch_work_that_is_not_committed(self):
        self.new()
        self.write("tools/kblib/index.py", "work in progress\n")
        before = tree(self.repo)
        code, said = self.init("update", self.repo)
        self.assertEqual((1, True, before), (code, "tools/kblib/index.py" in said, tree(self.repo)))
        self.assertEqual(1, self.init("update", self.base)[0], "a folder that is no knowledge repository")

    def test_the_code_side(self):
        """The guard's own suite, on the files a project gets."""
        os.makedirs(self.code)
        code, said = self.init("code", self.code, *GIVEN)
        self.assertEqual(0, code, said)
        self.assertNotRegex("".join(c.decode() for c in tree(self.code).values()), r"\{\{\w+\}\}")
        code, said = run("/bin/bash", os.path.join(self.code, "scripts", "ci", "test", "check-moved-docs_test.sh"))
        self.assertEqual((0, True), (code, bool(re.search(r"^RESULT: (?:[1-9]\d*) passed, 0 failed$", said, re.M))), said)


class Public(unittest.TestCase):
    def test_no_name_of_a_real_project_or_machine(self):
        """This plugin is published. The project's own names belong in its knowledge.yaml."""
        for path, content in tree(PLUGIN).items():
            content = content.replace(b"cmevietnam/claude-skills", b"")  # where the plugin itself lives
            self.assertIsNone(re.search(rb"(?i)/Users/[a-z]|\bcme|no" rb"scam|hver" rb"ity", content), path)


if __name__ == "__main__":
    unittest.main()

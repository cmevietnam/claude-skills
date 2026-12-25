"""What was closed after the first tests of `kb scan` were written: images that hide text, ref names, the time limit, the hook."""
import os
import shutil
import subprocess
import unittest
from unittest import mock

from helpers import OWN, PROJECT, ROOT, Knowledge, git, page
from scan_support import IMAGES, World, generic_key, token, write
import test_scan

from kblib import config, scan
from kblib.common import Problem


class Images(unittest.TestCase):
    def test_text_the_scanner_cannot_read_inside_an_image(self):
        for coding in ("utf-16-le", "utf-16-be"):
            world = World(self)
            world.stage({b"a.gif": IMAGES["gif"] + b"\xff" + ("note " + world.token().decode()).encode(coding)})
            world.fails("finding", "--staged", findings=[test_scan.line("a.gif")])

    def test_an_archive_inside_an_image(self):
        world = World(self)
        world.stage({b"a.png": IMAGES["png"] + b"PK\3\4rest"})
        self.assertIn("a.png", world.fails("not-text", "--staged").verdict)

    def test_the_real_images_of_the_documents_would_pass(self):
        folder = os.path.join(ROOT, "docs", "images")
        images = [os.path.join(f, n) for f, _, names in os.walk(folder) for n in names]
        for path in images:
            with open(path, "rb") as source:
                content = source.read()
            self.assertTrue(scan.IMAGE.match(content) and b"PK\3\4" not in content, path)


class Refs(unittest.TestCase):
    def test_a_secret_in_a_ref_name(self):
        world = World(self)
        for kind in ("heads", "tags"):
            world.fails("finding", "--push", stdin=test_scan.Push.row(world.base, ref="refs/%s/%s" % (kind, world.token().decode())), findings=["github-pat a ref name"])

    def test_a_local_ref_with_spaces_is_what_git_may_write(self):
        world = World(self)
        world.passes("--push", stdin=b":/a clean base " + world.base.encode() + b" refs/heads/x " + b"0" * 40 + b"\n", files=1, commits=1)


class Closed(unittest.TestCase):
    """Cases the mutation pass of 2026-12-21 showed to be untested."""

    def test_a_folder_named_tests_above_the_temporary_one_hides_nothing(self):
        world = World(self, tmp="tests/tmp").real()
        world.stage({b"a.md": b'api_key = "' + world.key() + b'"\n'})
        world.fails("finding", "--staged", findings=[test_scan.line("a.md", rule="generic-api-key")])

    def test_a_graft_hides_no_commit(self):
        world = World(self)
        bad = world.commit({b"a.md": world.token()})
        head = world.commit({b"a.md": b"clean\n"})
        write(os.path.join(world.repo, ".git", "info", "grafts"), head.encode() + b"\n")
        self.assertEqual("1", world.git("rev-list", "--count", head), "the fixture must hide the parent from git")
        world.fails("finding", "--range", head, findings=[test_scan.line("a.md")])
        self.assertTrue(bad)

    def test_a_tag_on_a_folder(self):
        world = World(self)
        world.tag("folder", world.git("rev-parse", "HEAD^{tree}"), b"clean")
        world.fails("range-invalid", "--range", "folder")
        world.fails("range-invalid", "--push", stdin=test_scan.Push.row(world.git("rev-parse", "folder"), ref="refs/tags/folder"))

    def test_a_merge_conflict_in_the_index(self):
        world = World(self)
        rows = b"".join(b"100644 %s %d\ta.md\0" % (world.blob(content).encode(), stage) for stage, content in ((1, b"base\n"), (2, b"ours\n"), (3, world.token())))
        world.git("update-index", "-z", "--index-info", stdin=rows)
        world.fails("internal", "--staged")

    def test_the_text_of_an_unexpected_error_is_not_printed(self):
        import argparse
        import io
        value, out = token().decode(), io.StringIO()
        with mock.patch.object(scan, "collect", side_effect=ValueError(value)):
            code = scan.scan(PROJECT, config.load(PROJECT), argparse.Namespace(staged=True, push=False, range=None), None, out)
        self.assertEqual((1, "kb scan: FAIL internal ValueError\n"), (code, out.getvalue()))

    def test_a_report_about_a_file_that_was_not_scanned(self):
        batch = mock.Mock(items=[None, None])
        good = {"RuleID": "r", "File": "../data/1.txt", "StartLine": 3}
        self.assertEqual([(1, "r", 3)], scan.findings([good], batch, "/top"))
        for path in ("/nowhere/1.txt", "../data/2.txt", "../data/x/1.txt", "1.txt", "../data/1.md", "../data/-1.txt", ""):
            with self.subTest(path), self.assertRaises(scan.Refused):
                scan.findings([dict(good, File=path)], batch, "/top")


class Limit(unittest.TestCase):
    def test_it_can_only_be_lowered(self):
        for given, expected in (("5", 5), ("0.5", 0.5), ("120", 120), ("100000", 120), ("0", 120), ("-1", 120), ("inf", 120), ("nan", 120), ("", 120), ("x", 120)):
            with mock.patch.dict(os.environ, KB_SCAN_TIMEOUT=given):
                self.assertEqual(expected, scan.limit(), given)


class Canaries(unittest.TestCase):
    def test_every_kind_of_rule_has_one_and_there_is_never_none(self):
        rules = [{c["rule"] for c in config.load(folder)["scanner"]["canaries"]} for folder in (PROJECT, OWN)]
        self.assertLessEqual({"github-pat", "known-secret-name", "generic-api-key"}, rules[0])
        self.assertLessEqual({"github-pat", "generic-api-key"}, rules[1], "a project may rename its own rules, not drop these")
        with self.assertRaises(Problem):
            world = World(self)
            before, rest = world.settings.split("  canaries:\n")
            write(os.path.join(world.repo, "knowledge.yaml"), (before + "  canaries: []\n  platforms:" + rest.split("  platforms:")[1]).encode())
            config.load(world.repo)

    def test_a_config_that_spares_only_the_generic_rules_is_noticed(self):
        world = World(self).real()
        path = os.path.join(world.repo, ".betterleaks.toml")
        with open(path, "a", encoding="utf-8") as out:
            out.write("\n[[allowlists]]\ntargetRules = ['generic-api-key']\npaths = ['''.*''']\n")
        world.stage({b"a.md": b'api_key = "' + world.key() + b'"\n'})
        world.fails("canary-missed", "--staged")


class Hook(unittest.TestCase):
    """The hook of this repository, a plain `git push`, the real scanner."""

    def test_what_a_plain_push_may_send(self):
        k = Knowledge({"docs/a.md": page("doc:a")})
        self.addCleanup(k.close)
        for name in (".githooks", "tools"):
            shutil.copytree(os.path.join(ROOT, name), os.path.join(k.shared, name), ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(os.path.join(PROJECT, ".betterleaks.toml"), k.shared)
        k.approve(k.shared, [".betterleaks.toml"])
        git(k.shared, "config", "core.hooksPath", ".githooks")
        git(k.shared, "add", "-A")
        git(k.shared, "commit", "-q", "-m", "tools")

        def push(*what):
            environment = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null")
            done = subprocess.run(["git", "-C", k.shared, "push", "-q", "origin", *what], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=environment)
            return done.returncode, done.stdout.decode()

        def commit(files, message="work"):
            k.write(k.shared, {p: c for p, c in files.items() if c is not None})
            for path in (p for p, c in files.items() if c is None):
                os.unlink(os.path.join(k.shared, path))
            git(k.shared, "add", "-A")
            git(k.shared, "commit", "-q", "-m", message)

        code, said = push("main")
        self.assertEqual(0, code, said)
        self.assertIn("kb scan: PASS", said)
        good = git(k.shared, "rev-parse", "HEAD")
        secret = token().decode()
        cases = {
            "a new file": ([{"docs/new.md": page("doc:new", secret)}], "finding"),
            "an older commit": ([{"docs/new.md": page("doc:new", secret)}, {"docs/new.md": page("doc:new")}], "finding"),
            "a raw report": ([{"archive/raw.md": 'api_key = "%s"\n' % generic_key().decode()}], "finding"),
            "a change nobody approved": ([{"notes/n.md": page("note:n")}], "not-approved"),
            "a rule broken and mended later": ([{"docs/new.md": "no front matter\n"}], "front-matter"),
        }
        for name, (commits, reason) in cases.items():
            with self.subTest(name):
                for files in commits:
                    commit(files)
                code, said = push("main")
                self.assertNotEqual(0, code)
                self.assertIn(reason, said)
                self.assertNotIn(secret, said)
                self.assertNotEqual(0, push("main:refs/heads/first-push-of-a-branch")[0])
                git(k.shared, "reset", "-q", "--hard", good)
        self.assertEqual("refs/heads/main " + good, git(k.remote, "for-each-ref", "--format=%(refname) %(objectname)"))
        self.assertEqual(0, push("main")[0], "nothing new is not an error")
        git(k.shared, "branch", "gone")
        self.assertEqual(0, push("gone")[0])
        self.assertEqual(0, push("--delete", "gone")[0])


if __name__ == "__main__":
    unittest.main()

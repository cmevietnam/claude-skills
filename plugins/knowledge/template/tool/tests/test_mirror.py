import io
import json
import os
import unittest

from helpers import Knowledge, git

from kblib import mirror
from kblib.common import Problem


class Mirror(unittest.TestCase):
    def setUp(self):
        self.k = Knowledge()
        self.addCleanup(self.k.close)
        self.code = os.path.join(self.k.base, "code")
        self.config = dict(self.k.config, mirrors=[{"repo": "app", "type": "doc", "paths": ["docs/a.md", "docs/b.md"]}])
        git(self.k.base, "init", "-q", "-b", "main", self.code)
        self.first = self.commit({"docs/a.md": "one\n", "docs/b.md": "two\n", "docs/c.md": "not listed\n"})

    def commit(self, files):
        self.k.write(self.code, {p: c for p, c in files.items() if c is not None})
        for path in (p for p, c in files.items() if c is None):
            os.unlink(os.path.join(self.code, path))
        git(self.code, "add", "-A")
        git(self.code, "commit", "-q", "-m", "x")
        return git(self.code, "rev-parse", "HEAD")

    def copy(self, revision="HEAD"):
        out = io.StringIO()
        self.assertEqual(0, mirror.mirror(self.k.shared, self.config, "app", self.code, revision, out))
        return out.getvalue(), git(self.k.shared, "status", "--porcelain", "-uall").split("\n")

    def saved(self):
        git(self.k.shared, "add", "-A")
        git(self.k.shared, "commit", "-q", "-m", "mirror")

    def facts(self):
        with open(os.path.join(self.k.shared, "mirror/app/SOURCE.json"), encoding="utf-8") as source:
            return json.load(source)

    def test_only_what_is_listed_and_the_commit_it_came_from(self):
        said, changed = self.copy()
        self.assertIn("2 files, 2 changed", said)
        self.assertEqual(["?? mirror/app/SOURCE.json", "?? mirror/app/docs/a.md", "?? mirror/app/docs/b.md"], changed)
        self.assertEqual(("app", self.first), (self.facts()["repo"], self.facts()["sha"]))

    def test_a_commit_is_read_and_not_the_working_tree(self):
        self.k.write(self.code, {"docs/a.md": "not committed\n"})
        self.copy()
        with open(os.path.join(self.k.shared, "mirror/app/docs/a.md"), encoding="utf-8") as source:
            self.assertEqual("one\n", source.read())

    def test_a_change_elsewhere_changes_nothing_here(self):
        self.copy()
        self.saved()
        self.commit({"docs/c.md": "changed\n"})
        self.assertEqual([""], self.copy()[1])
        changed = self.commit({"docs/a.md": "one, changed\n"})
        self.assertEqual({"mirror/app/SOURCE.json", "mirror/app/docs/a.md"}, {row.split(" ")[-1] for row in self.copy()[1]})
        self.assertEqual(changed, self.facts()["sha"])

    def test_a_file_edited_here_or_no_longer_listed_is_put_right(self):
        self.copy()
        self.saved()
        self.k.write(self.k.shared, {"mirror/app/docs/a.md": "edited here\n", "mirror/app/docs/old.md": "left over\n"})
        self.assertIn("2 changed", self.copy()[0])
        self.assertFalse(os.path.exists(os.path.join(self.k.shared, "mirror/app/docs/old.md")))

    def test_a_renamed_file_stops_the_copy_and_changes_nothing(self):
        self.copy()
        self.saved()
        self.commit({"docs/b.md": None, "docs/new-b.md": "two\n", "docs/a.md": "newer\n"})
        with self.assertRaises(Problem) as caught:
            self.copy()
        self.assertIn("docs/b.md", str(caught.exception))
        self.assertEqual("", git(self.k.shared, "status", "--porcelain"))

    def test_what_is_not_a_text_file_or_a_plain_path_is_refused(self):
        os.symlink("a.md", os.path.join(self.code, "docs/link.md"))
        self.commit({"docs/bin.md": b"\0"})
        for path in ("docs/link.md", "docs/bin.md", "docs", "../x.md", "/etc/hosts", "docs/../docs/a.md", "SOURCE.json"):
            self.config["mirrors"][0]["paths"] = [path]
            with self.subTest(path):
                self.assertRaises(Problem, self.copy)


if __name__ == "__main__":
    unittest.main()

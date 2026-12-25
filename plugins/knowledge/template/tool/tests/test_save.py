"""kb edit and kb save with real git, two sessions at once, and the gates in front of every push."""
import io
import os
import unittest

from helpers import Knowledge, git, page

from kblib import save
from kblib.common import Problem


class Saving(unittest.TestCase):
    def setUp(self):
        self.k = Knowledge({"docs/a.md": page("doc:a", "one\ntwo\nthree\n")})
        self.addCleanup(self.k.close)

    def on_main(self, path):
        return git(self.k.remote, "show", "main:" + path)

    def test_two_sessions_on_different_files(self):
        one, two = self.k.edit("one"), self.k.edit("two")
        self.k.write(one, {"docs/one.md": page("doc:one")})
        self.k.write(two, {"docs/two.md": page("doc:two")})
        self.assertEqual(0, self.k.save(one)[0])
        self.assertEqual(0, self.k.save(two)[0])
        self.assertIn("doc:one", self.on_main("docs/one.md"))
        self.assertIn("doc:two", self.on_main("docs/two.md"))
        self.assertTrue(os.path.exists(os.path.join(self.k.shared, "docs/two.md")), "the shared clone follows main")
        self.assertEqual(["staged", "origin/main..HEAD"] * 2, self.k.scans)

    def test_two_sessions_on_the_same_line(self):
        one, two = self.k.edit("one"), self.k.edit("two")
        self.k.write(one, {"docs/a.md": page("doc:a", "one\nfirst\nthree\n")})
        self.k.write(two, {"docs/a.md": page("doc:a", "one\nsecond\nthree\n")})
        self.assertEqual(0, self.k.save(one)[0])
        code, said = self.k.save(two)
        self.assertEqual(1, code)
        self.assertIn("same lines in: docs/a.md", said)
        self.assertIn("first", self.on_main("docs/a.md"))
        with self.assertRaises(Problem):
            self.k.save(two)
        git(two, "add", "docs/a.md")
        self.assertIn("conflict marker", self.k.save(two)[1])
        self.k.write(two, {"docs/a.md": page("doc:a", "one\nfirst and second\nthree\n")})
        self.assertEqual(0, self.k.save(two)[0])
        self.assertIn("first and second", self.on_main("docs/a.md"))

    def test_a_push_that_lost_the_race_merges_and_tries_again(self):
        one, two = self.k.edit("one"), self.k.edit("two")
        self.k.write(one, {"docs/one.md": page("doc:one")})
        self.k.write(two, {"docs/two.md": page("doc:two")})
        rounds = []

        def scan(repo, config, options, stdin, out):
            if options.range and not rounds:
                rounds.append(1)
                self.assertEqual(0, self.k.save(two)[0])  # another session pushes between our merge and our push
            return 0
        self.assertEqual(0, self.k.save(one, scan=scan)[0])
        self.assertIn("doc:one", self.on_main("docs/one.md"))
        self.assertIn("doc:two", self.on_main("docs/two.md"))

    def test_it_gives_up_after_three_refusals(self):
        hook = os.path.join(self.k.remote, "hooks", "pre-receive")
        self.k.write(self.k.remote, {"hooks/pre-receive": "#!/bin/sh\necho no >&2\nexit 1\n"})
        os.chmod(hook, 0o755)
        one = self.k.edit("one")
        self.k.write(one, {"docs/one.md": page("doc:one")})
        with self.assertRaises(Problem) as caught:
            self.k.save(one)
        self.assertIn("refused", str(caught.exception))

    def test_nothing_is_committed_when_the_check_or_the_scan_fails(self):
        one = self.k.edit("one")
        before = git(one, "rev-parse", "HEAD")
        self.k.write(one, {"docs/one.md": "# no front matter\n"})
        code, said = self.k.save(one)
        self.assertEqual((1, []), (code, self.k.scans))
        self.assertIn("no front matter", said)
        self.k.write(one, {"docs/one.md": page("doc:one")})
        self.assertEqual(1, self.k.save(one, scan=lambda *a: 1)[0])
        self.assertEqual(before, git(one, "rev-parse", "HEAD"))
        self.assertEqual(before, git(self.k.remote, "rev-parse", "main"))

    def test_nothing_is_pushed_when_the_scan_of_the_range_fails(self):
        one = self.k.edit("one")
        self.k.write(one, {"docs/one.md": page("doc:one")})
        self.assertEqual(1, self.k.save(one, scan=lambda r, c, options, i, o: 1 if options.range else 0)[0])
        self.assertEqual(git(self.k.shared, "rev-parse", "HEAD"), git(self.k.remote, "rev-parse", "main"))
        self.assertEqual(0, self.k.save(one)[0], "the commit waits in the worktree and is pushed by the next save")

    def test_a_commit_made_by_hand_is_checked_too(self):
        one = self.k.edit("one")
        self.k.write(one, {"notes/n.md": page("note:n")})
        git(one, "add", "-A")
        git(one, "commit", "-q", "-m", "by hand")
        code, said = self.k.save(one)
        self.assertEqual(1, code)
        self.assertIn("not-approved", said)

    def test_a_gated_change_waits_for_the_owner(self):
        one = self.k.edit("one")
        self.k.write(one, {"notes/n.md": page("note:n")})
        self.assertEqual(1, self.k.save(one)[0])
        self.k.approve(one, ["notes/n.md"])
        self.assertEqual(0, self.k.save(one)[0])

    def test_the_shared_clone_is_not_a_place_to_save(self):
        with self.assertRaises(Problem) as caught:
            self.k.save(self.k.shared)
        self.assertIn("only read", str(caught.exception))

    def test_nothing_to_save(self):
        self.assertIn("Nothing to save", self.k.save(self.k.edit("one"))[1])

    def test_a_shared_clone_somebody_edited_is_left_alone(self):
        self.k.write(self.k.shared, {"docs/a.md": page("doc:a", "mine\n")})
        one = self.k.edit("one")
        self.k.write(one, {"docs/a.md": page("doc:a", "theirs\n")})
        code, said = self.k.save(one)
        self.assertEqual(0, code)
        self.assertIn("was not updated", said)
        with open(os.path.join(self.k.shared, "docs/a.md"), encoding="utf-8") as source:
            self.assertIn("mine", source.read())

    def test_done(self):
        def done():
            return save.edit(self.k.shared, self.k.config, "one", True, io.StringIO())
        one = self.k.edit("one")
        self.k.write(one, {"docs/one.md": page("doc:one")})
        with self.assertRaises(Problem) as caught:
            done()
        self.assertIn("not saved", str(caught.exception))
        git(one, "add", "-A")
        git(one, "commit", "-q", "-m", "x")
        with self.assertRaises(Problem) as caught:
            done()
        self.assertIn("1 commits that are not on origin/main", str(caught.exception))
        self.assertEqual(0, self.k.save(one)[0])
        self.assertEqual(0, done())
        self.assertFalse(os.path.exists(one))
        self.assertRaises(Problem, self.k.edit, "Bad Name")


if __name__ == "__main__":
    unittest.main()

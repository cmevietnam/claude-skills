import json
import os
import unittest

from helpers import Knowledge, git

from kblib import ingest, miniyaml
from kblib.common import Problem

RULE = """  - name: %s
    repo: %s
    root: %s
    include: [%s]
    destination: %s
    type: %s
    other_files: %s
"""


class Ingest(unittest.TestCase):
    def setUp(self):
        self.k = Knowledge({})
        self.addCleanup(self.k.close)
        self.code = os.path.join(self.k.base, "code")
        self.loose = os.path.join(self.k.base, "loose")
        self.k.write(self.code, {"plans/a/plan.md": "---\ntitle: Old title\nstatus: pending\n---\n# Pay by QR #1\n\nbody\n", "plans/a/phase-01.md": "no heading\n",
                                 "plans/a/run.sh": "echo hi\n", "docs/prd.md": "# PRD\n", "docs/live.md": "# Live\n", "docs/pic.png": "\0binary"})
        git(self.k.base, "init", "-q", "-b", "main", self.code)
        git(self.code, "add", "-A")
        git(self.code, "commit", "-q", "-m", "x")
        git(self.code, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.k.write(self.loose, {"a/plan.md": "---\ntitle: Old title\nstatus: pending\n---\n# Pay by QR #1\n\nbody\n", "260105-new/plan.md": "# New\n\nsecret 42 here\n",
                                  "note_one.md": "---\nname: one\ndescription: about one\n---\n\nText\n"})
        self.target = os.path.join(self.k.base, "staging")
        self.rules([("plans", "code", "plans", "'**'", "plans", "plan", "archive"), ("docs", "code", "docs", "prd.md", "docs/product", "doc", "refuse")])

    def rules(self, rules):
        self.config = dict(self.k.config, repos=[{"id": "code", "kind": "git", "path": self.code, "url": "u", "branch": "main"}, {"id": "loose", "kind": "snapshot", "path": self.loose}],
                           sources=miniyaml.parse("sources:\n" + "".join(RULE % r for r in rules))["sources"])

    def table(self, name, head, *rows):
        path = os.path.join(self.k.base, name)
        with open(path, "w", encoding="utf-8") as out:
            out.write("\n".join(["\t".join(head)] + ["\t".join(r) for r in rows]) + "\n")
        return path

    def run_it(self, decisions=None, redactions=None):
        rows, problems = ingest.ingest(self.k.shared, self.config, self.target, decisions, redactions)
        return {(r[1], r[2]): r[4:] for r in rows}, problems

    def read(self, path):
        with open(os.path.join(self.target, path), encoding="utf-8") as source:
            return source.read()

    def test_files_get_front_matter_and_a_row(self):
        rows, problems = self.run_it()
        self.assertEqual([], problems)
        self.assertEqual(["moved", "plans/a/plan.md", "whole"], rows[("code", "plans/a/plan.md")])
        self.assertEqual("archive/plans/a/run.sh", rows[("code", "plans/a/run.sh")][1])
        plan, part = self.read("plans/a/plan.md"), self.read("plans/a/phase-01.md")
        for expected in ("id: plan:a\n", "type: plan\n", 'title: "Pay by QR #1"\n', "status: unverified\n", "\n# Pay by QR #1\n"):
            self.assertIn(expected, plan)
        self.assertNotIn("pending", plan)
        self.assertIn("type: plan-part\n", part)
        self.assertNotIn("status:", part)
        self.assertRegex(plan, r"source: \"?code:plans/a/plan.md@[0-9a-f]{12}")

    def test_what_no_rule_reads_is_listed(self):
        self.assertEqual([("code", "docs/live.md"), ("code", "docs/pic.png")], ingest.unmatched(self.k.shared, self.config, [("code", "docs/")]))

    def test_the_same_content_comes_in_once(self):
        self.rules([("plans", "code", "plans", "'**'", "plans", "plan", "archive"), ("loose", "loose", '"."', "'*/plan.md'", "plans", "plan", "archive")])
        rows, problems = self.run_it()
        self.assertEqual([], problems)
        self.assertEqual("duplicate", rows[("loose", "a/plan.md")][0])
        self.assertIn("updated: \"2026-01-05\"", self.read("plans/260105-new/plan.md"))

    def test_two_different_files_never_share_a_destination(self):
        self.k.write(self.loose, {"a/plan.md": "# Another\n"})
        self.rules([("plans", "code", "plans", "'**'", "plans", "plan", "archive"), ("loose", "loose", '"."', "'a/*'", "plans", "plan", "archive")])
        problems = self.run_it()[1]
        self.assertIn("both go to plans/a/plan.md", problems[0])
        self.assertFalse(os.path.exists(self.target), "nothing is written when something is wrong")

    def test_a_file_of_two_rules_is_an_error(self):
        self.rules([("one", "code", "docs", "prd.md", "docs/product", "doc", "refuse"), ("two", "code", "docs", "'*.md'", "docs/design", "doc", "refuse")])
        self.assertIn("matched by the rules one and two", self.run_it()[1][0])

    def test_other_files(self):
        for policy, expected in (("refuse", None), ("keep", "docs/product/pic.png"), ("archive", "-")):
            self.rules([("pics", "code", "docs", "pic.png", "docs/product", "doc", policy)])
            rows, problems = self.run_it()
            self.assertEqual(expected is None, bool(problems), policy)
            if expected:
                self.assertEqual(expected, rows[("code", "docs/pic.png")][1])
            if os.path.exists(self.target):
                os.system("rm -r '%s'" % self.target)

    def test_a_plan_folder_needs_a_plan(self):
        self.rules([("plans", "code", "plans", "'a/phase-*.md'", "plans", "plan", "archive")])
        self.assertEqual(["plans/a has no plan.md"], self.run_it()[1])

    def test_passages_and_files_are_left_out_as_decided(self):
        self.rules([("loose", "loose", '"."', "'260105-new/*'", "plans", "plan", "archive"), ("docs", "code", "docs", "prd.md", "docs/product", "doc", "refuse")])
        cut = self.table("r.tsv", ["repo", "path", "remove", "write"], ["loose", "260105-new/plan.md", json.dumps("secret 42 here"), json.dumps("secret [n] here")])
        out = self.table("d.tsv", ["repo", "path", "action", "reason"], ["code", "docs/prd.md", "restricted", "prices"])
        rows, problems = self.run_it(out, cut)
        self.assertEqual([], problems)
        self.assertIn("secret [n] here", self.read("plans/260105-new/plan.md"))
        self.assertEqual("passages removed", rows[("loose", "260105-new/plan.md")][2])
        self.assertEqual(["restricted", "-", "prices"], rows[("code", "docs/prd.md")])

    def test_a_decision_that_no_longer_applies_stops_the_import(self):
        cut = self.table("r.tsv", ["repo", "path", "remove", "write"], ["code", "docs/prd.md", json.dumps("gone"), json.dumps("x")])
        self.assertIn("no longer holds a passage", self.run_it(None, cut)[1][0])
        out = self.table("d.tsv", ["repo", "path", "action", "reason"], ["code", "docs/nothing.md", "restricted", "prices"])
        self.assertIn("no rule reads it", self.run_it(out)[1][0])

    def test_a_note_says_it_is_a_copy(self):
        self.rules([("notes", "loose", '"."', "'note_*.md'", "notes", "note", "refuse")])
        self.assertEqual([], self.run_it()[1])
        note = self.read("notes/note_one.md")
        self.assertIn("id: note:note_one\n", note)
        self.assertIn("\n# Note one\n\n> Copy of a working note of Claude", note)
        self.assertIn("\nabout one\n\nText\n", note)

    def test_it_never_writes_into_the_repository_or_over_something(self):
        self.target = os.path.join(self.k.shared, "x")
        self.assertRaises(Problem, self.run_it)
        self.target = self.loose
        self.assertRaises(Problem, self.run_it)

    def test_globs(self):
        for pattern, yes, no in (("*.md", "a.md", "x/a.md"), ("**/*.md", "a.md", "a.txt"), ("**/*.md", "x/y/a.md", "x/y/a.mdx"), ("*/reports/**", "a/reports/x/y", "reports/x"), ("a?.md", "ab.md", "a/.md")):
            self.assertTrue(ingest.glob(pattern).match(yes), (pattern, yes))
            self.assertFalse(ingest.glob(pattern).match(no), (pattern, no))


if __name__ == "__main__":
    unittest.main()

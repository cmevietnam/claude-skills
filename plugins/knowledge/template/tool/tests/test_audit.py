"""kb audit and kb import: what they propose and write, on a small code repository."""
import os
import subprocess
import sys
import time
import unittest

from helpers import ROOT, Knowledge, git

FILES = {
    "README.md": "# App\n", "docs/api.md": "# API\n", "docs/prd.md": "# PRD\ncall 0912 " + "345 678\n", "docs/old/notes.md": "# a\n", "plans/x/notes.md": "# b\n",
    "docs/brief.docx": b"PK\3\4\0\xff", "docs/flow.png": b"\x89PNG\0", "plans/x/plan.md": "# X\nsee docs/prd.md\n", "plans/x/run.sh": "echo\n",
    "mobile/CLAUDE.md": "rules\n", "backend/testdata/case.md": "data\n", "mobile/docs/screens.md": "# Screens\n",
    "backend/main.go": "// The contract is in docs/api.md.\n// See notes.md, and ../docs/screens.md.\n", "web/logo.svg": "<svg/>\n", "backend/reports/handler.go": "package reports\n",
    ".scanignore": "docs/prd.md:3\n",
    "scripts/check.sh": "grep x docs/api.md\n", "web/data.js": "a" * 900_000 + "\n" + "b/" * 40_000, "scripts/big.txt": "docs/prd.md " * 100_000,
}


class Code(unittest.TestCase):
    def setUp(self):
        self.k = Knowledge()
        self.addCleanup(self.k.close)
        self.code = os.path.join(self.k.base, "code")
        self.k.write(self.code, FILES)
        os.symlink("docs/prd.md", os.path.join(self.code, "PRODUCT.md"))
        git(self.k.base, "init", "-q", "-b", "main", self.code)
        git(self.code, "add", "-A")
        git(self.code, "commit", "-q", "-m", "x")
        git(self.code, "update-ref", "refs/remotes/origin/main", "HEAD")

    def kb(self, *arguments):
        done = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "kb.py"), "--repo", self.k.shared, *arguments], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return done.returncode, done.stdout.decode(), done.stderr.decode()

    def audit(self, *more):
        code, out, said = self.kb("audit", self.code, *more)
        self.assertEqual(0, code, said)
        rows = [line.split("\t") for line in out.splitlines()]
        self.assertEqual(["proposal", "path", "reason", "private_values"], rows[0])
        return {row[1]: (row[0], row[2], row[3]) for row in rows[1:]}


class Audit(Code):
    def test_every_document_gets_one_proposal_and_code_gets_none(self):
        found = self.audit()
        self.assertEqual({"README.md", "docs/api.md", "docs/prd.md", "docs/old/notes.md", "docs/brief.docx", "docs/flow.png", "plans/x/plan.md", "plans/x/notes.md",
                          "plans/x/run.sh", "mobile/CLAUDE.md", "mobile/docs/screens.md", "backend/testdata/case.md"}, set(found))

    def test_long_lines_are_read_once(self):
        started = time.monotonic()
        self.audit()
        self.assertLess(time.monotonic() - started, 20, "a pattern that tries a long word again from each of its letters takes hours")

    def test_what_code_cites_stays_and_is_mirrored(self):
        found = self.audit()
        self.assertEqual(("mirror", "cited by backend/main.go and 1 more"), found["docs/api.md"][:2])
        self.assertEqual("mirror", found["mobile/docs/screens.md"][0], "a comment may name it from its own folder")

    def test_a_name_two_documents_have_cites_neither(self):
        found = self.audit()
        self.assertEqual(("move", "move"), (found["docs/old/notes.md"][0], found["plans/x/notes.md"][0]))

    def test_a_document_or_a_huge_file_is_no_citation(self):
        self.assertEqual(("move", "no code cites it"), self.audit()["docs/prd.md"][:2])

    def test_what_a_tool_finds_by_name_or_folder_stays(self):
        found = self.audit()
        self.assertEqual(["stay"] * 3, [found[p][0] for p in ("README.md", "mobile/CLAUDE.md", "backend/testdata/case.md")])

    def test_private_values_and_files_that_are_not_text_are_said(self):
        found = self.audit()
        self.assertEqual(("1", "0"), (found["docs/prd.md"][2], found["docs/api.md"][2]))
        self.assertIn("not text", found["docs/brief.docx"][1])

    def test_it_reads_the_commit_and_not_the_folder(self):
        self.k.write(self.code, {"docs/draft.md": "# Draft\n", "backend/main.go": "package main\n"})
        self.assertNotIn("docs/draft.md", self.audit())
        self.assertEqual("mirror", self.audit()["docs/api.md"][0])
        code, _, said = self.kb("audit", self.code, "--revision", "no-such-branch")
        self.assertEqual((1, False), (code, "Traceback" in said))


class Import(Code):
    def settings(self, include):
        rule = "sources:\n  - name: docs\n    repo: app\n    root: docs\n    include: [%s]\n    destination: docs/product\n    type: doc\n    other_files: refuse\n" % include
        with open(os.path.join(self.k.shared, "knowledge.yaml"), encoding="utf-8") as source:
            text = source.read()
        self.assertIn("sources: []\n", text)
        self.k.write(self.k.shared, {"knowledge.yaml": text.replace("sources: []\n", rule).replace('"../app"', '"../code"')})

    def test_it_writes_the_files_and_where_they_came_from(self):
        self.settings("prd.md, api.md")
        self.k.write(self.k.base, {"left.tsv": "repo\tpath\taction\treason\napp\tdocs/api.md\tleft\tstays with the code\n"})
        target = os.path.join(self.k.base, "staging")
        code, out, said = self.kb("import", "--to", target, "--decisions", os.path.join(self.k.base, "left.tsv"))
        self.assertEqual((0, True), (code, "imported: 1 files" in out and "1 left out" in out), said)
        with open(os.path.join(target, "docs/product/prd.md"), encoding="utf-8") as source:
            self.assertIn("id: doc:product/prd\n", source.read())
        with open(os.path.join(target, "meta/path-map.tsv"), encoding="utf-8") as source:
            self.assertEqual("repo\told\tnew\napp\tdocs/prd.md\tdocs/product/prd.md\n", source.read())
        with open(os.path.join(target, "meta/manifest.tsv"), encoding="utf-8") as source:
            self.assertEqual(3, len(source.read().splitlines()))

    def test_a_problem_writes_nothing(self):
        self.settings("prd.md, brief.docx")
        target = os.path.join(self.k.base, "staging")
        code, _, said = self.kb("import", "--to", target)
        self.assertEqual((1, True, False), (code, "nothing was written" in said, os.path.exists(target)))


if __name__ == "__main__":
    unittest.main()

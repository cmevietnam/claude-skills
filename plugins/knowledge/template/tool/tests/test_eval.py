"""tools/eval.py: which answers count, and how many a group may miss."""
import os
import subprocess
import sys
import unittest

from helpers import ROOT, Knowledge, page

SECTION = "  - id: %s\n    group: %s\n    kind: search\n    query: \"%s\"\n    file: docs/a.md\n    heading: \"%s\"\n"


class Eval(unittest.TestCase):
    def setUp(self):
        self.k = Knowledge({"docs/a.md": page("doc:a", "intro\n\n## Roll back\n\nsteps kangaroo\n\n## Limits\n\nnone wallaby\n"),
                            "features/f.md": page("feature:f", "words\n", prs="[7]")})
        self.addCleanup(self.k.close)

    def run_on(self, questions):
        path = os.path.join(self.k.base, "q.yaml")
        with open(path, "w", encoding="utf-8") as out:
            out.write("questions:\n" + questions)
        done = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "eval.py"), path, "--repo", self.k.shared],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        return done.returncode, done.stdout.decode()

    def test_the_section_counts_and_not_only_the_file(self):
        self.assertEqual(0, self.run_on(SECTION % ("a", "operate", "kangaroo", "Roll back"))[0])
        code, out = self.run_on(SECTION % ("a", "operate", "kangaroo", "Limits"))
        self.assertEqual(1, code)
        self.assertIn("MISSED  kangaroo -> docs/a.md > Roll back", out)

    def test_each_group_has_its_own_allowance(self):
        good, bad = ("kangaroo", "Roll back"), ("kangaroo", "Limits")
        for group, misses, code in (("operate", 1, 1), ("why", 1, 0), ("why", 2, 1), ("origin", 1, 0), ("limit", 2, 1)):
            asked = [good] + [bad] * misses
            text = "".join(SECTION % ("%s%d" % (group, i), group, *q) for i, q in enumerate(asked))
            self.assertEqual(code, self.run_on(text)[0], (group, misses))

    def test_relations_and_questions_without_an_answer(self):
        graph = "  - id: g\n    group: origin\n    kind: graph\n    query: \"feature:f\"\n    ids: [\"app#%d\"]\n"
        self.assertEqual(0, self.run_on(graph % 7)[0])
        self.assertIn("no relation to app#8", self.run_on(graph % 8)[1])
        self.k.write(self.k.shared, {"features/f.md": page("feature:f", "words and #912\n", prs="[7]")})
        self.assertIn("no relation to app#912", self.run_on(graph % 912)[1], "`kb graph` does not show it by itself")
        none = "  - id: n1\n    group: none\n    kind: none\n    query: \"zebra\"\n"
        code, out = self.run_on(none)
        self.assertEqual(1, code, "a file in which nothing can be scored proves nothing")
        self.assertIn("reader  zebra", out)


if __name__ == "__main__":
    unittest.main()

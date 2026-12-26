import json
import multiprocessing
import os
import shutil
import subprocess
import sys
import time
import unittest

from helpers import ROOT, Knowledge, git, page

from kblib import index, words
from kblib.common import Problem


def _reader(folder, stop, reads, out):
    from kblib import config
    settings, wrong = config.load(folder), []
    while not stop.is_set():
        try:
            db, _ = index.build(folder, settings)
            if not index.find(db, "alpha beta"):
                wrong.append("no result")
            db.close()
        except Exception as error:  # noqa: BLE001
            wrong.append(repr(error))
        reads.value += 1
    out.put(wrong[:3])


class Search(unittest.TestCase):
    def setUp(self):
        self.k = Knowledge({
            "docs/pay.md": page("doc:pay", "# Payments\n\nintro\n\n## Đối soát thanh toán\n\nalpha beta\n\n```\n# not a heading\n```\n\n### Hoàn tiền\n\nrefund `api/x/y.go` see [old](../plans/p/plan.md)\n"),
            "features/slug.md": page("feature:slug", "alpha\n", prs="[553]", migrations="['166']", code_paths="[api/slug.go]"),
            "plans/p/plan.md": page("plan:p", "alpha beta alpha beta migration 166 and #553 and #12\n", status="superseded"),
            "plans/p/part.md": page("plan-part:x", "gamma alpha\n", id="plan:p-part", status=None),
            "plans/q/plan.md": page("plan:q", "alpha beta `docs/prd.md`\n", status="unverified", supersedes="[plan:p]", features="[slug]"),
            "archive/raw.md": "# Raw\n\nalpha beta zulu\n", "docs/prd.md": page("doc:prd", "one\n"),
            "mirror/app/docs/live.md": "# Live\n\nmirrored words, see `docs/old-name.md`\n",
            "mirror/app/SOURCE.json": json.dumps({"repo": "app", "sha": "a" * 40, "date": "2026-12-21"}),
            "meta/path-map.tsv": "repo\told\tnew\napp\tdocs/old-name.md\tdocs/prd.md\napp\tplans/raw.md\tarchive/raw.md\n"
                                 "app\tplans/run.log\tarchive/run.log\n",
        })
        self.addCleanup(self.k.close)

    def db(self, checkout=None):
        db, self.rebuilt = index.build(self.k.shared, self.k.config, checkout)
        self.addCleanup(db.close)
        return db

    def paths(self, query, **more):
        return [row[0] for row in index.find(self.db(), query, **more)]

    def test_accents_and_d_with_a_stroke_are_optional(self):
        for query in ("đối soát", "doi soat", "ĐỐI SOÁT", "Hoàn tiền", "hoan tien"):
            self.assertEqual("docs/pay.md", self.paths(query)[0], query)

    def test_a_result_names_the_section_and_its_line(self):
        path, line, heading = index.find(self.db(), "refund")[0][:3]
        with open(os.path.join(self.k.shared, path), encoding="utf-8") as source:
            self.assertEqual("### Hoàn tiền", source.read().split("\n")[line - 1])
        self.assertEqual("Payments > Đối soát thanh toán > Hoàn tiền", heading)

    def test_live_documents_come_first_and_replaced_plans_last(self):
        self.assertEqual(["docs/pay.md", "plans/q/plan.md", "plans/p/plan.md"], self.paths("alpha beta", limit=3))

    def test_a_part_has_the_status_of_its_plan(self):
        self.assertEqual("superseded", index.find(self.db(), "gamma")[0][6])

    def test_the_archive_is_searched_only_on_request(self):
        self.assertEqual([], self.paths("zulu"))
        self.assertEqual(["archive/raw.md"], self.paths("zulu", archive=True))

    def test_identifiers_and_punctuation_are_plain_words(self):
        for query in ("api/x/y.go", "#553", 'say "alpha" beta', "alpha AND", "beta*", "(alpha", "migration:166", "what is alpha?", "NEAR alpha"):
            self.assertTrue(self.paths(query), query)
        self.assertRaises(Problem, self.paths, "?!")

    def test_all_words_first_then_any(self):
        self.assertEqual("plans/p/part.md", self.paths("gamma alpha")[0])
        self.assertEqual("plans/p/part.md", self.paths("gamma nosuchword")[0])

    def test_forms_of_a_word_and_the_weight_of_a_heading(self):
        self.k.write(self.k.shared, {"docs/h.md": page("doc:h", "# H\n\nword\n\n## Adding a tenant\n\nshort\n\n## Notes\n\nwe add a tenant, add it, a tenant is added, tenant add\n")})
        for query in ("add tenant", "adding tenants", "added tenant"):
            self.assertEqual("H > Adding a tenant", index.find(self.db(), query)[0][2], query)
        for family in (("add", "adds", "added", "adding"), ("migrate", "migrates", "migrated", "migrating"), ("policy", "policies"), ("pass", "passes", "passing"), ("run", "running", "runs")):
            self.assertEqual(1, len({words.stem(w) for w in family}), family)
        for word in ("status", "khong", "trang", "chung", "đ", "v1", "2026", "sha256", "is", "ing"):
            self.assertEqual(word, words.stem(word))

    def test_the_mirror_shows_its_commit(self):
        self.assertEqual("a" * 9, index.find(self.db(), "mirrored")[0][7])

    def test_a_checkout_reads_its_own_copy(self):
        for name, word in (("one", "wordone"), ("two", "wordtwo")):
            self.k.write(self.k.base, {"%s/docs/live.md" % name: "# Live\n\n%s\n" % word})
        one, two = (("app", os.path.join(self.k.base, n)) for n in ("one", "two"))
        first, second = self.db(one), self.db(two)
        self.assertTrue(index.find(first, "wordone"))
        self.assertFalse(index.find(first, "wordtwo"))
        self.assertTrue(index.find(second, "wordtwo"))
        self.assertFalse(index.find(self.db(), "wordone"))
        shutil.rmtree(one[1])
        index.build(self.k.shared, self.k.config, force=True)[0].close()
        self.assertEqual(2, len(os.listdir(os.path.join(self.k.shared, "index"))), "the index of a removed checkout goes away")

    def test_a_folder_whose_mark_is_not_written_yet_is_kept(self):
        self.db()
        for mark in (None, ""):
            other = os.path.join(self.k.shared, "index", "0123456789abcdef")
            os.makedirs(other, exist_ok=True)
            if mark is not None:
                self.k.write(other, {"checkout": mark})
            index.build(self.k.shared, self.k.config, force=True)[0].close()
            self.assertTrue(os.path.isdir(other), repr(mark))

    def test_it_is_rebuilt_only_when_a_file_changed(self):
        self.db()
        self.assertTrue(self.rebuilt)
        self.db()
        self.assertFalse(self.rebuilt)
        self.k.write(self.k.shared, {"docs/new.md": page("doc:new", "newword\n")})
        self.assertEqual(["docs/new.md"], self.paths("newword"))
        os.unlink(os.path.join(self.k.shared, "docs/new.md"))
        self.assertEqual([], self.paths("newword"))

    def test_graph(self):
        db = self.db()
        near = {(r, a, n) for _, r, a, n, _ in index.graph(db, "app:mig:166")}
        self.assertEqual({("migration", "<-", "feature:slug")}, near)
        self.assertIn(("mentions", "<-", "plan:p"), {(r, a, n) for _, r, a, n, _ in index.graph(db, "app:mig:166", mentions=True)})
        two = {n: d for d, _, _, n, _ in index.graph(db, "app:mig:166", depth=3)}
        self.assertEqual({"feature:slug": 1, "app#553": 2, "app:api/slug.go": 2, "plan:q": 2, "plan:p": 3}, two)
        self.assertEqual(["plan:q"], [n for _, _, _, n, _ in index.graph(db, "feature:slug", direction="in")])

    def test_a_cycle_ends(self):
        self.k.write(self.k.shared, {"docs/x.md": page("doc:x", "[y](y.md)\n"), "docs/y.md": page("doc:y", "[z](z.md)\n"), "docs/z.md": page("doc:z", "[x](x.md) [z](z.md)\n")})
        found = index.graph(self.db(), "doc:x", depth=50, direction="out", mentions=True)
        self.assertEqual([(1, "doc:y"), (2, "doc:z")], [(d, n) for d, _, _, n, _ in found])

    def test_a_document_named_by_its_old_path_is_found(self):
        self.assertIn("doc:prd", [n for _, _, _, n, _ in index.graph(self.db(), "app:docs/live.md", mentions=True)])

    def test_names_people_type(self):
        db = self.db()
        for given, full in (("#553", "app#553"), ("mig:166", "app:mig:166"), ("slug", "feature:slug"), ("docs/pay.md", "doc:pay"), ("plan:p", "plan:p"), ("api/slug.go", "app:api/slug.go")):
            self.assertEqual(full, index.lookup(db, given, "app"))
        with self.assertRaises(Problem) as caught:
            index.lookup(db, "pay-no", "app")
        self.assertIn("nothing is called", str(caught.exception))

    def test_a_file_that_cannot_be_read_is_reported_not_hidden(self):
        self.k.write(self.k.shared, {"docs/bad.md": "---\nid: x\n"})
        self.assertIn("docs/bad.md", index.problems(self.db())[0])
        self.assertTrue(self.paths("alpha"))

    def test_readers_never_see_half_an_index(self):
        context = multiprocessing.get_context("spawn")
        stop, out, reads = context.Event(), context.Queue(), [context.Value("i", 0) for _ in range(2)]
        self.db()
        readers = [context.Process(target=_reader, args=(self.k.shared, stop, count, out)) for count in reads]
        [r.start() for r in readers]
        for reader in readers:  # so that a failure below cannot leave them behind
            self.addCleanup(reader.join)
        self.addCleanup(stop.set)
        end, number = time.monotonic() + 90, 0
        while not all(count.value for count in reads) and time.monotonic() < end:
            time.sleep(0.02)
        started = [count.value for count in reads]
        # Rebuild until each reader has read ten times while it went on.
        while (number < 25 or any(count.value < before + 10 for count, before in zip(reads, started))) and time.monotonic() < end:
            number += 1
            self.k.write(self.k.shared, {"docs/n.md": page("doc:n", "round %d %s\n" % (number, "x" * number))})
            index.build(self.k.shared, self.k.config)[0].close()
        stop.set()
        wrong = [out.get(timeout=60) for _ in readers]
        [r.join() for r in readers]
        self.assertEqual([[], []], wrong)
        self.assertTrue(all(before and count.value >= before + 10 for count, before in zip(reads, started)), "too few reads to prove anything")

    def test_command_line(self):
        def kb(*arguments):
            done = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "kb.py"), "--repo", self.k.shared, *arguments], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            return done.returncode, done.stdout.decode(), done.stderr.decode()
        code, out, _ = kb("find", "refund", "--budget", "50")
        self.assertEqual(0, code)
        self.assertIn("docs/pay.md:", out)
        self.assertIn("| refund", out)
        self.assertIn("cut at the budget", kb("find", "refund", "--budget", "5")[1])
        self.assertIn("nothing found; --archive", kb("find", "zulu")[1])
        some = "No section has all of these words"
        self.assertTrue(kb("find", "refund", "zulu")[1].startswith(some), "zulu is in the archive only")
        self.assertNotIn(some, kb("find", "refund", "y.go")[1])
        self.assertNotIn(some, kb("find", "alpha", "zulu", "--archive")[1])
        self.assertEqual("docs/pay.md", json.loads(kb("find", "refund", "zulu", "--json")[1])[0]["path"])
        self.assertEqual("plan:q", json.loads(kb("graph", "plan:p", "--json")[1])["nodes"][0]["id"])
        self.assertEqual(1, kb("graph", "nosuch")[0])
        # Code goes on naming a file by the path it had before it came here.
        self.assertIn(" in docs/prd.md\n", kb("graph", "docs/old-name.md")[1])
        self.assertIn(" in archive/raw.md\n", kb("graph", "plans/raw.md")[1])
        self.assertTrue(kb("graph", "app:plans/run.log")[1].startswith("archive/run.log\n"))
        edges = os.path.join(self.k.base, "edges.jsonl")
        self.assertIn("built: 8 files", kb("build", "--edges", edges)[1])
        with open(edges, encoding="utf-8") as source:
            self.assertIn(["plan:q", "supersedes", "plan:p"], [json.loads(line) for line in source])
        git(self.k.shared, "status")


if __name__ == "__main__":
    unittest.main()

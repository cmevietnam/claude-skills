"""Each rule of kb check is broken once, alone, and must be named by its own word."""
import os
import unittest

from helpers import Knowledge, git, page

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256))
PHONE = "09" + "12345678"


class Rules(unittest.TestCase):
    def setUp(self):
        self.k = Knowledge({"docs/a.md": page("doc:a"), "features/f.md": page("feature:f"), "plans/p/plan.md": page("plan:p", features="[f]"),
                            "plans/p/part.md": page("plan-part:x", id="plan:p-part", status=None)})
        self.addCleanup(self.k.close)

    def rules(self, files, approve=(), remove=()):
        self.k.write(self.k.shared, files)
        if approve:
            self.k.approve(self.k.shared, approve)
        for path in remove:
            os.unlink(os.path.join(self.k.shared, path))
        git(self.k.shared, "add", "-A")
        return self.k.checked()

    def only(self, rule, words, files, **more):
        found = self.rules(files, **more)
        self.assertEqual([rule], sorted({r for r, _ in found}), found)
        self.assertIn(words, " | ".join(m for _, m in found))

    def test_a_clean_repository_passes(self):
        self.assertEqual([], self.k.checked())
        self.assertEqual([], self.k.checked(revision="HEAD"))

    def test_front_matter(self):
        cases = {
            "no front matter": "# x\n", "no title": page("doc:b", title=None), "no source": page("doc:b", source=None), "no status": page("doc:b", status=None),
            "unknown key": page("doc:b", owner="me"), "unknown status": page("doc:b", status="done"), "does not belong": page("doc:b", type="note"),
            "a date like": page("doc:b", updated="'21-12-2026'"), "is not like": page("doc:b", id="b"), "must be a list": page("doc:b", prs="566"),
            "never ends": "---\nid: doc:b\n", "given twice": page("doc:b").replace("title:", "id:"), "must be a text": page("doc:b", title="566"),
        }
        for words, content in cases.items():
            with self.subTest(words):
                self.only("front-matter", words, {"docs/b.md": content})

    def test_a_part_has_no_status_and_needs_its_plan(self):
        self.only("front-matter", "not its own", {"plans/p/part.md": page("plan-part:x", id="plan:p-part")})
        self.only("front-matter", "needs a plan", {"plans/p/part.md": page("plan-part:x", id="plan:p-part", status=None),
                                                    "plans/q/part.md": page("plan-part:y", id="plan:q-part", status=None)})

    def test_an_id_belongs_to_one_file(self):
        self.only("duplicate-id", "already belongs to docs/a.md", {"docs/b.md": page("doc:a")})

    def test_a_superseded_file_is_named_by_its_successor(self):
        old = {"plans/p/plan.md": page("plan:p", status="superseded", features="[f]")}
        self.only("superseded", "no file names it", old)
        self.assertEqual([], self.rules({"plans/new/plan.md": page("plan:new", supersedes="[plan:p]")}))

    def test_a_reference_names_something_that_exists(self):
        self.only("reference", "features names g", {"docs/b.md": page("doc:b", features="[g]")})
        self.only("reference", "supersedes names doc:zz", {"docs/b.md": page("doc:b", supersedes="[doc:zz]")})

    def test_private_values(self):
        for kind, value in {"email": "someone@" + "gmail.com", "phone": PHONE, "address": "8.8." + "4.4", "money": "1.250.000 " + "VNĐ"}.items():
            for folder in ("docs/b.md", "archive/r.md", "README.md"):
                with self.subTest(kind=kind, folder=folder):
                    body = "x\n%s\n" % value
                    self.only("private-value", "of kind %s" % kind, {folder: page("doc:b", body) if folder[0] == "d" else body})
                    self.assertNotIn(value, str(self.k.checked()), "the value itself must not be repeated")
                    self.rules({}, remove=[folder])

    def test_a_listed_value_passes_in_any_spelling_and_the_list_is_gated(self):
        body = page("doc:b", "%s and +84 %s\n" % (PHONE, " ".join(("912", "345", "678"))))
        values = {"meta/values.tsv": "kind\tvalue\twhy\nphone\t%s\tthe hotline\n" % PHONE}
        self.only("not-approved", "approved private values", {"docs/b.md": body, **values})
        self.assertEqual([], self.rules({}, approve=["meta/values.tsv"]))

    def test_values_that_are_nobody_s(self):
        self.assertEqual([], self.rules({"docs/b.md": page("doc:b", "a@example.com 10.0.0.1 127.0.0.1 192.0.2.7 172.18.0.2 1.2.3 v1.10.0 2026-12-21 12345\n")}))

    def test_a_mirror_is_not_searched_for_private_values(self):
        self.assertEqual([], self.rules({"mirror/app/docs/a.md": ".".join("8844") + "\n"}))

    def test_gated_content_needs_approval_of_exactly_that_content(self):
        for path, content in {"notes/n.md": page("note:n"), "business/b.md": page("business:b"), "docs/a.png": PNG, "mirror/app/x.png": PNG}.items():
            with self.subTest(path):
                self.only("not-approved", path, {path: content})
                self.assertEqual([], self.rules({}, approve=[path]))
        self.only("not-approved", "notes/n.md", {"notes/n.md": page("note:n", "changed\n")})
        self.only("not-approved", "restricted companion", {"notes/n.md": page("note:n"), "plans/p/plan.md": page("plan:p", restricted="figures")})

    def test_an_approval_does_not_follow_the_content_to_another_path(self):
        self.assertEqual([], self.rules({"notes/n.md": page("note:n")}, approve=["notes/n.md"]))
        self.rules({"notes/m.md": page("note:n")}, remove=["notes/n.md"])
        self.assertIn("not-approved", {r for r, _ in self.k.checked()})

    def test_only_regular_files(self):
        os.symlink("/etc/hosts", os.path.join(self.k.shared, "docs/link.md"))
        self.only("kind", "only regular files", {})

    def test_a_conflict_marker_is_not_saved(self):
        self.only("conflict", "conflict marker", {"docs/b.md": page("doc:b", "<" * 7 + " HEAD\na\n" + "=" * 7 + "\nb\n" + ">" * 7 + " x\n")})

    def test_a_broken_table_fails(self):
        self.only("table", "needs 4 filled columns", {"meta/approved.tsv": "sha256\tpath\tdate\tnote\nabc\tx\n"})
        self.only("table", "must start with", {"meta/approved.tsv": "abc\tx\t1\t2\n"})

    def test_the_index_is_read_not_the_working_tree(self):
        self.k.write(self.k.shared, {"docs/a.md": "# broken\n"})
        self.assertEqual([], self.k.checked())


if __name__ == "__main__":
    unittest.main()

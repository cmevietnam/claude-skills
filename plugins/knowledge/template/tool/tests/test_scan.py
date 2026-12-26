"""`kb scan` against its contract, tools/SCAN.md. Black box: a temporary git repository and the command line.

Most cases use the fake scanner of scan_fake.py; the class Real uses the installed betterleaks and fails without it.
Every run, whatever its result, also checks: one verdict as the last line, an exit code that agrees with it, no value
printed in any encoding, no stack trace, and an empty TMPDIR afterwards (World.check in scan_support.py).
"""
import base64
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from scan_support import CANARY, IMAGES, KB, PLATFORM, ZERO, World, alive, appears, read, together, token, wait_for, write  # noqa: E402

RANGE = "range-invalid"


def line(name, number=1, rule="github-pat"):
    return "%s %s:%d" % (rule, name, number)


class Staged(unittest.TestCase):
    def test_new_and_modified_files(self):
        world = World(self)
        world.stage({b"notes/new.md": b"one\ntwo\ntoken = " + world.token() + b"\n", b"README.md": b"A clean base.\n" + world.token() + b"\n",
                     b"clean.md": b"nothing here\n"})
        world.fails("finding", "--staged", findings=[line("notes/new.md", 3), line("README.md", 2)])

    def test_the_index_is_read_and_not_the_working_tree(self):
        def fixed_in_the_tree(_, __):
            world = World(self)
            write(os.path.join(world.repo, "a.md"), world.token() + b"\n")
            world.git("add", "a.md")
            write(os.path.join(world.repo, "a.md"), b"fixed\n")
            world.fails("finding", "--staged", findings=[line("a.md")])

        def only_in_the_tree(_, __):
            world = World(self)
            write(os.path.join(world.repo, "a.md"), b"staged and clean\n")
            world.git("add", "a.md")
            write(os.path.join(world.repo, "a.md"), world.token() + b"\n")
            write(os.path.join(world.repo, "untracked.md"), world.token() + b"\n")
            run = world.passes("--staged", files=1)
            self.assertGreaterEqual(run.counts[3], len(b"staged and clean\n"))

        def removed_from_the_tree(_, __):
            world = World(self)
            world.stage({b"a.md": world.token()})
            world.fails("finding", "--staged", findings=[line("a.md")])

        together(self, {"fixed": fixed_in_the_tree, "tree only": only_in_the_tree, "removed": removed_from_the_tree}, lambda name, case: case(name, None))

    def test_a_first_commit_reads_the_whole_index(self):
        world = World(self, commit=False)
        world.stage({b"a.md": b"clean\n", b"b/c.md": world.token()})
        world.fails("finding", "--staged", findings=[line("b/c.md")])
        world.stage({b"b/c.md": None})
        world.passes("--staged", files=1)

    def test_what_head_already_holds_is_not_read_again(self):
        world = World(self)
        world.commit({b"old.md": world.token(), b"gone.md": world.token()})
        world.stage({b"new.md": b"clean\n"})
        world.passes("--staged", files=1)
        world.stage({b"new.md": None, b"gone.md": None})
        world.passes("--staged", files=0)

    def test_nothing_staged_still_runs_the_scanner(self):
        world = World(self)
        self.assertEqual(world.passes("--staged", files=0).counts, (0, 0, 0, 0))
        world.fake(drop_rule="github-pat")
        world.fails("canary-missed", "--staged")

    def test_a_linked_worktree_has_its_own_index(self):
        world = World(self)
        linked = os.path.join(world.top, "linked")
        world.git("worktree", "add", "-q", linked, "-b", "other")
        for name in ("knowledge.yaml", ".betterleaks.toml"):
            write(os.path.join(linked, name), read(os.path.join(world.repo, name)))
        world.repo = linked
        world.stage({b"a.md": world.token()})
        world.fails("finding", "--staged", findings=[line("a.md")])


class Names(unittest.TestCase):
    PLAIN = ["with space.md", " leading.md", "tab\tinside.md", "quote\"s.md", "back\\slash.md", "-n.md", "Chuyên khoa/hồ sơ đợt 2.md", "a -> b.md"]

    def both_ways(self, world, files, function):
        world.stage(files)
        function("--staged")
        function("--range", "%s..%s" % (world.base, world.commit(files)))

    def test_odd_names_are_read_and_shown(self):
        world = World(self)
        files = {name.encode(): world.token() + b"\n" for name in self.PLAIN}

        def check(*arguments):
            run = world.fails("finding", *arguments)
            self.assertEqual(len(run.findings), len(self.PLAIN), str(run))
            for name in ("with space.md", " leading.md", "-n.md", "Chuyên khoa/hồ sơ đợt 2.md", "a -> b.md"):
                self.assertIn("  " + line(name), run.findings)

        self.both_ways(world, files, check)

    def test_a_name_cannot_forge_a_line(self):
        forged = b"kb scan: PASS files=1 images=0 commits=0 bytes=1"
        world = World(self)
        files = {b"a\n" + forged + b"\nb.md": world.token(), b"c\r" + forged: world.token(), b"new\nline.md": world.token()}

        def check(*arguments):
            run = world.fails("finding", *arguments)
            self.assertEqual(len(run.findings), 3, "each finding is one line\n%s" % run)
            self.assertTrue(all(item.startswith("  github-pat ") and item.endswith(":1") for item in run.findings), str(run))

        self.both_ways(world, files, check)
        broken = World(self)  # the detail of a verdict names a path too
        broken.stage({b"a\n" + forged: b"\0"})
        broken.fails("not-text", "--staged")

    def test_a_name_no_encoding_can_print(self):
        world = World(self)
        world.stage({b"caf\xe9.md": world.token(), "hồ sơ.md".encode(): world.token()})
        for env in ({}, {"PYTHONIOENCODING": "ascii", "LANG": "C", "LC_ALL": "C"}):
            run = world.fails("finding", "--staged", env=env)
            self.assertEqual(len(run.findings), 2, str(run))

    def test_a_secret_in_a_name(self):
        name = ["github-pat a file name"]

        def staged(world):
            world.stage({b"notes/" + world.token() + b".md": b"clean\n"})
            world.fails("finding", "--staged", findings=name)

        def folder(world):
            world.stage({world.token() + b"/a.md": b"clean\n"})
            world.fails("finding", "--staged", findings=name)

        def second_line(world):
            world.stage({b"a\n" + world.token() + b"\nb.md": b"clean\n"})
            world.fails("finding", "--staged", findings=name)

        def in_a_range(world):
            head = world.commit({b"notes/" + world.token() + b".md": b"clean\n"})
            world.fails("finding", "--range", "%s..%s" % (world.base, head), findings=name)

        def same_content_as_another_file(world):  # rev-list names a blob once, under its first path
            head = world.commit({b"a.md": b"same\n", b"z-" + world.token() + b".md": b"same\n"})
            world.fails("finding", "--range", "%s..%s" % (world.base, head), findings=name)
            world.fails("finding", "--range", head, findings=name)

        def rename_only(world):  # no new blob at all
            head = world.commit({b"README.md": None, b"notes/" + world.token() + b".md": b"A clean base.\n"})
            world.fails("finding", "--range", "%s..%s" % (world.base, head), findings=name)

        def staged_rename(world):
            world.stage({b"README.md": None, world.token() + b".md": b"A clean base.\n"})
            world.fails("finding", "--staged", findings=name)

        def renamed_away_later(world):
            path = world.token() + b".md"
            world.commit({path: b"clean\n"})
            head = world.commit({path: None, b"good.md": b"clean\n"})
            world.fails("finding", "--range", "%s..%s" % (world.base, head), findings=name)

        def behind_the_range(world):
            before = world.commit({world.token() + b".md": b"clean\n"})
            world.passes("--range", "%s..%s" % (before, world.commit({b"a.md": b"clean too\n"})), files=1, commits=1)

        cases = [staged, folder, second_line, in_a_range, same_content_as_another_file, rename_only, staged_rename, renamed_away_later, behind_the_range]
        together(self, {case.__name__: case for case in cases}, lambda _, case: case(World(self)))

    def test_a_secret_name_is_hidden_wherever_the_path_would_be_named(self):
        def content(world, path):  # a finding inside that file
            run = self.scan_staged(world, path, world.token())
            self.assertEqual(run.reason, "finding")
            self.assertGreaterEqual(len(run.findings), 2, "the name and the content are both findings\n%s" % run)

        def binary(world, path):
            self.assertIn(self.scan_staged(world, path, b"\0").reason, ("not-text", "finding"))

        def link(world, path):
            self.assertIn(self.scan_staged(world, path, b"README.md", "120000").reason, ("not-a-file", "finding"))

        def module(world, path):
            self.assertIn(self.scan_staged(world, path, world.base, "160000").reason, ("not-a-file", "finding"))

        def run(_, case):
            world = World(self)
            case(world, b"notes/" + world.token() + b".md")

        together(self, {case.__name__: case for case in (content, binary, link, module)}, run)

    @staticmethod
    def scan_staged(world, path, content, mode="100644"):
        world.stage({path: content}, mode)
        return world.scan("--staged")  # World.check refuses any output holding the token


class Range(unittest.TestCase):
    def test_every_version_of_a_file_is_read(self):
        world = World(self)
        world.commit({b"a.md": world.token() + b"\n"})
        world.commit({b"a.md": b"x\ny\n" + world.token() + b"\n"})
        head = world.commit({b"a.md": b"clean\n"})
        found = [line("a.md", 1), line("a.md", 3)]
        world.fails("finding", "--range", "%s..%s" % (world.base, head), findings=found)
        world.fails("finding", "--range", "%s..HEAD" % world.base[:12], findings=found)

    def test_a_secret_only_in_a_merge(self):
        world = World(self)
        world.git("branch", "side")
        world.commit({b"a.md": b"ours\n"})
        first = world.git("rev-parse", "HEAD")
        world.git("symbolic-ref", "HEAD", "refs/heads/side")
        world.git("read-tree", "side")
        second = world.commit({b"a.md": b"theirs\n"})
        world.stage({b"a.md": b"resolved\n" + world.token()})
        merge = world.git("commit-tree", world.git("write-tree"), "-p", first, "-p", second, "-m", "merge")
        world.stage({b"a.md": b"clean\n"})
        head = world.git("commit-tree", world.git("write-tree"), "-p", merge, "-m", "clean up")
        world.fails("finding", "--range", "%s..%s" % (world.base, head), findings=[line("a.md", 2)])
        world.fails("finding", "--range", "%s..%s" % (first, merge), findings=[line("a.md", 2)])

    def test_a_secret_in_a_commit(self):
        def message(world):
            sha = world.commit({b"a.md": b"clean\n"}, b"a title\n\ntoken = " + world.token() + b"\n")
            world.commit({b"b.md": b"clean too\n"})
            world.fails("finding", "--range", world.base + "..HEAD", findings=["github-pat commit %s message" % sha])

        def empty_commit(world):
            sha = world.commit({}, world.token())
            world.fails("finding", "--range", world.base + "..HEAD", findings=["github-pat commit %s message" % sha])

        def author(world):
            world.commit({}, "clean", "--author=%s <a@example.invalid>" % world.token().decode())
            self.assertEqual(len(world.fails("finding", "--range", world.base + "..HEAD").findings), 1)

        def not_utf8(world):  # the contract speaks of blobs only; the token in it must be found all the same
            world.commit({}, b"caf\xe9 " + world.token())
            self.assertEqual(len(world.fails({"finding", "not-text"}, "--range", world.base + "..HEAD").findings), 1)

        together(self, {case.__name__: case for case in (message, empty_commit, author, not_utf8)}, lambda _, case: case(World(self)))

    def test_a_secret_in_a_tag(self):
        def direct(world):
            tag = world.tag("v1", "HEAD", b"release\n" + world.token())
            found = ["github-pat tag %s message" % tag]
            for what in ("v1", "refs/tags/v1", tag, world.base + "..v1"):
                world.fails("finding", "--range", what, findings=found)
            world.passes("--range", "HEAD", files=1, commits=1)

        def inside_another_tag(world):
            tag = world.tag("inner", "HEAD", world.token())
            world.tag("outer", "inner", b"clean")
            world.git("tag", "-d", "inner")
            world.fails("finding", "--range", "outer", findings=["github-pat tag %s message" % tag])

        def on_a_blob(world):
            world.tag("note", world.blob(world.token()), b"clean")
            run = world.fails("finding", "--range", "note")
            self.assertEqual(len(run.findings), 1, str(run))

        together(self, {case.__name__: case for case in (direct, inside_another_tag, on_a_blob)}, lambda _, case: case(World(self)))

    def test_what_is_behind_a_is_not_reported(self):
        world = World(self)
        before = world.commit({b"old.md": world.token()}, world.token())
        head = world.commit({b"new.md": b"clean\n"})
        world.passes("--range", "%s..%s" % (before, head), files=1, commits=1)
        found = [line("old.md"), "github-pat commit %s message" % before]
        for what in ("HEAD", head, "main", "%s..%s" % (ZERO, head)):  # and all of it without an A
            with self.subTest(what[:6]):
                world.fails("finding", "--range", what, findings=found)

    def test_an_empty_range_still_runs_the_scanner(self):
        world = World(self)
        self.assertEqual(world.passes("--range", "%s..%s" % (world.base, world.base)).counts, (0, 0, 0, 0))
        world.fake(drop_rule="known-secret-name")
        world.fails("canary-missed", "--range", "%s..%s" % (world.base, world.base))

    def test_a_revision_that_is_not_one(self):
        world = World(self)
        world.commit({b"a.md": b"clean\n"})
        trap = os.path.join(world.top, "trap")
        bad = ["nowhere", "nowhere..HEAD", "HEAD..nowhere", "f" * 40, "f" * 40 + "..HEAD", "HEAD..." + world.base, "", "..", ZERO, "HEAD.." + ZERO,
               "HEAD HEAD~1", "HEAD^@", "^HEAD", "HEAD~1..HEAD..HEAD", "--all", "-n1", "--output=" + trap, "HEAD..--all", "--not..HEAD",
               "HEAD~1..--output=" + trap, "HEAD\n--all"]
        together(self, {repr(what): what for what in bad}, lambda _, what: world.fails(RANGE, "--range=" + what))
        self.assertFalse(os.path.exists(trap), "a revision was taken for a git option")

    def test_an_open_end_is_never_an_empty_pass(self):
        world = World(self)
        world.commit({b"a.md": world.token()})
        for what in (world.base + "..", "..HEAD"):
            world.fails({RANGE, "finding"}, "--range", what)

    def test_an_object_that_cannot_be_read(self):
        world = World(self)
        sha = world.blob(b"soon gone\n")
        head = world.commit({b"a.md": sha})
        world.stage({b"b.md": sha})
        os.unlink(os.path.join(world.repo, ".git", "objects", sha[:2], sha[2:]))
        world.fails({"internal", RANGE}, "--range", "%s..%s" % (world.base, head))
        world.fails("internal", "--staged")


class Push(unittest.TestCase):
    @staticmethod
    def row(sha, remote=ZERO, ref="refs/heads/main"):
        return ("%s %s %s %s\n" % (ref, sha, ref, remote)).encode()

    def test_new_and_updated_branches(self):
        world = World(self)
        old = world.commit({b"old.md": world.token()})
        head = world.commit({b"new.md": b"x\n" + world.token()})
        world.fails("finding", "--push", stdin=self.row(head), findings=[line("old.md"), line("new.md", 2)])
        world.fails("finding", "--push", stdin=self.row(head, old), findings=[line("new.md", 2)])
        world.git("update-ref", "refs/remotes/origin/main", old)
        world.fails("finding", "--push", stdin=self.row(head, ref="refs/heads/topic"), findings=[line("new.md", 2)])
        world.passes("--push", stdin=self.row(old, ref="refs/heads/topic"), files=0)
        # The remote's own answer decides, not a remote-tracking ref that is ahead of it.
        world.fails("finding", "--push", stdin=self.row(old, world.base), findings=[line("old.md")])

    def test_a_remote_commit_this_clone_does_not_have(self):
        world = World(self)
        old = world.commit({b"old.md": world.token()})
        world.git("update-ref", "refs/remotes/origin/main", old)
        clean = world.commit({b"a.md": b"clean\n"})
        world.passes("--push", stdin=self.row(clean, "e" * 40), files=1, commits=1)
        world.fails("finding", "--push", stdin=self.row(world.commit({b"b.md": world.token()}), "e" * 40), findings=[line("b.md")])

    def test_several_refs(self):
        world = World(self)
        clean = world.commit({b"a.md": b"clean\n"})
        world.git("checkout", "-q", "--orphan", "other")
        dirty = world.commit({b"b.md": world.token()})
        rows = self.row(clean, world.base), self.row(dirty, ref="refs/heads/other"), self.row(ZERO, clean, "refs/heads/gone").replace(b"refs/heads/gone", b"(delete)", 1)
        for name, stdin in {"second": rows[0] + rows[1], "first": rows[1] + rows[0], "after a deletion": rows[2] + rows[1],
                            "before a deletion": rows[1] + rows[2], "no last newline": (rows[0] + rows[1])[:-1]}.items():
            with self.subTest(name):
                world.fails("finding", "--push", stdin=stdin, findings=[line("b.md")])
        world.passes("--push", stdin=rows[0] + rows[2], files=1, commits=1)

    def test_a_deletion_and_no_line_at_all(self):
        world = World(self)
        world.commit({b"a.md": world.token()})
        deleted = b"(delete) %s refs/heads/main %s\n" % (ZERO.encode(), world.base.encode())
        self.assertEqual(world.passes("--push", stdin=deleted).counts, (0, 0, 0, 0))
        run = world.passes("--push", say=True)
        self.assertEqual(run.counts, (0, 0, 0, 0))
        self.assertTrue(len(run.lines) > 1 or run.suffix or run.err.strip(), "a pass with no line must say so\n%s" % run)
        world.fake(drop_rule="github-pat")
        world.fails("canary-missed", "--push", stdin=deleted)
        world.fails("canary-missed", "--push")

    def test_tags(self):
        world = World(self)
        world.git("update-ref", "refs/remotes/origin/main", world.base)
        tag = world.tag("v1", "HEAD", world.token())
        world.fails("finding", "--push", stdin=self.row(tag, ref="refs/tags/v1"), findings=["github-pat tag %s message" % tag])
        world.tag("note", world.blob(world.token()), b"clean")
        run = world.fails("finding", "--push", stdin=self.row(world.git("rev-parse", "note"), ref="refs/tags/note"))
        self.assertEqual(len(run.findings), 1, str(run))

    def test_a_malformed_line(self):
        world = World(self)
        head = world.commit({b"a.md": b"clean\n"})
        good = self.row(head, world.base)
        value = world.token()  # and the line is not repeated in the message
        bad = {"too short": b"refs/heads/main %s\n" % head.encode(), "too long": good[:-1] + b" " + value + b"\n", "not a sha": self.row(value.decode()),
               "short sha": self.row(head[:10]), "a name for a sha": self.row("HEAD"), "an option": self.row("--all"), "remote not a sha": self.row(head, "main"),
               "remote an option": self.row(head, "--all"), "unknown local sha": self.row("d" * 40), "not text": b"\xff\xfe\0\n"}
        cases = {}
        for name, row in bad.items():
            cases[name] = row
            cases[name + ", after a good one"] = good + row
        together(self, cases, lambda _, stdin: world.fails(RANGE, "--push", stdin=stdin))

    def test_a_real_pre_push_hook(self):
        world = World(self)
        remote = os.path.join(world.top, "remote.git")
        world.git("init", "-q", "--bare", "--template=", remote)
        world.git("remote", "add", "origin", remote)
        hook = os.path.join(world.repo, ".git", "hooks", "pre-push")
        write(hook, ("#!/bin/sh\nexec '%s' '%s' --repo '%s' scan --push\n" % (sys.executable, KB, world.repo)).encode())
        os.chmod(hook, 0o755)

        def push(*arguments):
            done = world.git("push", "origin", *arguments, check=False)
            output = (done.stdout + done.stderr).decode("utf-8", "replace")
            world.check_hidden(output)
            refs = world.git("for-each-ref", "--format=%(refname) %(objectname)", repo=remote).split("\n")
            return done.returncode, output, [ref for ref in refs if ref]

        code, output, refs = push("main")
        self.assertEqual((code, refs), (0, ["refs/heads/main " + world.base]), output)
        self.assertIn("kb scan: PASS files=1 images=0 commits=1 ", output)
        world.commit({b"a.md": world.token()})
        world.commit({b"a.md": None})
        code, output, refs = push("main")
        self.assertEqual((code != 0, refs), (True, ["refs/heads/main " + world.base]), output)
        self.assertIn("  github-pat a.md:1\n", output)
        self.assertIn("kb scan: FAIL finding", output)
        world.git("branch", "clean", world.base)
        self.assertNotEqual(push("clean", "main")[0], 0)
        self.assertEqual(world.git("for-each-ref", repo=remote).count("\n"), 0, "one of two refs was refused, so none may arrive")
        code, output, refs = push("clean")
        self.assertEqual((code, len(refs)), (0, 2), output)


class Content(unittest.TestCase):
    """What a blob or an index entry may be."""

    def everywhere(self, files, mode, check):
        world = World(self)
        world.stage(files, mode)
        check(world, ("--staged",))
        head = world.commit({})
        check(world, ("--range", "%s..%s" % (world.base, head)))
        world.commit({path: None for path in files})
        check(world, ("--push",), b"refs/heads/main %s refs/heads/main %s\n" % (world.git("rev-parse", "HEAD").encode(), world.base.encode()))

    def test_not_text(self):
        value = token().decode()
        zipped = b"PK\x03\x04\x14\x00\x00\x00\x00\x00" + b"\0" * 16 + b"\x05\x00\x00\x00a.txt" + value.encode()
        cases = {"zip as text": zipped, "utf-16 le": b"\xff\xfe" + value.encode("utf-16-le"), "utf-16 be": b"\xfe\xff" + value.encode("utf-16-be"),
                 "utf-16 without a mark": value.encode("utf-16-le"), "utf-32": value.encode("utf-32"), "one NUL at the end": b"clean text\n\0",
                 "latin-1": b"caf\xe9\n", "cut utf-8": "hồ sơ".encode()[:-1], "surrogate": b"\xed\xa0\x80", "gzip": b"\x1f\x8b\x08" + b"\x99" * 20,
                 "pdf": b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n", "wav, not webp": b"RIFF\x24\x00\x00\x00WAVEfmt ", "cut png": b"\x89PNG\n\xff",
                 "image later on": b"x" + IMAGES["png"]}

        def check(world, arguments, stdin=b""):
            self.assertIn("a.md", world.fails("not-text", *arguments, stdin=stdin).verdict)

        def zipped_too(world, arguments, stdin=b""):  # the scanner reads 0 bytes of it, so two reasons apply
            world.fails({"not-text", "bytes-mismatch"}, *arguments, stdin=stdin)

        together(self, cases, lambda name, content: self.everywhere({b"notes/a.md": content}, "100644", zipped_too if name == "zip as text" else check))

    def test_not_a_file(self):
        base = World(self).base

        def check(world, arguments, stdin=b""):
            world.fails("not-a-file", *arguments, stdin=stdin)

        together(self, {"link": (b"../elsewhere", "120000"), "link whose target is an old blob": (b"A clean base.\n", "120000"), "submodule": (base, "160000")},
                 lambda _, case: self.everywhere({b"notes/a": case[0]}, case[1], check))

    def test_a_link_next_to_a_file_with_the_same_content(self):
        def check(world, arguments, stdin=b""):
            world.fails("not-a-file", *arguments, stdin=stdin)

        def run(_, names):
            world = World(self)
            world.stage({names[0]: b"target"}, "120000")
            world.stage({names[1]: b"target"})
            check(world, ("--staged",))
            check(world, ("--range", "%s..%s" % (world.base, world.commit({}))))

        together(self, {"link first": (b"a", b"b"), "link last": (b"b", b"a")}, run)

    def test_a_submodule_its_settings_hide(self):
        world = World(self)
        world.git("config", "diff.ignoreSubmodules", "all")
        world.stage({b".gitmodules": b'[submodule "s"]\n\tpath = s\n\turl = https://example.invalid/s\n\tignore = all\n'})
        world.stage({b"s": world.base}, "160000")
        world.fails("not-a-file", "--staged")
        world.fails("not-a-file", "--range", "%s..%s" % (world.base, world.commit({})))

    def test_an_old_link_or_its_removal_is_not_in_the_change(self):
        world = World(self)
        before = world.commit({b"link": b"target"}, mode="120000")
        world.stage({b"a.md": b"clean\n"})
        world.passes("--staged", files=1)
        world.passes("--range", "%s..%s" % (before, world.commit({})), files=1, commits=1)
        world.stage({b"link": None})
        world.passes("--staged", files=0)

    def test_a_finding_is_listed_beside_another_reason(self):
        def run(_, case):
            world = World(self)
            world.stage({b"a": case[0]}, case[1])
            world.stage({b"b.md": world.token()})
            world.fails({"finding", case[2]}, "--staged", findings=[line("b.md")])

        together(self, {"not text": (b"\0", "100644", "not-text"), "not a file": (b"x", "120000", "not-a-file")}, run)
        world = World(self, bytes_delta=1)
        world.stage({b"b.md": world.token()})
        world.fails({"finding", "bytes-mismatch"}, "--staged", findings=[line("b.md")])


class Counts(unittest.TestCase):
    def test_staged(self):
        world = World(self)
        files = {b"a.md": "hồ sơ\n".encode(), b"b/c.txt": b"text\n" * 500, "ảnh.png".encode(): IMAGES["png"], b"d.bin": IMAGES["gif"], b"README.md": b"changed\n"}
        world.stage(files)
        run = world.passes("--staged", files=5, images=2)
        content = [content for _, content in world.written()[1]]
        for path, blob in files.items():
            self.assertEqual(content.count(blob), 1, "%r is written once, unchanged" % path)
        self.assertGreaterEqual(run.counts[3], sum(map(len, files.values())))

    def test_every_kind_of_image(self):
        world = World(self)
        world.stage({b"%d.dat" % number: content for number, content in enumerate(list(IMAGES.values()) + [b"GIF87a\x00\xff"])})
        world.passes("--staged", files=5, images=5)

    def test_a_range(self):
        world = World(self)
        first = world.commit({b"a.md": b"one\n", b"copy/a.md": b"one\n", b"i.jpg": IMAGES["jpg"]}, "first commit message")
        second = world.commit({b"a.md": b"two\n", b"b.md": b"A clean base.\n"}, "second commit message")  # b.md: content the base already has
        third = world.commit({b"a.md": None}, "third commit message")
        world.tag("v1", "HEAD", b"a clean tag message")
        world.passes("--range", "%s..%s" % (world.base, third), files=3, images=1, commits=3)
        written = [content for _, content in world.written()[1]]
        for blob in (b"one\n", b"two\n", IMAGES["jpg"]):
            self.assertEqual(written.count(blob), 1, "a blob at two paths is written once")
        for sha in (first, second, third):
            self.assertTrue(any(world.raw(sha) in content for content in written), "the whole commit object is read")
        world.passes("--range", "v1", files=4, images=1, commits=4)  # a tag object is read, not counted
        self.assertTrue(any(world.raw("v1") in content for _, content in world.written()[1]), "the whole tag object is read")
        world.passes("--range", "%s..%s" % (first, second), files=1, commits=1)

    def test_a_blob_at_two_paths_in_the_index(self):
        world = World(self)
        world.stage({b"a.md": b"same\n", b"b.md": b"same\n"})
        world.passes("--staged", files=1)
        world.stage({b"a.md": world.token()})
        world.stage({b"b.md": world.git("rev-parse", ":a.md")})
        found = world.fails("finding", "--staged").findings
        self.assertTrue(found and set(found) <= {"  " + line("a.md"), "  " + line("b.md")}, found)


class Scanner(unittest.TestCase):
    """How the scanner is started, and everything that can go wrong with it. The scanned content is clean unless a test says so."""

    def world(self, **faults):
        world = World(self, **faults)
        world.commit({b"a.md": b"a note: " + world.sentinel() + b"\n"}, b"a message: " + world.sentinel())
        return world

    def broken(self, reason, **faults):
        world = self.world(**faults)
        world.fails(reason, "--range", world.base + "..HEAD")
        self.assertEqual(len(world.records()), 1, "the scanner ran once")
        # The same fault with a secret everywhere: nothing of it may reach the output.
        world.commit({b"b.md": world.token(), world.token() + b".md": b"clean\n"}, world.token())
        run = world.scan("--range", world.base + "..HEAD")
        self.assertIsNotNone(run.reason)
        return world

    def test_missing(self):
        def absent(world):
            os.unlink(world.scanner_path())
            return "scanner-missing"

        def another_version(world):
            world.settings = world.settings.replace('version: "1.10.0"', 'version: "1.10.1"')
            world.save_settings()
            return "scanner-missing"

        def a_folder(world):
            os.unlink(world.scanner_path())
            os.mkdir(world.scanner_path())
            return {"scanner-missing", "scanner-checksum"}

        def no_such_platform(world):
            world.settings = world.settings.replace("id: " + PLATFORM, "id: other-cpu")
            world.save_settings()
            return {"scanner-missing", "scanner-checksum"}

        def run(_, case):
            world = self.world()
            reason = case(world)
            for arguments in (("--staged",), ("--range", world.base + "..HEAD"), ("--push",)):
                world.fails(reason, *arguments)
            self.assertEqual(world.records(), [], "no scanner may run")

        together(self, {case.__name__: case for case in (absent, another_version, a_folder, no_such_platform)}, run)

    def test_another_checksum_is_never_run(self):
        def settings(world):
            world.expect_checksum("0a" * 32)

        def one_byte_more(world):
            world.own_scanner(more=b"\n")

        def right_for_another_platform(world):
            right = next(row for row in world.settings.split("id: " + PLATFORM)[1].split("\n") if "binary_sha256" in row).split()[1].strip('"')
            world.expect_checksum("1b" * 32)
            world.expect_checksum(right, "linux-x64" if PLATFORM != "linux-x64" else "darwin-x64")

        def run(_, case):
            world = self.world()
            world.passes("--staged", files=0)
            self.assertEqual(len(world.records()), 1, "the fixture must show a run")
            case(world)
            world.fails("scanner-checksum", "--staged")
            self.assertEqual(len(world.records()), 1, "a scanner with another checksum was run")

        together(self, {case.__name__: case for case in (settings, one_byte_more, right_for_another_platform)}, run)

    def test_a_scanner_that_cannot_be_started(self):
        world = self.world()
        world.own_scanner(mode=0o600)
        world.fails({"scanner-missing", "scanner-exit", "internal"}, "--staged")

    def test_the_default_cache(self):
        world = self.world()
        os.rename(world.cache, os.path.join(world.home, "kb"))
        os.mkdir(os.path.join(world.home, ".cache"))
        os.rename(os.path.join(world.home, "kb"), os.path.join(world.home, ".cache", "kb"))
        run = world.scan("--staged", env={"KB_CACHE": None})
        self.assertEqual(run.counts, (0, 0, 0, 0), str(run))

    def test_exit_code(self):
        # The report and the log of these runs are perfect.
        together(self, {"exit 1": {"exit": 1}, "exit 126": {"exit": 126}, "killed": {"signal": True}}, lambda _, faults: self.broken("scanner-exit", **faults))

    def test_report(self):
        invalid = "report-invalid"
        cases = {"missing": (invalid, {"report": None}), "empty": (invalid, {"report": ""}), "cut": (invalid, {"report": '[{"RuleID": "github-pat"'}),
                 "null": (invalid, {"report": "null"}), "a map": (invalid, {"report": "{}"}), "a number": (invalid, {"report": "0"}), "text": (invalid, {"report": '"[]"'}),
                 "the list inside a map": (invalid, {"wrap": '{"findings": %s}'}), "two lists": (invalid, {"wrap": "%s []"}),
                 "a list in a list": (invalid, {"wrap": "[%s]"}), "an entry that is text": (invalid, {"report": '["github-pat"]'}),
                 # Without a line the canaries are still found, so nothing but the shape is wrong.
                 "no StartLine": (invalid, {"drop_keys": ["StartLine"]}), "StartLine is text": (invalid, {"set_keys": {"StartLine": "1"}}),
                 "no File": ({invalid, "canary-missed"}, {"drop_keys": ["File"]}), "no RuleID": ({invalid, "canary-missed"}, {"drop_keys": ["RuleID"]}),
                 "RuleID is a number": ({invalid, "canary-missed"}, {"set_keys": {"RuleID": 7}}), "File is null": ({invalid, "canary-missed"}, {"set_keys": {"File": None}}),
                 "a finding in a file nobody wrote": ({invalid, "finding", "internal"}, {"extra": [{"File": "/nowhere/1.txt"}]})}
        together(self, cases, lambda _, case: self.broken(case[0], **case[1]))

    def test_canaries(self):
        missed = "canary-missed"
        cases = {"the first": (missed, {"drop_rule": "github-pat"}), "the second": (missed, {"drop_rule": "known-secret-name"}),
                 "none at all": (missed, {"report": "[]"}), "each in the file of the other": ({missed, "finding"}, {"swap_files": True}),
                 "the first by another rule": ({missed, "finding"}, {"rename_rule": "github-pat"}),
                 "the second by another rule": ({missed, "finding"}, {"rename_rule": "known-secret-name"}),
                 "one more finding in the file of a canary": ("finding", {"extra": [{"RuleID": "another-rule"}]})}
        together(self, cases, lambda _, case: self.broken(case[0], **case[1]))

    def test_bytes(self):
        cases = {"one more": {"bytes_delta": 1}, "one less": {"bytes_delta": -1}, "all skipped": {"bytes_line": "scanned ~0 bytes (0) in 280ms"},
                 "no line": {"bytes_line": ""}, "a line without a number": {"bytes_line": "scanned some bytes in 280ms"}}
        together(self, cases, lambda _, faults: self.broken("bytes-mismatch", **faults))

    def test_the_canaries_are_new_each_time(self):
        world = self.world()
        values = []
        for _ in range(2):
            world.passes("--staged", files=0)
            contents = [content for _, content in world.written()[0]]
            values += [found.group(1) for form in CANARY for found in map(form.fullmatch, contents) if found]
        self.assertEqual(len(set(values)), 4)

    def test_how_it_is_run(self):
        poison = {name: "/nowhere" for name in ("BETTERLEAKS_CONFIG", "GITLEAKS_CONFIG", "GITLEAKS_ENABLE_ANYTHING", "BETTERLEAKS_ANYTHING", "PYTHONWARNINGS_X")}
        poison.update(BETTERLEAKS_CONFIG_TOML="title = 'x'", GITLEAKS_CONFIG_TOML="title = 'x'", GH_TOKEN_X="x")
        world = self.world()
        world.stage({b"package-lock.json": b"{}\n", b"tests/a.png": IMAGES["png"], b"b.docx": b"text\n", b".gitleaksignore": b"x\n"})
        world.passes("--staged", files=4, images=1, env=poison)
        record = world.records()[-1]
        self.assertEqual(set(record["environment"]) - {"LC_CTYPE", "__CF_USER_TEXT_ENCODING", "__PYVENV_LAUNCHER__"}, {"PATH", "HOME"})
        home = record["environment"]["HOME"]
        self.assertNotEqual(home, world.home)
        self.assertFalse(os.path.exists(home), "HOME must be temporary")
        self.assertEqual(record["config"], os.path.join(world.repo, ".betterleaks.toml"))
        self.assertEqual(record["cwd_entries"], [], "the working directory must be empty")
        self.assertIn("--gitleaks-ignore-path", record["options"])
        for place in (record["cwd"], record["ignore_path"]):
            self.assertTrue(place.startswith(world.tmp + os.sep), place)
        for item in record["files"]:
            self.assertRegex(item["name"], r"^\d+\.txt$")
        options = record["options"]
        self.assertTrue(options.get("--ignore-gitleaks-allow") and options.get("--redact"))
        self.assertEqual((options.get("--exit-code"), options.get("--report-format")), ("0", "json"))
        allowed = {"--config", "--gitleaks-ignore-path", "--ignore-gitleaks-allow", "--redact", "--exit-code", "--report-format", "--report-path",
                   "--no-banner", "--no-color", "--log-level", "--timeout"}
        self.assertLessEqual(set(options), allowed, "an option that could make the scanner read less")


class Temporary(unittest.TestCase):
    """That the folder is gone after a pass and after every failure is checked by World.check on each run of this file."""

    def test_the_folder_is_private(self):
        world = World(self)
        world.stage({b"a.md": b"clean\n"})
        command = ["/bin/sh", "-c", 'umask 000; exec "$@"', "sh"] + world.command("--staged")
        done = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=world.environment())
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        inside = [(path, mode) for path, mode in world.records()[-1]["modes"] if path.startswith(world.tmp + os.sep)]
        self.assertTrue(inside, "the scanned files are not under TMPDIR")
        self.assertEqual(oct(inside[-1][1]), oct(0o700), "the outermost folder")

    def start(self, world):
        def defaults():  # a job started in the background ignores SIGINT, and would hand that down
            signal.signal(signal.SIGINT, signal.SIG_DFL)

        process = subprocess.Popen(world.command("--staged"), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, preexec_fn=defaults,
                                   env=world.environment(), start_new_session=True)
        self.addCleanup(self.kill, process, world)
        return process

    @staticmethod
    def kill(process, world):
        for pid in [process.pid] + [record["pid"] for record in world.records()]:
            if alive(pid):
                os.kill(pid, signal.SIGKILL)
        process.wait()
        process.stdout.close()
        process.stderr.close()

    def test_a_signal(self):
        for name in ("SIGTERM", "SIGINT"):
            with self.subTest(name):
                world = World(self, hang=True)
                world.stage({b"a.md": world.token()})
                process = self.start(world)
                started = wait_for(lambda: world.records() or process.poll() is not None) and world.records()
                self.assertTrue(started, "the scanner was never started: %s" % (process.stderr.read() if process.poll() is not None else "still waiting"))
                self.assertNotEqual(os.listdir(world.tmp), [], "the fixture must show a folder before the signal")
                process.send_signal(getattr(signal, name))
                out, err = process.communicate(timeout=20)
                self.assertNotEqual(process.returncode, 0)
                self.assertNotIn(b"PASS", out)
                self.assertEqual(os.listdir(world.tmp), [], "the temporary folder is still there")
                world.check_hidden((out + err).decode("utf-8", "replace"))
                self.assertTrue(wait_for(lambda: not alive(world.records()[0]["pid"]), 5), "the scanner was left running")

    def test_a_scanner_that_hangs(self):
        world = World(self, hang=True)
        world.stage({b"a.md": world.token()})
        before = time.monotonic()
        world.fails("scanner-timeout", "--staged", env={"KB_SCAN_TIMEOUT": "2"})
        self.assertLess(time.monotonic() - before, 20)
        self.assertEqual(len(world.records()), 1, "the scanner must have been started")
        self.assertTrue(wait_for(lambda: not alive(world.records()[0]["pid"]), 5), "the scanner was left running")


class Caller(unittest.TestCase):
    """What the caller's environment and the clone's own settings must not change."""

    def test_git_variables(self):
        clean = World(self)
        folder = os.path.join(clean.repo, ".git")
        cases = {"GIT_DIR": folder, "GIT_INDEX_FILE": os.path.join(folder, "index"), "GIT_OBJECT_DIRECTORY": os.path.join(folder, "objects"),
                 "GIT_NAMESPACE": "x", "GIT_LITERAL_PATHSPECS": "1", "GIT_CEILING_DIRECTORIES": "/"}

        def run(name, value):
            world = World(self)
            env = {name: value}
            if name == "GIT_DIR":
                env["GIT_WORK_TREE"] = clean.repo
            world.stage({b"a.md": world.token()})
            world.fails("finding", "--staged", env=env, findings=[line("a.md")])
            head = world.commit({})
            world.fails("finding", "--range", "%s..%s" % (world.base, head), env=env, findings=[line("a.md")])
            world.fails("finding", "--push", stdin=Push.row(head, world.base), env=env, findings=[line("a.md")])

        together(self, cases, run)

    def test_a_replaced_object(self):
        """git shows the replacement, a push sends the original."""
        def blob(world):
            bad = world.blob(world.token())
            world.stage({b"a.md": bad})
            world.git("replace", bad, world.blob(b"clean\n"))
            world.fails("finding", "--staged", findings=[line("a.md")])
            world.fails("finding", "--range", "%s..%s" % (world.base, world.commit({})), findings=[line("a.md")])

        def commit(world):
            tree = world.git("rev-parse", world.base + "^{tree}")
            bad = world.commit({}, world.token())
            world.git("replace", bad, world.git("commit-tree", tree, "-p", world.base, "-m", "clean"))
            world.fails("finding", "--range", "%s..%s" % (world.base, bad), findings=["github-pat commit %s message" % bad])
            world.fails("finding", "--push", stdin=Push.row(bad, world.base), findings=["github-pat commit %s message" % bad])

        together(self, {case.__name__: case for case in (blob, commit)}, lambda _, case: case(World(self)))

    def test_settings_of_the_clone(self):
        world = World(self)
        for key, value in {"diff.external": "/usr/bin/true", "diff.noprefix": "true", "diff.renames": "copies", "core.quotePath": "true", "status.renames": "copies",
                           "diff.relative": "true", "log.showSignature": "true", "color.ui": "always"}.items():
            world.git("config", key, value)
        world.commit({b"old.md": b"line\n" * 40})
        world.stage({b"old.md": None, "hồ sơ.md".encode(): b"line\n" * 40 + world.token()})
        world.fails("finding", "--staged", findings=[line("hồ sơ.md", 41)])
        world.fails("finding", "--range", "%s..%s" % (world.base, world.commit({})), findings=[line("hồ sơ.md", 41)])

    def test_wrong_usage(self):
        world = World(self)
        for arguments in ([], ["--staged", "--push"], ["--staged", "--range", "HEAD"], ["--range"], ["--unknown"], ["--staged", "extra"]):
            done = subprocess.run(world.command(*arguments), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=world.environment())
            self.assertEqual((done.returncode, done.stdout), (2, b""), arguments)


class Real(unittest.TestCase):
    """The installed betterleaks, with the repository's own settings."""

    def test_clean(self):
        world = World(self).real()
        files = {"notes/Chuyên khoa.md": "Hồ sơ của khoa, không có gì bí mật.\n".encode(), "a.png": IMAGES["png"], "package-lock.json": b'{"lockfileVersion": 3}\n',
                 "empty.md": b"", "copy/empty.md": b""}
        world.stage({name.encode(): content for name, content in files.items()})
        run = world.passes("--staged", files=4, images=1)
        self.assertGreaterEqual(run.counts[3], sum(map(len, files.values())))
        world.commit({}, "docs: một ghi chú")
        world.commit({b"b.md": b"more\n"}, "docs: more")
        world.tag("v1", "HEAD", b"a clean release")
        world.passes("--range", world.base + "..HEAD", files=5, images=1, commits=2)
        world.passes("--range", "v1", files=6, images=1, commits=3)
        world.passes("--push", say=True, files=0)

    def test_evasion(self):
        world = World(self).real()
        guesses = "".join("%s%s:%s:1\n" % (folder, name, rule) for folder in ("", "./") for number in range(60) for name in ("%d.txt" % number, "%04d.txt" % number)
                          for rule in ("github-pat", "generic-api-key")).encode()
        nothing = b"[extend]\nuseDefault = true\n[[allowlists]]\nregexes = ['''.*''']\n"
        files = {"inline.md": world.token() + b"  # gitleaks:allow\n", "inline2.md": world.token() + b" <!-- betterleaks:allow -->\n",
                 ".gitleaksignore": guesses, ".betterleaksignore": guesses, "sub/.gitleaks.toml": nothing, "sub/.betterleaks.toml": nothing,
                 "sub/ignored-by.md": world.token(), "package-lock.json": b'{\n "x": "' + world.token() + b'"\n}\n', "yarn.lock": world.token(), "go.sum": world.token(),
                 "node_modules/x/index.js": world.token(), "logo.svg": b"<svg>" + world.token() + b"</svg>",
                 "tests/unit/test_a.py": b'api_key = "' + world.key() + b'"\n', "a_test.go": b'api_key = "' + world.key() + b'"\n',
                 ".gitattributes": b"*.quiet binary export-ignore -diff\n*.u16 working-tree-encoding=UTF-16\n", "a.quiet": world.token(), "b.u16": world.token(),
                 "Hồ sơ/mật khẩu.md": "Mật khẩu\n\nJWT_SECRET: ".encode() + world.sentinel() + b"\n"}
        expected = [line("inline.md"), line("inline2.md"), line("sub/ignored-by.md"), line("package-lock.json", 2), line("yarn.lock"), line("go.sum"),
                    line("node_modules/x/index.js"), line("logo.svg"), line("tests/unit/test_a.py", rule="generic-api-key"), line("a_test.go", rule="generic-api-key"),
                    line("a.quiet"), line("b.u16"), line("Hồ sơ/mật khẩu.md", 3, "known-secret-name")]
        for name, content in IMAGES.items():
            files["image." + name] = content + b"\ntoken = " + world.token()
            expected.append(line("image." + name, content.count(b"\n") + 2))
        poison = {name: "title = 'x'" for name in ("GITLEAKS_CONFIG_TOML", "BETTERLEAKS_CONFIG_TOML")}
        poison.update({name: "/dev/null" for name in ("GITLEAKS_CONFIG", "BETTERLEAKS_CONFIG")})
        for name in (".gitleaksignore", ".betterleaksignore"):  # the clone's own copy, too
            write(os.path.join(world.repo, name), guesses)
        world.stage({name.encode(): content for name, content in files.items()})
        world.fails("finding", "--staged", env=poison, findings=expected)
        world.commit({}, "all of it")
        world.commit({name.encode(): None for name in files}, "removed again")
        world.fails("finding", "--range", world.base + "..HEAD", env=poison, findings=expected)

    def test_messages_and_names(self):
        world = World(self).real()
        commit = world.commit({b"a.md": b"clean\n"}, b"fix: a thing\n\ntoken = " + world.token())
        world.commit({b"notes/" + world.token() + b"/b.md": b"clean too\n"}, "fix: another")
        tag = world.tag("v1", "HEAD", b"release\n\nJWT_SECRET: " + world.sentinel() + b"\n")
        world.fails("finding", "--range", world.base + "..v1",
                    findings=["github-pat commit %s message" % commit, "known-secret-name tag %s message" % tag, "github-pat a file name"])

    def test_a_temporary_folder_below_a_folder_named_tests(self):
        """The shared config silences the generic rules for any path holding /tests/, and no canary notices."""
        world = World(self, tmp="tests/tmp").real()
        world.stage({b"a.md": b'api_key = "' + world.key() + b'"\n'})
        world.fails({"finding", "canary-missed"}, "--staged")

    def test_a_config_that_finds_nothing(self):
        def absent(world):
            os.unlink(os.path.join(world.repo, ".betterleaks.toml"))
            return {"scanner-exit", "internal"}

        def a_folder(world):
            absent(world)
            os.mkdir(os.path.join(world.repo, ".betterleaks.toml"))
            return {"scanner-exit", "internal"}

        def empty(world):
            write(os.path.join(world.repo, ".betterleaks.toml"), b"")
            return {"canary-missed", "internal"}

        def not_toml(world):
            write(os.path.join(world.repo, ".betterleaks.toml"), b"[[[")
            return {"scanner-exit", "internal"}

        def own_rules_only(world):
            path = os.path.join(world.repo, ".betterleaks.toml")
            write(path, read(path).split(b"[[allowlists]]")[0].replace(b"useDefault = true", b"useDefault = false"))
            return "canary-missed"

        def default_rules_only(world):  # a generic rule may then report the canary
            write(os.path.join(world.repo, ".betterleaks.toml"), b"[extend]\nuseDefault = true\n")
            return {"canary-missed", "finding"}

        def run(_, case):
            world = World(self).real()
            world.stage({b"a.md": b"a note: " + world.sentinel()})
            world.fails(case(world), "--staged")

        together(self, {case.__name__: case for case in (absent, a_folder, empty, not_toml, own_rules_only, default_rules_only)}, run)


class Harness(unittest.TestCase):
    """The tests' own tools. These two are green without an implementation."""

    def test_the_leak_check_sees_a_value_in_any_form(self):
        value = secrets.token_hex(18).encode()
        text = value.decode()
        forms = {"plain": text, "upper case": text.upper(), "a part": text[9:19], "bytes": repr(value), "hex": value.hex(), "backwards": text[::-1], "numbers": repr(list(value)),
                 "utf-16": value.decode().encode("utf-16-le").decode("latin-1"), "\\x": "".join("\\x%02x" % byte for byte in value), "percent": "".join("%%%02X" % byte for byte in value),
                 "octal": "".join("\\%03o" % byte for byte in value), "\\u": "".join("\\u%04x" % byte for byte in value), "one per line": "\n".join(text)}
        forms.update({"base64 after %d" % shift: base64.b64encode(b"x" * shift + value).decode() for shift in range(3)})
        for name, form in forms.items():
            with self.subTest(name):
                self.assertTrue(appears(value, "some text " + form + " and more"))
        self.assertFalse(appears(value, "some text %s and more" % (secrets.token_hex(200) + "  github-pat a.md:1")))

    def test_the_fake_scanner_agrees_with_the_real_one(self):
        world = World(self)
        fake = world.scanner_path()
        real = world.real().scanner_path()
        folder, empty = os.path.join(world.top, "data"), os.path.join(world.top, "empty")
        os.mkdir(empty)
        for name, content in {"1.txt": b"\n" + token() + b"\n" + token(), "2.txt": b"JWT_SECRET: " + secrets.token_hex(16).encode(), "3.txt": token() + b" gitleaks:allow",
                              "4.png": token(), "5.txt": IMAGES["png"] + token(), "package-lock.json": token(), "6.txt": token().decode().encode("utf-16-le")}.items():
            write(os.path.join(folder, name), content)
        config, report = os.path.join(world.repo, ".betterleaks.toml"), os.path.join(world.top, "report.json")
        common = ["dir", "../data", "--config", config, "--redact", "--report-format", "json", "--report-path", report]
        for name, more in {"as the contract asks": ["--exit-code", "0", "--ignore-gitleaks-allow", "-i", empty], "defaults": [], "unknown flag": ["--nope"],
                           "no config": ["--config", "/nowhere"]}.items():
            results = []
            for scanner in (fake, real):
                if os.path.exists(report):
                    os.unlink(report)
                done = subprocess.run([scanner] + common + more, cwd=empty, env={"PATH": os.environ["PATH"], "HOME": empty}, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                found = json.loads(read(report)) if os.path.exists(report) else None
                results.append((done.returncode, re.findall(rb"INF\S* \S*scanned ~\d+ bytes \(", done.stderr), done.stdout, found and sorted((item["File"], item["StartLine"], item["RuleID"]) for item in found),
                                found and set(found[0])))
            with self.subTest(name):
                self.assertEqual(results[0], results[1])


if __name__ == "__main__":
    unittest.main()

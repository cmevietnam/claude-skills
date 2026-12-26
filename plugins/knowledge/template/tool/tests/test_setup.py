import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import unittest
from unittest import mock

from helpers import OWN, ROOT, Knowledge, git

from kblib import config, setup
from kblib.common import Problem


class Setup(unittest.TestCase):
    def setUp(self):
        self.k = Knowledge()
        self.addCleanup(self.k.close)
        self.settings = os.path.join(self.k.base, "settings.json")

    def write(self, value):
        with open(self.settings, "w", encoding="utf-8") as out:
            out.write(value if isinstance(value, str) else json.dumps(value))

    def read(self):
        with open(self.settings, encoding="utf-8") as source:
            return json.load(source)

    def hooks(self, yes):
        out = io.StringIO()
        setup.session_hooks(ROOT, out, yes, self.settings)
        return out.getvalue()

    def test_session_hooks_are_shown_before_they_are_written(self):
        mine = {"model": "x", "hooks": {"SessionEnd": [{"hooks": [{"type": "command", "command": "mine"}]}]}}
        self.write(mine)
        self.assertIn("SessionStart", self.hooks(False))
        self.assertEqual(mine, self.read())
        self.hooks(True)
        after = self.read()
        self.assertEqual(("x", mine["hooks"]["SessionEnd"][0]), (after["model"], after["hooks"]["SessionEnd"][0]))
        self.assertEqual((2, 1), (len(after["hooks"]["SessionEnd"]), len(after["hooks"]["SessionStart"])))
        self.assertEqual(60, after["hooks"]["SessionEnd"][1]["hooks"][0]["timeout"])
        self.hooks(True)
        self.assertEqual(after, self.read(), "a second run adds nothing")

    def test_settings_that_cannot_be_read_are_left_alone(self):
        self.write("{broken")
        self.assertRaises(Problem, self.hooks, True)
        with open(self.settings, encoding="utf-8") as source:
            self.assertEqual("{broken", source.read())

    def test_the_push_hook(self):
        setup.push_hook(self.k.shared, io.StringIO())
        self.assertEqual(".githooks", git(self.k.shared, "config", "core.hooksPath"))

    def test_a_download_that_is_not_the_pinned_one_is_never_installed(self):
        settings, real = config.load(OWN), subprocess.run
        packed = io.BytesIO()
        with tarfile.open(fileobj=packed, mode="w:gz") as tar:
            member = tarfile.TarInfo("betterleaks")
            member.size = 3
            tar.addfile(member, io.BytesIO(b"bad"))

        def download(command, **options):
            return subprocess.CompletedProcess(command, 0, packed.getvalue(), b"") if command[0] == "curl" else real(command, **options)

        def refused(words):
            with self.assertRaises(Problem) as caught:
                setup.install_scanner(settings, io.StringIO())
            self.assertIn(words, str(caught.exception))
            self.assertFalse(os.path.exists(setup.scanner(settings)[0]))

        with mock.patch.dict(os.environ, KB_CACHE=os.path.join(self.k.base, "cache")), mock.patch.object(setup.subprocess, "run", download):
            refused("it was not unpacked")
            pin = setup.scanner(settings)[1]
            pin["archive_sha256"] = hashlib.sha256(packed.getvalue()).hexdigest()
            refused("it was not installed")
            pin["binary_sha256"] = hashlib.sha256(b"bad").hexdigest()
            setup.install_scanner(settings, io.StringIO())
            self.assertTrue(os.access(setup.scanner(settings)[0], os.X_OK), "the fixture is a download that would be installed")
            os.unlink(setup.scanner(settings)[0])
            pin["url"] = pin["url"].replace("https", "http")
            refused("must be https")

    def test_every_platform_is_pinned_with_two_checksums(self):
        platforms = config.load(OWN)["scanner"]["platforms"]
        self.assertEqual({"darwin-arm64", "darwin-x64", "linux-arm64", "linux-x64"}, {p["id"] for p in platforms})
        for item in platforms:
            self.assertRegex(item["archive_sha256"] + item["binary_sha256"], r"^[0-9a-f]{128}$")

    def test_wrong_usage_and_problems_have_their_exit_codes(self):
        def kb(*arguments):
            done = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "kb.py"), *arguments], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            return done.returncode, done.stderr.decode()
        self.assertEqual(2, kb("find")[0])
        self.assertEqual(2, kb("nonsense")[0])
        code, said = kb("--repo", self.k.shared, "--checkout", "app", "find", "x")
        self.assertEqual((1, True), (code, "ID=FOLDER" in said))
        self.assertNotIn("Traceback", said)


if __name__ == "__main__":
    unittest.main()

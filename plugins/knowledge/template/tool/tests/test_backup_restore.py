"""The restore of tools/hooks/knowledge-backup.py: what it says about a key, and about an archive it cannot open."""
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "tools", "hooks", "knowledge-backup.py")
REAL_AGE = shutil.which("age") or "/opt/homebrew/bin/age"
MINE, OTHER = "AGE-SECRET-KEY-" + "TESTONLY" * 4, "AGE-SECRET-KEY-" + "ANOTHER1" * 4
# Answers as age 1.4.0 does, exit codes and messages recorded from it. An archive is: header, its key, the tar.
FAKE_AGE = r'''#!%s
import sys
assert sys.argv[1:4] == ["--decrypt", "--identity", "-"], sys.argv
keys = sys.stdin.buffer.read().split()
def stop(message):
    sys.stderr.write("age: error: %%s\nage: report unexpected or unhelpful errors at https://filippo.io/age/report\n" %% message)
    sys.exit(1)
if not keys or not all(k.startswith(b"AGE-SECRET-KEY-") for k in keys):
    stop('reading "-": failed to read "-": error at line 1: unknown identity type')
header, key, body = open(sys.argv[4], "rb").read().split(b"\n", 2)
if key not in keys:
    stop("no identity matched any of the recipients")
if body.endswith(b"CUT"):
    stop("failed to decrypt and authenticate payload chunk, file may be corrupted or tampered with")
sys.stdout.buffer.write(body)
''' % sys.executable


def payload(files):
    """The tar of one archive that lists FILES ({path: content}) and holds all of them."""
    out, rows, members = io.BytesIO(), [], {}
    for path, content in files.items():
        digest = hashlib.sha256(content).hexdigest()
        rows.append({"sha": digest, "size": len(content), "mtime": 1, "source": "notes", "path": path})
        members["blobs/" + digest] = content
    members["manifest.jsonl"] = "".join(json.dumps(row) + "\n" for row in rows).encode()
    members["meta.json"] = json.dumps({"complete": True, "git": {}}).encode()
    with tarfile.open(fileobj=out, mode="w") as tar:
        for name, content in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return out.getvalue()


class Restore(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.drive, self.into = os.path.join(self.dir, "drive"), os.path.join(self.dir, "into")
        os.mkdir(self.drive)
        self.age = os.path.join(self.dir, "age")
        with open(self.age, "w", encoding="utf-8") as out:
            out.write(FAKE_AGE)
        os.chmod(self.age, 0o700)

    def archive(self, hour, files, key=MINE, tail=b""):
        path = os.path.join(self.drive, "knowledge-20261221T%02d0000Z.tar.age" % hour)
        with open(path, "wb") as out:
            out.write(b"age-encryption.org/v1\n" + key.encode() + b"\n" + payload(files) + tail)
        return os.path.basename(path)

    def restore(self, given, age=None):
        environment = dict(os.environ, KNOWLEDGE_BACKUP_HOME=os.path.join(self.dir, "none"))
        done = subprocess.run([sys.executable, "-I", SCRIPT, "restore", "--from", self.drive, "--into", self.into, "--age", age or self.age],
                              input=given.encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment)
        return done.returncode, done.stdout.decode(), done.stderr.decode()

    def test_the_whole_note_or_the_key_alone_restores(self):
        self.archive(1, {"a.md": b"one"})
        self.archive(2, {"a.md": b"two", "b.md": b"b"})
        for given in (MINE, "# created: x\n# public key: age1x\n%s\n" % MINE, "  %s  \r\n" % MINE):
            code, out, err = self.restore(given)
            self.assertEqual((0, ""), (code, err))
            self.assertIn("archives read: 2 of 2; newest: knowledge-20261221T020000Z.tar.age", out)
            self.assertIn("files restored: 2 of 2\nVERDICT: PASS", out)
            with open(os.path.join(self.into, "files", "notes", "a.md"), "rb") as restored:
                self.assertEqual(b"two", restored.read())
            shutil.rmtree(self.into)

    def test_what_is_not_a_key_is_refused_before_any_archive(self):
        self.archive(1, {"a.md": b"one"})
        os.unlink(self.age)  # trying an archive would crash
        for given in ("", " pbpaste | knowledge-backup.py restore", "age1publickey", "hunter2-SENTINEL"):
            code, out, err = self.restore(given)
            self.assertEqual((1, ""), (code, out))
            self.assertIn("is not an age private key", err)
            self.assertNotIn("SENTINEL", err)
            self.assertFalse(os.path.exists(self.into))

    def test_another_key_an_unreadable_and_a_damaged_archive_are_told_apart(self):
        self.archive(1, {"a.md": b"one"}, key=OTHER)
        self.archive(2, {"a.md": b"one"}, tail=b"CUT")
        os.mkdir(os.path.join(self.drive, "knowledge-20261221T030000Z.tar.age"))  # reading it is an OSError for root too
        self.archive(4, {"a.md": b"four"})
        code, out, err = self.restore(MINE)
        self.assertEqual((1, ""), (code, err))
        self.assertIn("archives read: 1 of 4", out)
        verdict = out.strip().split("\n")[-1]
        self.assertTrue(verdict.startswith("VERDICT: FAIL: "), verdict)
        self.assertIn("made for another key: 1 of 4 archives (knowledge-20261221T010000Z.tar.age)", verdict)
        self.assertIn("damaged: 1 of 4 archives (knowledge-20261221T020000Z.tar.age)", verdict)
        self.assertIn("cannot be read (EISDIR; is Google Drive running and online?): 1 of 4 archives (knowledge-20261221T030000Z", verdict)

    def test_the_wrong_key_for_all_of_them_is_one_line(self):
        for hour in range(1, 6):
            self.archive(hour, {"a.md": b"one"}, key=OTHER)
        code, _, err = self.restore(MINE)
        self.assertEqual(1, code)
        self.assertRegex(err, r"^FAILED: made for another key: 5 of 5 archives \(\S+, \S+, \S+, \.\.\.\)\n$")

    @unittest.skipUnless(sys.platform == "darwin", "the policy exists on macOS only")
    def test_files_kept_in_the_cloud_may_be_fetched(self):
        # Started like a command of Claude Code, with fetching switched off, `age` still runs with it on.
        self.archive(1, {"a.md": b"one"})
        policy = "import ctypes; print(ctypes.CDLL(None).getiopolicy_np(3, 0), file=open(%r, 'w'))\n" % os.path.join(self.dir, "policy")
        with open(self.age, "w", encoding="utf-8") as out:
            out.write(FAKE_AGE.replace("import sys\n", "import sys\n" + policy, 1))
        import ctypes
        libc = ctypes.CDLL(None)
        before = libc.getiopolicy_np(3, 0)
        self.assertEqual(0, libc.setiopolicy_np(3, 0, 1))
        self.addCleanup(libc.setiopolicy_np, 3, 0, before)
        self.assertEqual(0, self.restore(MINE)[0])
        with open(os.path.join(self.dir, "policy"), encoding="utf-8") as seen:
            self.assertEqual("2", seen.read().strip())

    @unittest.skipUnless(os.path.exists(REAL_AGE) and shutil.which("age-keygen"), "age is not installed")
    def test_with_the_real_age(self):
        def new_key():
            text = subprocess.run(["age-keygen"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout
            public = subprocess.run(["age-keygen", "-y"], input=text, stdout=subprocess.PIPE).stdout.decode().strip()
            return text.decode(), public
        (mine, public), (other, _) = new_key(), new_key()
        for hour in (1, 2):
            path = os.path.join(self.drive, "knowledge-20261221T%02d0000Z.tar.age" % hour)
            subprocess.run([REAL_AGE, "--encrypt", "--recipient", public, "--output", path], input=payload({"a.md": b"x" * 200000}), check=True)
        code, _, err = self.restore(other, REAL_AGE)
        self.assertEqual((1, True), (code, err.startswith("FAILED: made for another key: 2 of 2 archives")), err)
        shutil.rmtree(self.into)
        with open(path, "r+b") as damaged:
            damaged.seek(100000)
            damaged.write(b"XXXX")
        code, out, _ = self.restore(mine, REAL_AGE)
        self.assertEqual(1, code)
        self.assertIn("archives read: 1 of 2", out)
        self.assertIn("VERDICT: FAIL: damaged: 1 of 2 archives (knowledge-20261221T020000Z.tar.age)", out)


if __name__ == "__main__":
    unittest.main()

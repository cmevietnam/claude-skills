"""Fixtures for test_scan.py: a temporary repository, a scanner cache (real or fake) and a checked run of `kb scan`."""
import atexit
import base64
import concurrent.futures
import glob
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.realpath(__file__))
ROOT = os.path.dirname(HERE)
KB = os.path.join(ROOT, "tools", "kb.py")
PROJECT = os.path.join(HERE, "project")
ZERO = "0" * 40
REASONS = {"scanner-missing", "scanner-checksum", "scanner-exit", "scanner-timeout", "report-invalid", "canary-missed", "bytes-mismatch",
           "not-text", "not-a-file", "range-invalid", "finding", "internal"}
PASS = re.compile(r"kb scan: PASS files=(\d+) images=(\d+) commits=(\d+) bytes=(\d+)(.*)")
FAIL = re.compile(r"kb scan: FAIL ([a-z-]+)( .*)?")
SYSTEM = {"Darwin": "darwin", "Linux": "linux"}.get(platform.system(), platform.system())
PLATFORM = "%s-%s" % (SYSTEM, {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x64"}.get(platform.machine(), platform.machine()))
VERSION = "1.10.0"
# The two rules the fake scanner knows. Written here so that a canary added to the real knowledge.yaml does not break the fakes.
CANARIES = """  canaries:
    - rule: github-pat
      text: "token = ghp_{hex:36}"
    - rule: known-secret-name
      text: "JWT_{}SECRET: {hex:32}"
"""
CANARY = [re.compile(rb"\s*token = ghp_([0-9a-f]{36})\s*"), re.compile(rb"\s*JWT_" rb"SECRET: ([0-9a-f]{32})\s*")]
IMAGES = {"png": b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\xff", "jpg": b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\xfe", "gif": b"GIF89a\x01\x00\x01\x00\x80\xff",
          "webp": b"RIFF\x24\x00\x00\x00WEBPVP8 \xff"}

BUILDING, TEMPLATE = threading.Lock(), {}


def read(path):
    with open(path, "rb") as source:
        return source.read()


def write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as out:
        out.write(content)


def token():
    """A value the github-pat rule reports, never written in any file of this repository."""
    return ("gh" + "p_" + secrets.token_hex(18)).encode()


def generic_key():
    """A value only the generic rule reports: letters and digits in turn, so it never holds a stop word."""
    return "".join(secrets.choice("BCDFGHJKLMNPQRSTVWXZ") + secrets.choice("23456789") for _ in range(20)).encode()


def appears(value, output, width=8):
    """Whether any `width` characters in a row of `value` can be read from `output`, in any encoding we could think of."""
    codes = r"\\x([0-9a-fA-F]{2})|\\u00([0-9a-fA-F]{2})|%([0-9a-fA-F]{2})"
    plain = re.sub(codes, lambda found: chr(int(next(filter(None, found.groups())), 16)), output)
    plain = re.sub(r"\\([0-7]{3})", lambda found: chr(int(found.group(1), 8) % 256), plain)
    squeezed = re.sub(r"[\s\0'\",+\\]", "", plain)
    texts = [output.lower(), plain.lower(), squeezed.lower(), squeezed[::-1].lower()]
    windows = {value[at:at + width] for at in range(len(value) - width + 1)}
    for part in windows:
        word = part.decode("latin-1").lower()
        numbers = [str(byte) for byte in part]
        if any(word in text or part.hex() in text for text in texts) or ",".join(numbers) in re.sub(r"\s", "", output) or " ".join(numbers) in output:
            return True
        for shift in range(3):
            coded = base64.b64encode(b"\0" * shift + part)
            middle = (coded[4:12] if shift else coded[:8]).decode()  # the characters that depend on `part` alone
            if middle in output or middle.replace("+", "-").replace("/", "_") in output:
                return True
    return False


def together(case, cases, function):
    """Run function(name, value) for every item of `cases` in parallel; each failure is reported under its name."""
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        running = {name: pool.submit(function, name, value) for name, value in cases.items()}
    for name, future in running.items():
        with case.subTest(name):
            future.result()


class Run:
    def __init__(self, code, out, err):
        self.code, self.out, self.err = code, out.decode("utf-8", "surrogateescape"), err.decode("utf-8", "surrogateescape")
        self.output = self.out + "\n" + self.err
        # splitlines, not split: a carriage return in a file name must not start a line of its own either.
        self.lines = self.out.splitlines()
        self.findings = sorted(line for line in self.lines if line.startswith("  "))
        self.verdict = self.lines[-1] if self.lines else ""

    def __str__(self):
        return "exit %d\n--- stdout\n%s\n--- stderr\n%s" % (self.code, self.out[-1500:], self.err[-1500:])


class World:
    """One temporary repository with its own scanner cache, HOME and TMPDIR. `case` receives the assertions."""

    def __init__(self, case, commit=True, tmp="tmp", **faults):
        self.case = case
        self.top = os.path.realpath(tempfile.mkdtemp(prefix="kbscan-"))
        case.addCleanup(shutil.rmtree, self.top, True)
        self.repo, self.cache, self.home = (os.path.join(self.top, name) for name in ("repo", "cache", "home"))
        self.tmp, self.record = os.path.join(self.top, tmp), os.path.join(self.top, "record")
        for folder in (self.repo, self.cache, self.home, self.tmp, self.record):
            os.makedirs(folder)
        self.hidden = []
        self.start_repository(commit)
        write(os.path.join(self.repo, ".betterleaks.toml"), read(os.path.join(PROJECT, ".betterleaks.toml")))
        self.settings = read(os.path.join(PROJECT, "knowledge.yaml")).decode()
        self.fake(**faults)

    def start_repository(self, commit):
        """The first world builds the empty and the committed repository; the others copy them (ten git processes less each)."""
        with BUILDING:
            if not TEMPLATE:
                folder = tempfile.mkdtemp(prefix="kbscan-")
                atexit.register(shutil.rmtree, folder, True)
                self.git("init", "-q", "-b", "main", "--template=")
                for key, value in (("gc.auto", "0"), ("user.name", "Tester"), ("user.email", "tester@example.invalid")):
                    self.git("config", key, value)
                shutil.copytree(os.path.join(self.repo, ".git"), os.path.join(folder, "empty"))
                TEMPLATE["base"] = self.commit({b"README.md": b"A clean base.\n"}, "base")
                shutil.copytree(os.path.join(self.repo, ".git"), os.path.join(folder, "committed"))
                shutil.rmtree(os.path.join(self.repo, ".git"))
                TEMPLATE["folder"] = folder
        shutil.copytree(os.path.join(TEMPLATE["folder"], "committed" if commit else "empty"), os.path.join(self.repo, ".git"))
        self.base = TEMPLATE["base"] if commit else None

    # -- the scanner

    def scanner_path(self, version=VERSION, name=PLATFORM):
        return os.path.join(self.cache, "betterleaks", version, name, "betterleaks")

    def save_settings(self):
        write(os.path.join(self.repo, "knowledge.yaml"), self.settings.encode())

    def expect_checksum(self, value, name=PLATFORM):
        expression = r"(?s)(- id: %s\n.*?binary_sha256: )\"?[0-9a-f]{64}\"?" % re.escape(name)
        # Quoted: YAML readers disagree about a plain 0b12... and about 64 digits, and a random checksum is one now and then.
        self.settings, changed = re.subn(expression, lambda found: '%s"%s"' % (found.group(1), value), self.settings, count=1)
        self.case.assertEqual(changed, 1, "fixture: knowledge.yaml has no platform %s" % name)
        self.save_settings()

    def fake(self, **faults):
        self.settings, changed = re.subn(r"(?s)  canaries:\n.*?(?=  platforms:)", lambda _: CANARIES, self.settings, count=1)
        self.case.assertEqual(changed, 1, "fixture: knowledge.yaml has no canaries before its platforms")
        source = read(os.path.join(HERE, "scan_fake.py")).decode().replace("SETTINGS = {}", "SETTINGS = " + repr(dict(faults, echo=bool(faults))), 1)
        content = ("#!%s -IS\n%s" % (os.path.realpath(sys.executable), source)).encode()
        checksum = hashlib.sha256(content).hexdigest()
        with BUILDING:
            shared = os.path.join(TEMPLATE["folder"], checksum)
            if not os.path.exists(shared):
                write(shared, content)
                os.chmod(shared, 0o755)
        if os.path.exists(self.scanner_path()):
            os.unlink(self.scanner_path())
        os.makedirs(os.path.dirname(self.scanner_path()), exist_ok=True)
        os.link(shared, self.scanner_path())
        self.expect_checksum(checksum)
        return self

    def own_scanner(self, more=b"", mode=0o755):
        """Replace the shared file by one this world may change."""
        content = read(self.scanner_path()) + more
        os.unlink(self.scanner_path())
        write(self.scanner_path(), content)
        os.chmod(self.scanner_path(), mode)

    def real(self):
        """Use the installed scanner and the real canaries. Absent is a failure: a skip would read as a pass."""
        self.cache = os.environ.get("KB_TEST_SCANNER_CACHE") or os.path.expanduser("~/.cache/kb")
        installed = self.scanner_path()
        if not os.path.isfile(installed):
            self.case.fail("the real scanner is not installed at %s; this test needs it and is not skipped" % installed)
        self.settings = read(os.path.join(PROJECT, "knowledge.yaml")).decode()
        self.save_settings()
        return self

    def records(self):
        return [json.loads(read(path)) for path in sorted(glob.glob(os.path.join(self.record, "*.json")))]

    def written(self):
        """The files the last scanner run saw, as (canary contents, other contents)."""
        self.case.assertTrue(self.records(), "the scanner was not run")
        canaries, others = [], []
        for item in self.records()[-1]["files"]:
            content = base64.b64decode(item["content"])
            (canaries if any(form.fullmatch(content) for form in CANARY) else others).append((item["name"], content))
        return canaries, others

    # -- git

    def environment(self, **more):
        result = {"PATH": os.environ["PATH"], "HOME": self.home, "TMPDIR": self.tmp, "KB_CACHE": self.cache, "LANG": "en_US.UTF-8",
                  "PYTHONDONTWRITEBYTECODE": "1"}
        result.update(more)
        return {key: value for key, value in result.items() if value is not None}

    def git(self, *arguments, stdin=b"", repo=None, check=True, env=None):
        environment = self.environment(GIT_CONFIG_NOSYSTEM="1", **(env or {}))
        done = subprocess.run(["git", "-C", repo or self.repo, *arguments], input=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment)
        if check and done.returncode != 0:
            self.case.fail("fixture: git %s: %s" % (arguments[0], done.stderr.decode("utf-8", "replace")))
        return done.stdout.decode("utf-8", "surrogateescape").strip() if check else done

    def blob(self, content):
        return self.git("hash-object", "-w", "--stdin", stdin=content)

    def stage(self, files, mode="100644"):
        """Set index entries without the working tree, so that a name no file system takes can be tested. None deletes."""
        rows = b""
        for path, content in files.items():
            if content is None:
                rows += b"0 " + ZERO.encode() + b"\t" + path + b"\0"
            else:
                sha = content if isinstance(content, str) else self.blob(content)
                rows += mode.encode() + b" " + sha.encode() + b"\t" + path + b"\0"
        self.git("update-index", "-z", "--index-info", stdin=rows)

    def commit(self, files, message="a change", *options, mode="100644"):
        self.stage(files, mode)
        text = message if isinstance(message, bytes) else message.encode()
        self.git("commit", "-q", "--allow-empty", "--no-verify", "--cleanup=verbatim", "-F", "-", *options, stdin=text)
        return self.git("rev-parse", "HEAD")

    def tag(self, name, target, message):
        self.git("tag", "-a", "-F", "-", name, target, stdin=message)
        return self.git("rev-parse", "refs/tags/" + name)

    def raw(self, sha):
        return self.git("cat-file", self.git("cat-file", "-t", sha), sha, check=False).stdout

    # -- values that must never be printed

    def token(self):
        value = token()
        self.hidden.append(value[4:])
        return value

    def sentinel(self):
        value = secrets.token_hex(16).encode()
        self.hidden.append(value)
        return value

    def key(self):
        value = generic_key()
        self.hidden.append(value)
        return value

    # -- kb scan

    def command(self, *arguments):
        return [sys.executable, KB, "--repo", self.repo, "scan", *arguments]

    def scan(self, *arguments, stdin=b"", env=None):
        """Run `kb scan` and check what must hold on every run, whatever its result."""
        tmp = tempfile.mkdtemp(dir=self.tmp)  # its own, because some cases run side by side in one world
        process = subprocess.Popen(self.command(*arguments), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   env=self.environment(**dict(env or {}, TMPDIR=tmp)), cwd=self.home, start_new_session=True)
        try:
            out, err = process.communicate(stdin, timeout=60)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            self.case.fail("kb scan %s did not end within 60 s" % " ".join(arguments))
        run = Run(process.returncode, out, err)
        self.case.assertEqual(os.listdir(tmp), [], "the temporary folder is still there\n%s" % run)
        os.rmdir(tmp)
        self.check(run)
        return run

    def check(self, run):
        case = self.case
        case.assertNotIn("Traceback", run.err, "a stack trace shows the values of a failure\n%s" % run)
        verdicts = [line for line in run.lines if line.startswith("kb scan:")]
        case.assertEqual(verdicts, [run.verdict], "expected one verdict, as the last line of stdout\n%s" % run)
        passed, failed = PASS.fullmatch(run.verdict), FAIL.fullmatch(run.verdict)
        case.assertTrue(passed or failed, "a verdict of the wrong form\n%s" % run)
        case.assertEqual(run.code, 0 if passed else 1, "the exit code must agree with the verdict\n%s" % run)
        run.reason = failed.group(1) if failed else None
        run.counts = tuple(int(number) for number in passed.groups()[:4]) if passed else None
        run.suffix = passed.group(5) if passed else None
        if failed:
            case.assertIn(run.reason, REASONS, "a reason the contract does not name\n%s" % run)
        self.check_hidden(run.output)

    def check_hidden(self, output):
        values = list(self.hidden)
        for record in self.records():
            for item in record["files"]:
                for form in CANARY:
                    values += [found.group(1) for found in form.finditer(base64.b64decode(item["content"]))]
        for value in values:
            # The value itself is left out of the message on purpose.
            self.case.assertFalse(appears(value, output), "a value of %d characters was printed (item %d of %d)" % (len(value), values.index(value) + 1, len(values)))

    def passes(self, *arguments, files=None, images=0, commits=0, say=False, **options):
        run = self.scan(*arguments, **options)
        self.case.assertIsNotNone(run.counts, "expected a PASS\n%s" % run)
        self.case.assertEqual(run.findings, [], str(run))
        if not say:
            self.case.assertEqual(run.suffix, "", "text after the counts\n%s" % run)
        if files is not None:
            self.case.assertEqual(run.counts[:3], (files, images, commits), "files, images, commits\n%s" % run)
        if self.records():
            canaries, others = self.written()
            self.case.assertEqual(len(canaries), 2, "each canary in its own file, on every run")
            self.case.assertEqual(run.counts[3], sum(len(content) for _, content in others), "bytes= must be what was written without the canaries")
        return run

    def fails(self, reason, *arguments, findings=None, **options):
        """`reason` is one word, or a set where the contract lets several be named. `findings` is the exact list of lines."""
        run = self.scan(*arguments, **options)
        self.case.assertIsNotNone(run.reason, "expected a FAIL\n%s" % run)
        self.case.assertIn(run.reason, {reason} if isinstance(reason, str) else reason, str(run))
        if findings is not None:
            self.case.assertEqual(run.findings, sorted("  " + line for line in findings), str(run))
        return run


def alive(pid):
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], stdout=subprocess.PIPE).stdout.decode().strip()
    return bool(state) and not state.startswith("Z")


def wait_for(condition, seconds=20):
    """Wait for something another process does; False when it did not happen in time."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False

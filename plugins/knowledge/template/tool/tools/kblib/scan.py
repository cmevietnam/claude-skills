"""kb scan: the secret scan in front of every commit and push. Contract: tools/SCAN.md.

It fails closed. Nothing here prints what was read: every message is a fixed text, a rule, a commit or a path that
the scan itself found clean.
"""
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import tempfile

from . import pushed, setup
from .common import Problem
from .pushed import Refused

LIMIT = 120  # seconds
IMAGE = re.compile(rb"\x89PNG\r\n\x1a\n|\xff\xd8\xff|GIF8[79]a|RIFF.{4}WEBP", re.S)
WIDE = re.compile(rb"(?:[\x20-\x7e]\0){8,}|(?:\0[\x20-\x7e]){8,}")
READ = re.compile(rb"scanned ~(\d+) bytes")
SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)


class Stopped(BaseException):
    pass


def shown(name):
    """A path on one line, whatever bytes it holds, so that it cannot look like another line of the output."""
    out = []
    for char in name.decode("utf-8", "surrogateescape"):
        if 0xDC80 <= ord(char) <= 0xDCFF:
            out.append("\\x%02x" % (ord(char) - 0xDC00))
        elif char == "\\" or not char.isprintable():
            out.append(char.encode("unicode_escape").decode())
        else:
            out.append(char)
    return "".join(out)


def is_text(content):
    try:
        content.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return b"\0" not in content


def planted(text):
    """{hex:N} becomes N hexadecimal characters, {key:N} N letters and digits in turn, which never spell a word a rule spares, {} nothing."""
    text = text.replace("{}", "")
    text = re.sub(r"\{hex:(\d+)\}", lambda found: secrets.token_hex(int(found.group(1)))[:int(found.group(1))], text)
    return re.sub(r"\{key:(\d+)\}", lambda found: "".join(secrets.choice(("BCDFGHJKLMNPQRSTVWXZ", "23456789")[n % 2]) for n in range(int(found.group(1)))), text)


class Batch:
    """The files the scanner reads, each under a number, and what each of them is."""

    def __init__(self, added, canaries):
        self.added, self.items, self.images = added, [], 0
        self.canaries, self.binary = {}, []
        for canary in canaries:
            value = planted(canary["text"])
            self.canaries[self.add("canary", canary["rule"], value.encode())] = canary["rule"]
        for sha, content in added.blobs.items():
            image = bool(IMAGE.match(content))
            self.images += image
            # The scanner reads no archive, also not one behind the first bytes of an image.
            if (b"PK\3\4" in content) if image else not is_text(content):
                self.binary.append(sha)
                continue
            self.add("blob", sha, content)
            wide = b"\n".join(found.replace(b"\0", b"") for found in WIDE.findall(content)) if image else b""
            if wide:  # nor any UTF-16 text
                self.add("blob", sha, wide)
        for kind, objects in (("commit", added.commits), ("tag", added.tags)):
            for sha, content in objects.items():
                self.add(kind, sha, content)
        self.lines, text = [], []  # of the file of names: which name each line belongs to
        for owner in [("name", name) for name in added.names] + [("ref", name) for name in added.refs]:
            text.append(owner[1])
            self.lines += [owner] * (owner[1].count(b"\n") + 1)
        if text:
            self.add("names", None, b"\n".join(text) + b"\n")

    def add(self, kind, what, content):
        self.items.append((kind, what, content))
        return len(self.items) - 1

    def size(self, canaries):
        return sum(len(content) for kind, _, content in self.items if canaries or kind != "canary")

    def write(self, folder):
        for number, (_, _, content) in enumerate(self.items):
            with open(os.path.join(folder, "%d.txt" % number), "wb") as out:
                out.write(content)


def limit():
    """KB_SCAN_TIMEOUT may make the wait shorter, never longer."""
    try:
        given = float(os.environ.get("KB_SCAN_TIMEOUT", ""))
    except ValueError:
        return LIMIT
    return given if 0 < given < LIMIT else LIMIT


def execute(binary, settings, top):
    """Run the scanner on `top`/data. Returns (report, log)."""
    empty, report = os.path.join(top, "empty"), os.path.join(top, "report.json")
    # The folder is named relative to an empty one: a rule may spare a path, and TMPDIR may be below a folder `tests`.
    command = [binary, "dir", "../data", "--config", settings, "--gitleaks-ignore-path", empty, "--ignore-gitleaks-allow", "--redact", "--no-banner",
               "--no-color", "--exit-code", "0", "--report-format", "json", "--report-path", report]
    process = None
    try:
        signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
        try:
            process = subprocess.Popen(command, cwd=empty, env={"PATH": "/usr/bin:/bin", "HOME": os.path.join(top, "home")}, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        except OSError:
            raise Refused("scanner-exit", "the scanner could not be started") from None
        finally:
            signal.pthread_sigmask(signal.SIG_UNBLOCK, SIGNALS)
        try:
            log = process.communicate(timeout=limit())[0]
        except subprocess.TimeoutExpired:
            raise Refused("scanner-timeout", "the scanner did not end in time") from None
    finally:
        if process is not None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass  # it ended, and nothing of it is left
            process.wait()
            process.stdout.close()
    if process.returncode != 0:
        raise Refused("scanner-exit", "the scanner ended with %d" % process.returncode)
    try:
        with open(report, encoding="utf-8") as source:
            return json.load(source), log
    except (OSError, ValueError):
        raise Refused("report-invalid", "the report is not JSON") from None


def findings(report, batch, top):
    """[(item number, rule, line)] of the report, every entry of the expected form and in a file that was written."""
    found = []
    if not isinstance(report, list):
        raise Refused("report-invalid", "the report is not a list")
    for entry in report:
        rule, path, line = (entry.get(key) for key in ("RuleID", "File", "StartLine")) if isinstance(entry, dict) else (None, None, None)
        if not isinstance(rule, str) or not isinstance(path, str) or not isinstance(line, int) or isinstance(line, bool):
            raise Refused("report-invalid", "an entry of the report has another form")
        folder, name = os.path.split(os.path.normpath(os.path.join(top, "empty", path)))
        number = re.fullmatch(r"(\d{1,9})\.txt", name)
        if folder != os.path.join(top, "data") or not number or int(number.group(1)) >= len(batch.items):
            raise Refused("report-invalid", "an entry of the report names a file that was not scanned")
        found.append((int(number.group(1)), rule if re.fullmatch(r"[\w.-]{1,80}", rule, re.A) else "a-rule", line))
    return found


def judge(found, log, batch):
    """(lines to print, reason, detail); the reason is None for a pass."""
    lines, secret, seen, extra = [], set(), set(), []
    for number, rule, line in sorted(set(found)):
        kind, what, _ = batch.items[number]
        if kind == "canary" and rule == batch.canaries[number]:
            seen.add(number)
        elif kind == "names":
            owner = batch.lines[line - 1] if 0 < line <= len(batch.lines) else ("name", None)
            if (rule, owner) not in extra:
                extra.append((rule, owner))
                lines.append("  %s a %s name" % (rule, "ref" if owner[0] == "ref" else "file"))
            secret.add(owner[1])
        else:
            extra.append((kind, what, rule, line))
    hide = None in secret  # a finding we cannot place: then no name is printed

    def place(sha):
        clean = [name for name in batch.added.paths.get(sha, []) if not hide and name not in secret]
        return shown(clean[0]) if clean else "a file with a hidden name" if batch.added.paths.get(sha) else "blob %s" % sha.decode()

    for kind, what, rule, line in (row for row in extra if len(row) == 4):
        lines.append("  %s %s:%d" % (rule, place(what), line) if kind == "blob" else "  %s a canary" % rule if kind == "canary" else
                     "  %s %s %s message" % (rule, kind, what.decode()))
    if len(seen) != len(batch.canaries):
        return lines, "canary-missed", "the scanner did not report a value that was planted for it"
    if [int(number) for number in READ.findall(log)] != [batch.size(True)]:
        return lines, "bytes-mismatch", "the scanner did not read exactly what was written for it"
    if lines:
        return lines, "finding", "%d in what would be added" % len(lines)
    if batch.binary:
        return lines, "not-text", place(batch.binary[0])
    if batch.added.special:
        return lines, "not-a-file", shown(batch.added.special[0])  # a secret name is a finding, and was returned above
    return lines, None, None


def collect(repo, options, stdin):
    if options.staged:
        return pushed.staged(repo)
    if options.push:
        return pushed.pushed(repo, getattr(stdin, "buffer", stdin).read().split(b"\n"))
    return pushed.ranged(repo, options.range)


def examine(repo, config, options, stdin, top):
    try:
        binary, pin = setup.scanner(config)
    except Problem:
        raise Refused("scanner-missing", "knowledge.yaml pins none for this machine") from None
    if not os.path.isfile(binary):
        raise Refused("scanner-missing", "run kb setup")
    if setup.digest(binary) != pin["binary_sha256"]:
        raise Refused("scanner-checksum", "the scanner is not the pinned one; it was not run")
    settings = os.path.join(repo, config["scanner"]["config"])
    if not os.path.isfile(settings) or not config["scanner"]["canaries"]:
        raise Refused("internal", "no scanner settings, or no canary")
    added = collect(repo, options, stdin)
    batch = Batch(added, config["scanner"]["canaries"])
    for name in ("data", "empty", "home"):
        os.mkdir(os.path.join(top, name), 0o700)
    batch.write(os.path.join(top, "data"))
    report, log = execute(binary, settings, top)
    lines, reason, detail = judge(findings(report, batch, top), log, batch)
    if options.push and not added.refs:
        lines.append("nothing is pushed: only the canaries were scanned")
    if reason:
        return lines, "FAIL %s %s" % (reason, detail)
    return lines, "PASS files=%d images=%d commits=%d bytes=%d" % (len(added.blobs), batch.images, len(added.commits), batch.size(False))


def scan(repo, config, options, stdin, out):
    def stop(*_):
        raise Stopped()

    before, top = {}, None
    try:
        signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
        try:
            before = {number: signal.signal(number, stop) for number in SIGNALS}
            top = os.path.realpath(tempfile.mkdtemp(prefix="kb-scan-"))
        finally:
            signal.pthread_sigmask(signal.SIG_UNBLOCK, SIGNALS)
        lines, verdict = examine(repo, config, options, stdin, top)
    except Refused as refused:
        lines, verdict = [], "FAIL %s %s" % refused.args
    except Stopped:
        lines, verdict = [], "FAIL internal the scan was stopped"
    except Exception as error:  # its text may hold what was read
        lines, verdict = [], "FAIL internal %s" % type(error).__name__
    finally:
        for number in before:
            signal.signal(number, signal.SIG_IGN)
        if top:
            shutil.rmtree(top, ignore_errors=True)
        for number, handler in before.items():
            signal.signal(number, handler if handler is not None else signal.SIG_DFL)
    if top and os.path.exists(top):
        lines, verdict = [], "FAIL internal the temporary folder could not be removed"
    encoding = getattr(out, "encoding", None) or "utf-8"
    for line in lines + ["kb scan: " + verdict]:
        out.write(line.encode(encoding, "backslashreplace").decode(encoding) + "\n")
    out.flush()
    return 0 if verdict.startswith("PASS") else 1

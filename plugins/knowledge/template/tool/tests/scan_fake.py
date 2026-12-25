"""A stand-in for betterleaks 1.10.0 in `dir` mode, for what the real one will not do on demand.

scan_support.py copies this file with a shebang and its own SETTINGS, so nothing reaches it through the
environment. Kept as strict as the real scanner (measured 2026-12-21): the flags below are the real ones and
any other exits 126, the config must be readable (exit 1), files are skipped by name, an inline allow comment and
an ignore file work unless the caller turns them off, and the log line and the report have the real shape.
"""
import base64
import json
import os
import re
import signal
import sys
import time

SETTINGS = {}

WITH_VALUE = {"-b": "--baseline-path", "-c": "--config", "-i": "--gitleaks-ignore-path", "-l": "--log-level", "-f": "--report-format",
              "-r": "--report-path"}
VALUES = set(WITH_VALUE.values()) | {"--confidence", "--disable-rule", "--enable-rule", "--isolate-rule", "--exit-code", "--max-archive-depth",
                                     "--max-decode-depth", "--max-target-megabytes", "--regex-engine", "--timeout"}
SWITCHES = {"--follow-symlinks", "--ignore-gitleaks-allow", "--no-banner", "--no-color", "--redact", "--verbose", "-v", "--unsafe-auto-load-config"}
RULES = [("github-pat", re.compile(rb"ghp_[0-9a-zA-Z]{36}")), ("known-secret-name", re.compile(rb"JWT_SECRET: ([^\s\"'`]{8,})"))]
SKIPPED = re.compile(r"(?i)(\.(png|jpe?g|gif|webp|zip|docx|xlsx|pdf)|package-lock\.json|yarn\.lock|go\.sum)$")
ALLOW = re.compile(rb"(gitleaks|betterleaks):allow")


def refuse(message, code):
    sys.stderr.write("Error: %s\n" % message)
    sys.exit(code)


def parse(arguments):
    if not arguments or arguments[0] not in ("dir", "directory", "file"):
        refuse("unknown command", 126)
    options, targets, at = {}, [], 1
    while at < len(arguments):
        word = arguments[at]
        at += 1
        if not word.startswith("-") or word == "-":
            targets.append(word)
            continue
        name, equals, value = word.partition("=")
        name = WITH_VALUE.get(name, name)
        if name in VALUES:
            if not equals:
                if at == len(arguments):
                    refuse("flag needs an argument: %s" % name, 126)
                value = arguments[at]
                at += 1
        elif name in SWITCHES:
            value = value if equals else True
        else:
            refuse("unknown flag: %s" % name, 126)
        options[name] = value
    return options, targets or ["."]


def ignored(options):
    place = options.get("--gitleaks-ignore-path", ".")
    names = [place] + [os.path.join(place, name) for name in (".betterleaksignore", ".gitleaksignore")]
    lines = set()
    for name in names:
        if os.path.isfile(name):
            with open(name, encoding="utf-8") as source:
                lines.update(source.read().split())
    return lines


def ancestors(path):
    result = []
    path = os.path.realpath(path)
    while path != os.path.dirname(path):
        result.append([path, os.stat(path).st_mode & 0o7777])
        path = os.path.dirname(path)
    return result


def main():
    options, targets = parse(sys.argv[1:])
    config = options.get("--config")
    if config is None or not os.path.isfile(config):
        refuse("unable to load the config", 1)
    skip = ignored(options)
    files, findings, total = [], [], 0
    for target in targets:
        for folder, _, names in os.walk(target):
            for name in names:
                path = os.path.join(folder, name)
                with open(path, "rb") as source:
                    content = source.read()
                files.append({"name": name, "path": os.path.realpath(path), "content": base64.b64encode(content).decode()})
                if SKIPPED.search(name) or content.startswith(b"PK\3\4"):
                    continue
                total += len(content)
                for number, line in enumerate(content.split(b"\n"), 1):
                    for rule, expression in RULES:
                        for _ in expression.finditer(line):
                            mark = "%s:%s:%d" % (path, rule, number)
                            if mark in skip or (ALLOW.search(line) and not options.get("--ignore-gitleaks-allow")):
                                continue
                            findings.append({
                                "RuleID": rule, "Description": "a rule", "StartLine": number, "EndLine": number, "StartColumn": 1, "EndColumn": 2,
                                "Match": "REDACTED", "Secret": "REDACTED", "Attributes": {"path": path, "resource": "fs.content"}, "Tags": [],
                                "Fingerprint": mark, "File": path, "SymlinkFile": "", "Commit": "", "Entropy": 3.9, "Author": "", "Email": "",
                                "Date": "", "Message": ""})
    record = {"argv": sys.argv[1:], "options": options, "targets": targets, "environment": dict(os.environ), "cwd": os.path.realpath("."),
              "cwd_entries": os.listdir("."), "modes": ancestors(targets[0]), "files": files, "pid": os.getpid(),
              "config": os.path.realpath(config), "ignore_path": os.path.realpath(options.get("--gitleaks-ignore-path", "."))}
    # Beside the repository, so that every world can share one file: macOS checks each new executable for ~0.3 s.
    place = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(config))), "record", "%d-%d.json" % (time.time_ns(), os.getpid()))
    with open(place + ".new", "w", encoding="utf-8") as out:
        json.dump(record, out)
    os.rename(place + ".new", place)

    if SETTINGS.get("echo"):  # a scanner in trouble may print what it reads; the caller must not pass it on
        for item in files:
            for out in (sys.stdout, sys.stderr):
                out.buffer.write(base64.b64decode(item["content"]) + b"\n")
                out.flush()
    if SETTINGS.get("hang"):
        time.sleep(90)
        sys.exit(0)

    findings = [item for item in findings if item["RuleID"] != SETTINGS.get("drop_rule")]
    for item in findings:
        if item["RuleID"] == SETTINGS.get("rename_rule"):
            item["RuleID"] = "another-rule"
    if SETTINGS.get("swap_files"):
        paths = [item["File"] for item in findings]
        for item, path in zip(findings, paths[1:] + paths[:1]):
            item["File"] = path
    for key in SETTINGS.get("drop_keys", []):
        for item in findings:
            del item[key]
    for key, value in SETTINGS.get("set_keys", {}).items():
        for item in findings:
            item[key] = value
    for entry in SETTINGS.get("extra", []):
        findings.append(dict(findings[0], **entry))
    text = json.dumps(findings, indent=1)
    if "report" in SETTINGS:
        text = SETTINGS["report"]
    elif "wrap" in SETTINGS:
        text = SETTINGS["wrap"] % text
    if text is not None:
        if options.get("--report-format", "json") != "json":
            text = "not json"
        where = options.get("--report-path")
        if where == "-":
            sys.stdout.write(text)
            sys.stdout.flush()
        elif where:
            with open(where, "w", encoding="utf-8") as out:
                out.write(text)

    colour = not options.get("--no-color")

    def log(level, message):
        line = "\x1b[90m10:15AM\x1b[0m \x1b[32m%s\x1b[0m \x1b[1m%s\x1b[0m\n" if colour else "10:15AM %s %s\n"
        sys.stderr.write(line % (level, message))

    if not options.get("--no-banner"):
        sys.stderr.write("\n +\n betterleaks 1.10.0\n\n")
    if options.get("--log-level", "info") in ("trace", "debug", "info"):
        shown = total + SETTINGS.get("bytes_delta", 0)
        line = SETTINGS.get("bytes_line", "scanned ~%d bytes (%d bytes) in 280ms")
        if line:
            log("INF", line % (shown, shown) if "%" in line else line)
    log("WRN", "leaks found: %d" % len(findings)) if findings else log("INF", "no leaks found")
    sys.stderr.flush()
    if SETTINGS.get("signal"):
        os.kill(os.getpid(), signal.SIGKILL)
    if "exit" in SETTINGS:
        sys.exit(SETTINGS["exit"])
    sys.exit(int(options.get("--exit-code", "1")) if findings else 0)


main()

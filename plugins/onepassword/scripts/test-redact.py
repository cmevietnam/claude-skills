#!/usr/bin/env python3
"""Tests for scripts/redact-output.sh (PostToolUse / PostToolUseFailure redactor).

Run: python3 -I scripts/test-redact.py

No vault, no network, no Touch ID. HOME and TMPDIR are temp directories. Every
secret is generated at run time from a seeded generator, and token prefixes are
split in the source, so this file holds nothing a secret scanner can match.

OPGATE_TEST_REDACT_HOOK points the suite at another hook. It exists to check the
suite itself against a throwaway implementation; the target is printed first.
"""
import base64
import concurrent.futures
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

SCRIPTS = os.path.dirname(os.path.realpath(__file__))
PLUGIN = os.path.dirname(SCRIPTS)
HOOK = os.environ.get("OPGATE_TEST_REDACT_HOOK") or os.path.join(SCRIPTS, "redact-output.sh")

ROOT = os.path.realpath(tempfile.mkdtemp(prefix="opgate-test-redact."))
TMPD = os.path.join(ROOT, "tmp")
NOGRANT = os.path.join(ROOT, "home-nogrant")
PROJ = os.path.join(ROOT, "proj")
for _d in (TMPD, NOGRANT, PROJ):
    os.makedirs(_d)

MARK = r"\[REDACTED:[^\]\n]{1,60}\]"
MARK_RE = re.compile(MARK)
SEED = 20261229
# Assembled, so that the source of this file holds nothing a scanner can match.
PWWORD = "PASS" + "WORD"
DBPW = "DB_" + PWWORD + "="
SENTINELS = []  # values that must not end up in any file the hook leaves behind

# --- random material ---------------------------------------------------------

LOWER = "abcdefghijklmnopqrstuvwxyz"
UPPER = LOWER.upper()
DIGIT = "0123456789"
ALNUM = LOWER + UPPER + DIGIT
UPNUM = UPPER + DIGIT
HEX = "0123456789abcdef"
B64 = ALNUM + "+/"
B64URL = ALNUM + "-_"

RNG = random.Random(SEED)


def pick(alphabet, n, r=None):
    r = r or RNG
    return "".join(r.choice(alphabet) for _ in range(n))


def mixed(n, r=None):
    """Looks random to any heuristic: letters and digits interleaved."""
    r = r or RNG
    return "".join(r.choice(DIGIT) if i % 3 == 2 else r.choice(LOWER + UPPER) for i in range(n))


def pw(n=20, r=None):
    r = r or RNG
    return r.choice(LOWER + UPPER) + mixed(n - 1, r)


def b64(data):
    return base64.b64encode(data.encode() if isinstance(data, str) else data).decode()


def uuid(r=None):
    r = r or RNG
    return "-".join(pick(HEX, n, r) for n in (8, 4, 4, 4, 12))


# --- token kinds -------------------------------------------------------------
# name -> (prefix, core generator). Prefixes are split so no scanner matches the
# source of this file.

TOKENS = {
    "aws-akia": ("AK" + "IA", lambda r: pick(UPNUM, 16, r)),
    "aws-asia": ("AS" + "IA", lambda r: pick(UPNUM, 16, r)),
    "github-ghp": ("gh" + "p_", lambda r: pick(ALNUM, 36, r)),
    "github-gho": ("gh" + "o_", lambda r: pick(ALNUM, 36, r)),
    "github-ghu": ("gh" + "u_", lambda r: pick(ALNUM, 36, r)),
    "github-ghs": ("gh" + "s_", lambda r: pick(ALNUM, 36, r)),
    "github-ghr": ("gh" + "r_", lambda r: pick(ALNUM, 36, r)),
    "github-fine": ("github_" + "pat_", lambda r: pick(ALNUM, 22, r) + "_" + pick(ALNUM, 59, r)),
    "gitlab": ("gl" + "pat-", lambda r: pick(ALNUM, 20, r)),
    "npm": ("np" + "m_", lambda r: pick(ALNUM, 36, r)),
    "slack-xoxb": ("xo" + "xb-", lambda r: pick(DIGIT, 12, r) + "-" + pick(DIGIT, 13, r) + "-" + pick(ALNUM, 24, r)),
    "slack-xoxa": ("xo" + "xa-", lambda r: pick(DIGIT, 12, r) + "-" + pick(ALNUM, 24, r)),
    "slack-xoxp": ("xo" + "xp-", lambda r: pick(DIGIT, 12, r) + "-" + pick(DIGIT, 12, r) + "-" + pick(ALNUM, 32, r)),
    "slack-xoxr": ("xo" + "xr-", lambda r: pick(DIGIT, 12, r) + "-" + pick(ALNUM, 24, r)),
    "slack-xoxs": ("xo" + "xs-", lambda r: pick(DIGIT, 12, r) + "-" + pick(ALNUM, 24, r)),
    "openai": ("s" + "k-", lambda r: pick(ALNUM, 48, r)),
    "anthropic": ("s" + "k-ant-api03-", lambda r: pick(B64URL, 92, r) + "AA"),
    "openai-proj": ("s" + "k-proj-", lambda r: pick(ALNUM, 20, r) + "_" + pick(ALNUM, 20, r) + "-" + pick(ALNUM, 20, r)),
    "stripe-sk-live": ("sk_" + "live_", lambda r: pick(ALNUM, 24, r)),
    "stripe-rk-live": ("rk_" + "live_", lambda r: pick(ALNUM, 24, r)),
    "stripe-sk-test": ("sk_" + "test_", lambda r: pick(ALNUM, 24, r)),
    "google-api": ("AI" + "za", lambda r: pick(B64URL, 34, r) + pick(ALNUM, 1, r)),
    "1password-sa": ("ops_" + "ey" + "J", lambda r: pick(ALNUM, 600, r)),
}


class Sec:
    """A secret span inside a template.

    text    what goes into the input
    cores   what must not survive
    prefix  a public prefix the implementation may keep in front of the marker
    """

    def __init__(self, text, cores=None, prefix=""):
        self.text = text
        self.cores = cores if cores is not None else [text]
        self.prefix = prefix

    def regex(self):
        alts = []
        for i, c in enumerate(self.prefix):
            if c in "-_":
                alts.append(self.prefix[: i + 1])
        if self.prefix:
            alts.append(self.prefix)
        if not alts:
            return MARK
        alts = sorted(set(alts), key=len, reverse=True)
        return "(?:%s)?%s" % ("|".join(re.escape(a) for a in alts), MARK)


def token(kind, r=None):
    prefix, gen = TOKENS[kind]
    core = gen(r or RNG)
    return Sec(prefix + core, [core], prefix)


def plain(value):
    return Sec(value)


def tpl(*parts):
    """-> (input text, expected-output regex, strings that must be gone)"""
    text, rx, gone = "", "", []
    for p in parts:
        if isinstance(p, Sec):
            text += p.text
            rx += p.regex()
            gone += p.cores
        else:
            text += p
            rx += re.escape(p)
    return text, rx, gone


def ctl():
    """The positive control appended next to things that must survive."""
    return token("github-ghp")


# --- payloads ----------------------------------------------------------------

_ids = [0]


def payload(tool, tool_input, response=None, event="PostToolUse", cwd=None, **extra):
    _ids[0] += 1
    p = {
        "session_id": "s1",
        "transcript_path": "/nonexistent/s1.jsonl",
        "cwd": cwd or PROJ,
        "permission_mode": "default",
        "hook_event_name": event,
        "tool_name": tool,
        "tool_input": tool_input,
        "tool_use_id": "toolu_%06d" % _ids[0],
        "duration_ms": 12,
    }
    if response is not None:
        p["tool_response"] = response
    p.update(extra)
    return p


def bash_resp(stdout="", stderr="", **extra):
    d = {"stdout": stdout, "stderr": stderr, "interrupted": False, "isImage": False, "noOutputExpected": False}
    d.update(extra)
    return d


def bash(stdout="", stderr="", command="./deploy.sh", cwd=None, **extra):
    return payload("Bash", {"command": command}, bash_resp(stdout, stderr, **extra), cwd=cwd)


def read(content, path=None, cwd=None):
    path = path or os.path.join(PROJ, "sample.txt")
    n = content.count("\n") + 1
    resp = {"type": "text", "file": {"filePath": path, "content": content, "numLines": n, "startLine": 1, "totalLines": n}}
    return payload("Read", {"file_path": path}, resp, cwd=cwd)


def grep(content, path=None, cwd=None):
    n = content.count("\n") + 1
    resp = {"mode": "content", "numFiles": 0, "filenames": [], "content": content, "numLines": n, "totalLines": n}
    ti = {"pattern": ".", "output_mode": "content"}
    if path:
        ti["path"] = path
    return payload("Grep", ti, resp, cwd=cwd)


def failure(error, command="./deploy.sh", cwd=None):
    return payload("Bash", {"command": command}, event="PostToolUseFailure", cwd=cwd, error=error, is_interrupt=False)


# --- running -----------------------------------------------------------------

class Res:
    def __init__(self, rc, out, err, secs):
        self.rc, self.out, self.err, self.secs = rc, out, err, secs

    @property
    def text(self):
        return self.out.decode("utf-8", "replace") + self.err.decode("utf-8", "replace")


def hook_env(home):
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("OPGATE_", "PYTHON", "CLAUDE", "LC_")) and k != "LANG"
    }
    # /bin first: `env bash` in the shebang must resolve to macOS bash 3.2.
    env.update(HOME=home, TMPDIR=TMPD, CLAUDE_PLUGIN_ROOT=PLUGIN, PATH="/bin:" + os.environ["PATH"])
    return env


def run(p, home=NOGRANT, raw=None, timeout=30, argv=None):
    data = raw if raw is not None else json.dumps(p, ensure_ascii=False).encode("utf-8", "backslashreplace")
    t = time.monotonic()
    try:
        c = subprocess.run(argv or [HOOK], input=data, capture_output=True, env=hook_env(home), cwd=ROOT, timeout=timeout)
    except subprocess.TimeoutExpired:
        return Res("timeout", b"", b"", timeout)
    except OSError as e:
        return Res("cannot run: %s" % e.strerror, b"", b"", 0)
    return Res(c.returncode, c.stdout, c.stderr, time.monotonic() - t)


def forms(s):
    raw = s.encode("utf-8", "replace")
    out = {
        s,
        json.dumps(s)[1:-1],
        json.dumps(s, ensure_ascii=False)[1:-1],
        base64.b64encode(raw).decode().rstrip("="),
        base64.urlsafe_b64encode(raw).decode().rstrip("="),
        raw.hex(),
        raw.hex().upper(),
    }
    if len(s) > 32:
        out.update(s[i : i + 16] for i in range(0, len(s) - 15, 16))
    return [x for x in out if len(x) >= 6]


def leaked(res, gone):
    hay = res.text
    return [g for g in gone if any(f in hay for f in forms(g))]


def text_fields(resp):
    if isinstance(resp, str):
        return {"": resp}
    if "stdout" in resp:
        return {"stdout": resp["stdout"], "stderr": resp["stderr"]}
    if isinstance(resp.get("file"), dict) and "content" in resp["file"]:
        return {"file.content": resp["file"]["content"]}
    if "content" in resp:
        return {"content": resp["content"]}
    return {}


def shape(resp):
    """The response with its text strings blanked: everything that must not change."""
    if isinstance(resp, str):
        return '"TEXT"'
    c = json.loads(json.dumps(resp))
    for k in ("stdout", "stderr", "content"):
        if isinstance(c.get(k), str):
            c[k] = "TEXT"
    if isinstance(c.get("file"), dict) and isinstance(c["file"].get("content"), str):
        c["file"]["content"] = "TEXT"
    return json.dumps(c, sort_keys=True)


def parse_one(res):
    try:
        obj = json.loads(res.out.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        return None, "stdout is not one JSON value (%s)" % e.__class__.__name__
    if not isinstance(obj, dict):
        return None, "stdout is not a JSON object"
    return obj, None


def check_post(p, res, gone):
    """Common contract of a redacting PostToolUse answer -> (problems, updated texts)."""
    bad = []
    if res.rc != 0:
        bad.append("rc=%s" % res.rc)
    if not res.out:
        return bad + ["printed nothing"], {}
    obj, err = parse_one(res)
    if err:
        return bad + [err], {}
    hso = obj.get("hookSpecificOutput")
    if not isinstance(hso, dict) or "updatedToolOutput" not in hso:
        return bad + ["no hookSpecificOutput.updatedToolOutput"], {}
    if hso.get("hookEventName") != "PostToolUse":
        bad.append("hookEventName=%r" % hso.get("hookEventName"))
    orig, new = p["tool_response"], hso["updatedToolOutput"]
    if type(orig) is not type(new):
        return bad + ["updatedToolOutput changed type"], {}
    if shape(orig) != shape(new):
        bad.append("non-text fields changed")
    ctx = hso.get("additionalContext")
    if not isinstance(ctx, str) or "redact" not in ctx.lower() or "opgate unlock" not in ctx or len(ctx) > 600:
        bad.append("additionalContext missing, too long, or lacks 'redact' / 'opgate unlock'")
    if leaked(res, gone):
        bad.append("SECRET SURVIVED (%d of %d)" % (len(leaked(res, gone)), len(gone)))
    return bad, text_fields(new)


def verdict(name, problems):
    return [(not problems, name if not problems else "%s -> %s" % (name, "; ".join(problems)))]


def redacts(name, p, gone=(), keep=(), exact=None, home=NOGRANT):
    """exact: {field: regex} for a full match of an updated text field."""
    res = run(p, home)
    bad, new = check_post(p, res, list(gone))
    if new:
        if not any(MARK_RE.search(v) for v in new.values()):
            bad.append("no [REDACTED:<kind>] marker")
        for k in keep:
            if not any(k in v for v in new.values()):
                bad.append("lost text %r" % k[:40])
        for field, rx in (exact or {}).items():
            if not re.fullmatch(rx, new.get(field, ""), re.S):
                bad.append("%s is not the input with only the value replaced" % (field or "string"))
        for field, v in text_fields(p["tool_response"]).items():
            if not any(g in v for g in gone) and new.get(field) != v:
                bad.append("%s held no secret but changed" % field)
    return verdict(name, bad)


def silent(name, p, home=NOGRANT):
    res = run(p, home)
    bad = []
    if res.rc != 0:
        bad.append("rc=%s" % res.rc)
    if res.out:
        bad.append("expected zero bytes, got %d" % len(res.out))
    return verdict(name, bad)


CASES = []  # (section, thunk) ; thunk -> [(ok, name)]


def case(section, fn, *a, **kw):
    CASES.append((section, lambda: fn(*a, **kw)))


def simple(section, name, *parts, tool=bash, **kw):
    text, rx, gone = tpl(*parts)
    field = {bash: "stdout", read: "file.content", grep: "content"}[tool]
    case(section, redacts, name, tool(text, **kw), gone=gone, exact={field: rx})


# =============================================================================
# 1. registration (the hook is dead code unless hooks.json runs it)

def registration(event, tool):
    name = "hooks.json runs redact-output.sh on %s for %s" % (event, tool)
    with open(os.path.join(PLUGIN, "hooks", "hooks.json")) as f:
        hooks = json.load(f)["hooks"]
    cmds = [
        h["command"]
        for m in hooks.get(event, [])
        if re.fullmatch(m.get("matcher") or ".*", tool)
        for h in m["hooks"]
        if "redact-output.sh" in h.get("command", "")
    ]
    if not cmds:
        return verdict(name, ["not registered"])
    # Run the registered string the way Claude Code does, through a shell.
    s = ctl()
    p = bash("v " + s.text) if event == "PostToolUse" else failure("Exit code 1\nv " + s.text)
    res = run(p, argv=["/bin/sh", "-c", cmds[0]])
    bad = []
    if res.rc != 0:
        bad.append("registered command rc=%s" % res.rc)
    if not res.out or leaked(res, s.cores):
        bad.append("registered command did not answer without the value")
    return verdict(name, bad)


for _t in ("Bash", "Read", "Grep"):
    case("registration", registration, "PostToolUse", _t)
case("registration", registration, "PostToolUseFailure", "Bash")

# =============================================================================
# 2. token kinds, wherever they occur

for kind in TOKENS:
    s = token(kind)
    simple("token kinds", kind, "before\nthe value is ", s, " ok\nPORT=3000\n")

_a, _b, _c = token("github-ghp"), token("aws-akia"), token("gitlab")
simple("token kinds", "quoted, bracketed, repeated, no trailing newline",
       "'", _a, "'\n[", _b, "]\n(", _c, "),\"", _a, "\"\n", _a)

_hook = pick(ALNUM, 24)
_text = "notify https://hooks.sla" + "ck.com/services/T" + pick(UPNUM, 10) + "/B" + pick(UPNUM, 10) + "/" + _hook + " now\n"
case("token kinds", redacts, "Slack incoming webhook", bash(_text), gone=[_hook], keep=["notify ", " now\n"])
for _host in ("discord.com", "discordapp.com"):
    _hook = pick(B64URL, 68)
    _text = "notify https://" + _host + "/api/web" + "hooks/" + pick(DIGIT, 19) + "/" + _hook + " now\n"
    case("token kinds", redacts, "Discord webhook " + _host, bash(_text), gone=[_hook], keep=["notify ", " now\n"])


def jwt(r=None):
    a, b, c = pick(B64URL, 20, r), pick(B64URL, 60, r), pick(B64URL, 43, r)
    return Sec("ey" + "J" + a + "." + "ey" + "J" + b + "." + c, [a, b, c], "ey" + "J")


simple("token kinds", "JWT", "jwt ", jwt(), " end")
simple("token kinds", "token in a Read result", "a: 1\nnote ", token("github-ghp"), "\n", tool=read)
simple("token kinds", "token in a Grep result", "12:x ", token("aws-akia"), "\n13:y", tool=grep)

_a, _b = token("github-ghp"), token("npm")
_t1, _r1, _g1 = tpl("out ", _a, "\n")
_t2, _r2, _g2 = tpl("warn ", _b, "\n")
case("token kinds", redacts, "stdout and stderr both", bash(_t1, _t2), gone=_g1 + _g2,
     exact={"stdout": _r1, "stderr": _r2})
case("token kinds", redacts, "stderr only, stdout untouched", bash("PORT=3000\n", _t2), gone=_g2,
     exact={"stdout": re.escape("PORT=3000\n"), "stderr": _r2})

# =============================================================================
# 3. private key blocks

END5 = "-----"


def begin(t):
    return END5 + "BEGIN " + t + END5


def end(t):
    return END5 + "END " + t + END5


def key_body(r=None, lines=5):
    return [pick(B64, 64, r) for _ in range(lines)] + [pick(B64, 22, r) + "=="]


KEY_TYPES = ["PRIVATE" + " KEY", "RSA PRIVATE" + " KEY", "EC PRIVATE" + " KEY", "DSA PRIVATE" + " KEY",
             "OPENSSH PRIVATE" + " KEY", "ENCRYPTED PRIVATE" + " KEY", "PGP PRIVATE" + " KEY BLOCK"]

for t in KEY_TYPES:
    body = key_body()
    text = "intro line\n" + begin(t) + "\n" + "\n".join(body) + "\n" + end(t) + "\nafter line\n"
    case("private keys", redacts, "full block: " + t, bash(text), gone=body, keep=["intro line\n", "\nafter line\n"])

_t = "RSA PRIVATE" + " KEY"
_body = key_body()
_text = (begin(_t) + "\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC," + pick(HEX, 32).upper() + "\n\n"
         + "\n".join(_body) + "\n" + end(_t) + "\nafter\n")
case("private keys", redacts, "legacy encrypted PEM with headers before the body", bash(_text), gone=_body, keep=["\nafter\n"])
# Without an END line nothing but the reading from BEGIN can find the body.
case("private keys", redacts, "legacy encrypted PEM with headers, END missing",
     bash(_text.split(end(_t))[0].rstrip("\n")), gone=_body)

_b1, _b2 = key_body(), key_body()
_text = (begin(_t) + "\n" + "\n".join(_b1) + "\n" + end(_t) + "\nBETWEEN the two keys\n"
         + begin(_t) + "\n" + "\n".join(_b2) + "\n" + end(_t) + "\nlast\n")
case("private keys", redacts, "two blocks, the text between survives", bash(_text), gone=_b1 + _b2,
     keep=["BETWEEN the two keys", "last\n"])

_body = key_body()
_t = "PRIVATE" + " KEY"
_oneline = begin(_t) + "\\n" + "\\n".join(_body) + "\\n" + end(_t) + "\\n"
_text = ('{"type": "service_account", "private_key": "' + _oneline
         + '", "client_email": "svc@proj.iam.gserviceaccount.com"}\n')
_keep = ['"type": "service_account"', '"client_email": "svc@proj.iam.gserviceaccount.com"']
case("private keys", redacts, "one line with \\n escapes (GCP JSON), Bash", bash(_text), gone=_body, keep=_keep)
case("private keys", redacts, "one line with \\n escapes (GCP JSON), Read", read(_text), gone=_body, keep=_keep)

_body = key_body()
case("private keys", redacts, "END missing (head)", bash("intro\n" + begin(_t) + "\n" + "\n".join(_body)),
     gone=_body, keep=["intro\n"])
_body = key_body()
case("private keys", redacts, "BEGIN missing (tail)", bash("\n".join(_body) + "\n" + end(_t) + "\ndone\n"),
     gone=_body, keep=["done\n"])

_body = key_body()
_lines = [begin(_t)] + _body + [end(_t)]
_text = "".join("%d:%s\n" % (i + 3, l) for i, l in enumerate(_lines)) + "99:next line\n"
case("private keys", redacts, "Grep line-number prefix", grep(_text), gone=_body, keep=["99:next line"])
_text = "".join("certs/key.pem:%d:%s\n" % (i + 3, l) for i, l in enumerate(_lines)) + "other.txt:1:next line\n"
case("private keys", redacts, "Grep path:line prefix", grep(_text), gone=_body, keep=["other.txt:1:next line"])
_text = "3:" + _lines[0] + "\n" + "".join("%d-%s\n" % (i + 4, l) for i, l in enumerate(_lines[1:]))
case("private keys", redacts, "Grep context prefix", grep(_text), gone=_body)
_text = "key: |\n" + "".join("    " + l + "\n" for l in _lines) + "name: app\n"
case("private keys", redacts, "indented inside YAML", read(_text), gone=_body, keep=["name: app\n"])
_text = "intro\r\n" + "\r\n".join(_lines) + "\r\nafter\r\n"
case("private keys", redacts, "CRLF line endings", read(_text), gone=_body, keep=["intro\r\n", "after\r\n"])

# =============================================================================
# 4. URL passwords, query values, Authorization headers

for label, a, b in [
    ("postgres", "DATABASE at postgres://app:", "@db.internal:5432/app?sslmode=require\n"),
    ("redis, empty user", "redis://:", "@cache.internal:6379/0\n"),
    ("mongodb+srv", "mongodb+srv://svc:", "@cluster0.mongodb.net/db?retryWrites=true\n"),
    ("https remote", "origin\thttps://deploy:", "@git.internal/org/repo.git (fetch)\n"),
    ("inside JSON", '{"url":"amqp://worker:', '@mq.internal/vhost","n":1}\n'),
]:
    simple("urls and headers", "URL password: " + label, a, plain(pw(24)), b)
simple("urls and headers", "URL password with percent escapes and punctuation",
       "postgres://app:", plain("p%40" + mixed(8) + "-._~!" + mixed(6)), "@db.internal/app\n")

for q in ("token", "api_key", "sig", "access_token"):
    simple("urls and headers", "query value ?%s=" % q,
           "GET https://api.internal/v1/x?%s=" % q, plain(mixed(32)), "&page=2 200\n")
    simple("urls and headers", "query value &%s=" % q,
           "GET https://api.internal/v1/x?page=2&%s=" % q, plain(mixed(16)), " 200\n")
simple("urls and headers", "percent-encoded SAS signature",
       "https://acct.blob.core.windows.net/c/f?sv=2024&sig=", plain(mixed(20) + "%2F" + mixed(10) + "%3D"), "&se=2027\n")

simple("urls and headers", "Authorization: Bearer", "> Authorization: Bearer ", plain(mixed(40)), "\n> Accept: */*\n")
simple("urls and headers", "Authorization: Basic", "Authorization: Basic ", plain(b64("svc:" + pw(20))), "\n")
simple("urls and headers", "Authorization: token", "Authorization: token ", plain(pick(HEX, 40)), "\n")
simple("urls and headers", "Authorization inside a quoted curl argument",
       '+ curl -H "Authorization: Bearer ', plain(mixed(32)), '" https://api.internal/x\n')
simple("urls and headers", "lower-case header name (HTTP/2 verbose output)",
       "* [HTTP/2] [1] [authorization: Bearer ", plain(mixed(32)), "]\n")

# =============================================================================
# 5. env form

ENV_NAMES = [
    "DB_PASSWORD", "PGPASSWORD", "ADMIN_PASSWD", "GPG_PASSPHRASE", "APP_SECRET", "API_TOKEN", "OPENAI_API_KEY",
    "X_APIKEY", "AWS_ACCESS_KEY", "AWS_SECRET_KEY", "AWS_SECRET_ACCESS_KEY", "SSH_PRIVATE_KEY",
    "DATA_ENCRYPTION_KEY", "JWT_SIGNING_KEY", "RAILS_MASTER_KEY", "SUPABASE_SERVICE_ROLE_KEY", "SECRET_KEY_BASE",
    "GOOGLE_CREDENTIAL", "APP_CREDENTIALS", "REDIS_PASS", "MYSQL_PWD", "SMTP_PW", "AZURE_PAT", "API_KEY_2",
    "AUTH_TOKEN1", "PASSWORD", "TOKEN", "SECRET",
]


def env_names(n):
    values = [pw(n) for _ in ENV_NAMES]
    text = "".join("%s=%s\n" % (k, v) for k, v in zip(ENV_NAMES, values))
    p = bash(text + "PORT=3000\n")
    res = run(p)
    bad, new = check_post(p, res, [])
    out = []
    lines = new.get("stdout", "").split("\n")
    for i, (k, v) in enumerate(zip(ENV_NAMES, values)):
        line = lines[i] if i < len(lines) else ""
        ok = re.fullmatch(re.escape(k + "=") + MARK, line) is not None and v not in res.text
        out += verdict("%s=<%d chars>" % (k, n), [] if ok else bad or ["value not replaced"])
    out += verdict("PORT=3000 stays (%d-char round)" % n, [] if "PORT=3000" in lines else bad or ["lost"])
    return out


case("env form", env_names, 6)
case("env form", env_names, 24)

for label, a, b in [
    ("export", "export DB_PASSWORD=", "\n"),
    ("declare -x with quotes", 'declare -x DB_PASSWORD="', '"\n'),
    ("set -x", "+ DB_PASSWORD=", "\n"),
    ("nested set -x", "++ API_TOKEN=", "\n"),
    ("Grep line prefix", "12:DB_PASSWORD=", "\n"),
    ("Grep path:line prefix", "deploy/.env.prod:12:DB_PASSWORD=", "\n"),
    ("Grep context prefix", "12-DB_PASSWORD=", "\n"),
    ("JSON string (docker inspect, compact)", '"Env":["DB_PASSWORD=', '","PATH=/usr/bin"]\n'),
    ("JSON string (docker inspect, pretty)", '  "Env": [\n    "API_TOKEN=', '",\n    "PATH=/usr/bin"\n  ]\n'),
    ("export with a trailing comment", "export API_TOKEN='", "' # rotate monthly\n"),
    ("last line without newline", "PORT=3000\nDB_PASSWORD=", ""),
    ("followed by CRLF", "DB_PASSWORD=", "\r\nPORT=3000\r\n"),
]:
    simple("env form", label, a, plain(pw(18)), b)

for label, a, b in [
    ("double quotes with spaces", 'DB_PASSWORD="', '"\nPORT=3000\n'),
    ("single quotes with spaces", "DB_PASSWORD='", "'\nPORT=3000\n"),
    ("declare -x with spaces", 'declare -x SECRET="', '"\n'),
    ("export with spaces", 'export APP_PASSPHRASE="', '"\n'),
]:
    _words = [mixed(7), mixed(7), mixed(7)]
    simple("env form", "quoted whole: " + label, a, Sec(" ".join(_words), _words), b)

simple("env form", "plain _KEY with a random value", "STRIPE_WEBHOOK_KEY=", plain(mixed(32)), "\nPORT=3000\n")
simple("env form", "value with punctuation", "DB_PASSWORD=", plain("a1!#%^*+=.,_-/@~?:" + mixed(8)), "\nPORT=3000\n")

# =============================================================================
# 6. code and config form (random values only)

for label, a, b in [
    ('"password": "..."', '{"user": "app", "password": "', '", "port": 5432}\n'),
    ("client_secret: ...", "client_secret: ", "\nname: app\n"),
    ("apiKey = '...'", "apiKey = '", "'\n"),
    ('clientSecret: "..."', 'const cfg = { clientSecret: "', '", retries: 3 };\n'),
    ("indented accessToken:", "auth:\n  accessToken: ", "\n  ttl: 60\n"),
    ("upper case with spaces", 'const API_SECRET = "', '";\n'),
    ("python secret_key", 'secret_key = "', '"\n'),
    ("auth_token:", 'auth_token: "', '"\n'),
]:
    simple("code/config form", label, a, plain(mixed(32)), b)
    simple("code/config form", label + " (Read)", a, plain(mixed(16)), b, tool=read)

# =============================================================================
# 7. Kubernetes Secrets


def k8s_values():
    return {
        "DATABASE_URL": b64("postgres://app:" + pw(16) + "@db/app"),
        "username": b64(pw(6)),
        "config.yaml": b64(mixed(90)),
        "tls.key": b64(mixed(150)),
    }


def k8s_yaml(vals):
    last = json.dumps({"apiVersion": "v1", "data": vals, "kind": "Secret", "metadata": {"name": "app-secrets"}},
                      separators=(",", ":"))
    return ("apiVersion: v1\ndata:\n" + "".join("  %s: %s\n" % kv for kv in vals.items())
            + "kind: Secret\nmetadata:\n  annotations:\n"
            + "    kubectl.kubernetes.io/last-applied-configuration: |\n      " + last + "\n"
            + "  name: app-secrets\n  namespace: prod\ntype: Opaque\n")


def k8s_obj(vals):
    return {"apiVersion": "v1", "data": vals, "kind": "Secret",
            "metadata": {"name": "app-secrets", "namespace": "prod"}, "type": "Opaque"}


_v = k8s_values()
_keep = list(_v) + ["name: app-secrets", "namespace: prod", "type: Opaque", "kind: Secret"]
case("kubernetes", redacts, "YAML with last-applied, data before kind", bash(k8s_yaml(_v)), gone=list(_v.values()), keep=_keep)
_v = k8s_values()
case("kubernetes", redacts, "YAML manifest through Read", read(k8s_yaml(_v)), gone=list(_v.values()), keep=list(_v))
for label, dump in [
    ("JSON pretty", lambda o: json.dumps(o, indent=4)),
    ("JSON compact", lambda o: json.dumps(o, separators=(",", ":"))),
    ("JSON List", lambda o: json.dumps({"apiVersion": "v1", "items": [o], "kind": "List"}, indent=4)),
]:
    _v = k8s_values()
    case("kubernetes", redacts, label, bash(dump(k8s_obj(_v)) + "\n"), gone=list(_v.values()),
         keep=list(_v) + ["app-secrets", "Opaque"])
_v = k8s_values()
_o = k8s_obj(_v)
_o["metadata"]["annotations"] = {
    "kubectl.kubernetes.io/last-applied-configuration": json.dumps(k8s_obj(_v), separators=(",", ":")) + "\n"}
case("kubernetes", redacts, "JSON with last-applied (escaped string)", bash(json.dumps(_o, indent=2)),
     gone=list(_v.values()), keep=["DATABASE_URL", "app-secrets"])

# =============================================================================
# 8. structure: only the text changes


def structural():
    s = ctl()
    odd = "tiếng Việt ✓ 😀\ttab\r\nform\x0cfeed\x0bvt\u2028sep \\n literal \"q\" "
    text, rx, gone = tpl(odd, s, " " + odd + "\n")
    extra = {"returnCodeInterpretation": None, "futureField": {"a": [1, 2.5, None, True, False], "s": "x y"},
             "backgroundTaskId": "bash_1"}
    out = []
    out += redacts("unknown extra fields and odd characters survive", bash(text, **extra), gone=gone, exact={"stdout": rx})
    p = read(text)
    p["tool_response"]["file"]["futureKey"] = [1, {"k": False}]
    p["tool_response"]["futureTop"] = True
    out += redacts("Read: unknown extra fields survive", p, gone=gone, exact={"file.content": rx})
    p = grep(text)
    p["tool_response"].update(filenames=["a.txt", "b/c.txt"], numFiles=2, appliedLimit=250)
    out += redacts("Grep: other fields survive", p, gone=gone, exact={"content": rx})
    t2, r2, g2 = tpl("a\x00b ", s, "\x00tail")
    out += redacts("NUL characters do not truncate", bash(t2), gone=g2, exact={"stdout": r2})
    t3, r3, g3 = tpl("v ", s, "\ncut \ud83d")
    out += redacts("lone surrogate (truncated emoji) still redacted", bash(t3), gone=g3,
                   exact={"stdout": r3})
    p = payload("Bash", {"command": "./x"}, "plain " + s.text + " string")
    out += redacts("tool_response as a plain string", p, gone=s.cores,
                   exact={"": "plain " + s.regex() + " string"})
    return out


case("structure", structural)


def fixed_context():
    a = run(bash("v " + token("github-ghp").text))
    b = run(read(DBPW + pw(20) + "\nAWS " + token("aws-akia").text))
    name = "additionalContext is one fixed text"
    try:
        x, y = (json.loads(r.out)["hookSpecificOutput"]["additionalContext"] for r in (a, b))
    except (ValueError, KeyError, TypeError):
        return verdict(name, ["no additionalContext to compare"])
    return verdict(name, [] if x == y else ["differs between calls"])


case("structure", fixed_context)

# =============================================================================
# 9. must NOT redact: zero bytes alone, and untouched next to a real secret

h = lambda n: pick(HEX, n)
CERT = lambda t: begin(t) + "\n" + "\n".join(key_body()) + "\n" + end(t)
url = lambda scheme, rest: scheme + "://" + rest

NEGATIVES = [
    "API_KEY=$API_KEY", "API_KEY=${API_KEY}", 'API_KEY="$API_KEY"', 'export TOKEN="${TOKEN:-}"',
    "TOKEN=$(gh auth token)", "API_KEY=op://Dev/app/KEY", "API_KEY=<your-key>", "PASSWORD=", "PASSWORD=true",
    "MAX_TOKENS=4096", "TOKEN_TTL=3600", "SECRET_NAME=cme-api-secrets", "secretName: cme-api-secrets",
    "process.env.API_KEY", 'os.environ["API_KEY"]', 'api_key = os.environ["API_KEY"]', 'API_KEY=os.getenv("X")',
    "const apiKey = process.env.OPENAI_API_KEY_V2;", "apiKey: process.env.API_KEY,",
    "password: string", "password: z.string().min(8)", 'const token = "test-token-for-login"',
    '"nextPageToken": "' + mixed(40) + '"', "nextPageToken: " + mixed(40), '"next_page_token": "' + mixed(40) + '"',
    "next_page_token: " + mixed(40), "https://api.internal/x?next_page_token=" + mixed(40),
    "PWD=/Users/dev/Projects/app2", "OLDPWD=/Users/dev/Projects/v2/api1", "SSH_ASKPASS=/usr/libexec/ssh-askpass",
    "GIT_ASKPASS=/usr/local/bin/askpass",
    "CACHE_KEY=user:profile:v2", "SORT_KEY=created_at_desc", "IDEMPOTENCY_KEY=order-2026-01-02-retry",
    "commit " + h(40), "GITHUB_SHA=" + h(40), "HEAD is now at " + h(7) + " fix: token refresh",
    "image: ghcr.io/org/app@sha256:" + h(64), '"digest": "sha256:' + h(64) + '"',
    '"id": "' + uuid() + '"', "request_id: " + uuid(),
    '      "integrity": "sha512-' + pick(B64, 86) + '==",',
    "golang.org/x/net v0.17.0 h1:" + pick(B64, 43) + "=",
    "golang.org/x/net v0.17.0/go.mod h1:" + pick(B64, 43) + "=",
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI" + pick(B64, 43) + " dev@host",
    "ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABAQ" + pick(B64, 340) + " dev@host",
    CERT("CERTIFICATE"), CERT("PUBLIC KEY"), CERT("RSA PUBLIC KEY"),
    url("postgres", "postgres:postgres@localhost:5432/db"), url("mysql", "root:root@127.0.0.1:3306/app"),
    url("postgres", "app:app@db:5432/app"), url("amqp", "guest:guest@localhost:5672/"),
    url("postgres", "user:password@localhost/db"), url("redis", "default:changeme@localhost:6379"),
    url("mongodb", "svc:admin@localhost/x"), url("postgres", "svc:secret@localhost/x"),
    url("postgres", "svc:test@localhost/x"), url("postgres", "svc:example@localhost/x"),
    url("postgres", "svc:root@localhost/x"), url("https", "dev@github.com/org/repo.git"),
    "AK" + "IA" + "IOSFODNN7EXAMPLE",
    "API_KEY=[REDACTED:env-secret]", url("postgres", "u:[REDACTED:url-password]@host/db"),
    "Authorization: Bearer [REDACTED:bearer-token]", '"password": "[REDACTED:assigned]"',
    "Authorization: Bearer abc123", "Authorization: Bearer $TOKEN", "Authorization: Bearer ${API_TOKEN}",
    "Authorization: Bearer <token>", "https://api.internal/x?token=short12345",
    # words that merely contain a token prefix
    "git checkout feature/risk-assessment-dashboard-refactor-for-mobile-clients",
    "kubectl logs task-runner-configuration-controller-deployment-7d9f",
    "npm_config_userconfig_for_the_current_project=/Users/dev/.npm-global",
    "npm_package_dependencies_react_native_async_storage=1.2.3",
    "GCP_REGION=ASIAPACIFICSOUTHEAST1",
    # test logs
    "PASS: TestLogin500RetriesTwiceThenFails",
    "--- PASS: TestV2OrgOwnerCanTransfer/case_2a_ok (0.01s)",
    # resource names under a secret name
    "STAGING_SECRET=acme-staging-secrets", "SECRET=acme/stg-api-secrets",
    "POSTGRES_" + PWWORD + "=app_local_pass",
    # values the shell builds
    "S3_SECRET_ACCESS_KEY=" + "A1bc$(printf %s x)", "SEPAY_API_KEY=" + "local-key-$(openssl rand -hex 8)",
    DBPW + '"ab${SUFFIX}cd"',
    # fixtures, env form
    "GITHUB_TOKEN=" + "fake-1", "CLOUDFLARE_API_TOKEN=" + "token-2",
    "GOOGLE_OAUTH_ACCESS_TOKEN=" + "dummy-access-1a2b", "API_TOKEN=" + "[ACCOUNT-TOKEN]",
    "DB_SU_PW=" + "FAKEpostgresSUPERpw2026", "PG_PW=" + "notARealSentinelPw0000",
    # fixtures, code form
    'APIKey: "' + "fake-acme-api-key-1a2" + '"', 'token: "' + "dummy-secret-9f8e" + '"',
    'secret = "' + "test-shared-secret-01ab" + '"',
    # code
    "SecretAccessKey: " + "cfg.S3SecretAccessKeyV2,", PWWORD.lower() + ": " + "opts.Db2PasswordOverride",
    # URL templates and short development passwords
    url("postgres", "%s:%s@%s/db"), url("postgres", "user_app:%v@host/db"),
    url("postgres", "{user}:{db_password}@host/db"), url("postgres", "u:p@localhost/db"),
    url("postgres", "app:dev@db/app"), url("postgres", "app:app_dev_password@db/app"),
    # a presigned URL's credential is a key id and a scope, not the secret
    "https://s3.amazonaws.com/b/o?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Credential=" + "AK" + "IA"
    + pick(UPNUM, 9) + "EXAMPLE" + "%2F20261229%2Fus-east-1%2Fs3%2Faws4_request&X-Amz-Date=20261229T000000Z",
    # a ConfigMap is not a Secret
    "apiVersion: v1\ndata:\n  LOG_LEVEL: info\n  checksum: " + b64(mixed(24)) + "\nkind: ConfigMap",
]


def negative(text):
    label = text.replace("\n", "\\n")[:70]
    out = silent("untouched: " + label, bash(text + "\n"))
    s = ctl()
    full, rx, gone = tpl(text, "\nv ", s, "\n")
    out += redacts("survives next to a secret: " + label, bash(full), gone=gone, exact={"stdout": rx})
    return out


for text in NEGATIVES:
    case("must not redact", negative, text)


def negative_tools():
    block = "\n".join(t for t in NEGATIVES if "ConfigMap" not in t)
    s = ctl()
    full, rx, gone = tpl(block, "\nv ", s, "\n")
    out = silent("all of them at once: Read", read(block))
    out += redacts("all of them at once: Read with a control", read(full), gone=gone, exact={"file.content": rx})
    out += silent("all of them at once: Grep", grep(block))
    out += silent("all of them at once: stderr", bash("", block))
    out += silent("all of them at once: failure event", failure("Exit code 1\n" + block))
    out += silent("empty output", bash("", ""))
    return out


case("must not redact", negative_tools)


def binary_reads():
    s = ctl()
    blob = "iVBORw0KGgo " + s.text + " AAAA"
    out = []
    img = {"type": "image", "file": {"base64": blob, "type": "image/png", "originalSize": 99,
                                     "dimensions": {"originalWidth": 1, "originalHeight": 1}}}
    pdf = {"type": "pdf", "file": {"filePath": "/x/a.pdf", "base64": blob, "originalSize": 99}}
    same = {"type": "file_unchanged", "file": {"filePath": "/x/a.txt"}}
    for label, resp in (("image", img), ("pdf", pdf), ("file_unchanged", same)):
        out += silent("Read type %s is left alone" % label, payload("Read", {"file_path": "/x/a"}, resp))
    names = {"mode": "files_with_matches", "filenames": ["a.env", "b.txt"], "numFiles": 2}
    out += silent("Grep files_with_matches", payload("Grep", {"pattern": "TOKEN"}, names))
    out += redacts("control: the same bytes as a text Read", read(blob), gone=s.cores)
    return out


case("must not redact", binary_reads)

# =============================================================================
# 9b. must STILL redact: close to the exemptions above

BASE36 = LOWER + DIGIT
BASE32 = UPPER + "234567"
B64URL32 = ALNUM + "-_"
STILL = "must still redact"


def draw(alphabet, n, r=None):
    """A random value that is sure to hold both a letter and a digit."""
    while True:
        v = pick(alphabet, n, r)
        if any(c.isdigit() for c in v) and any(c.isalpha() for c in v):
            return v


for _name, _lead, _value in (
    ("env, hyphen-joined words without a marker", DBPW, "correct-horse-battery"),
    ("env, short password without a marker", "ADMIN_" + PWWORD + "=", "Hunter2" * 2),
    ("env, 16 base32", "JWT_SECRET=", draw(BASE32, 16)),
    ("env, 32 base36", "API_TOKEN=", draw(BASE36, 32)),
    ("env, 32 hex", "API_TOKEN=", draw(HEX, 32)),
    ("env, 20 base36", "API_KEY=", draw(BASE36, 20)),
):
    simple(STILL, _name, _lead, plain(_value), "\n")

for _name, _lead, _value in (
    ("code, 20 base36 with one digit", PWWORD.lower() + ': "', pick(LOWER, 10) + pick(DIGIT, 1) + pick(LOWER, 9)),
    ("code, 32 base32", 'secret: "', draw(BASE32, 32)),
    ("code, 40 hex", 'token = "', draw(HEX, 40)),
    ("code, 43 base64url", 'apiKey: "', pick(ALNUM, 14) + "-" + pick(ALNUM, 13) + "_" + pick(ALNUM, 14)),
):
    simple(STILL, _name, _lead, plain(_value), '"\n')

simple(STILL, "URL, short password on a real host", "postgres://app:", plain("hunter" + "22"), "@db.internal/x\n")
simple(STILL, "URL, 24 characters with %2F", "postgres://app:",
       plain(pick(ALNUM, 10) + "%2F" + pick(ALNUM, 11)), "@db.internal/x\n")

for _name, _value in (("random then -test", draw(ALNUM, 32) + "-test"), ("test- then random", "test-" + draw(ALNUM, 32))):
    simple(STILL, "env, " + _name, "API_TOKEN=", plain(_value), "\n")
    simple(STILL, "code, " + _name, '"token": "', plain(_value), '"\n')

# =============================================================================
# 10. approval windows


def mk(dirname, files):
    d = os.path.join(ROOT, "w", dirname)
    os.makedirs(d, exist_ok=True)
    s = ctl()
    body = DBPW + pw(22) + "\nAPI_TOKEN=" + s.text + "\nPORT=3000\n"
    SENTINELS.extend(s.cores)
    for f in files:
        with open(os.path.join(d, f), "w") as fh:
            fh.write(body)
    return d, body, s.cores


def grant(home, path):
    env = hook_env(home)
    c = subprocess.run(
        ["/bin/bash", "-c", 'source "$1/lib/grants.sh"; grant_open "$2" 60 unlock s1', "g", SCRIPTS, path],
        env=env, capture_output=True)
    if c.returncode != 0:
        raise RuntimeError("grant_open failed: %d" % c.returncode)


def windows():
    home = os.path.join(ROOT, "home-grant")
    os.makedirs(home)
    d, body, gone = mk("a", [".env", ".env.local", ".env.example", "notes.txt"])
    other, obody, ogone = mk("b", [".env"])
    both, bbody, bgone = mk("c", [".env", ".env.local"])
    old, xbody, xgone = mk("d", [".env"])
    junk, jbody, jgone = mk("e", [".env"])
    envf = os.path.join(d, ".env")
    grant(home, envf)
    grant(home, os.path.join(both, ".env"))
    grant(home, os.path.join(both, ".env.local"))
    grant(home, os.path.join(old, ".env"))
    grant(home, os.path.join(junk, ".env"))

    gdir = os.path.join(home, ".local", "state", "opgate", "grants")
    for name in os.listdir(gdir):
        fp = os.path.join(gdir, name)
        with open(fp) as fh:
            f = fh.read().rstrip("\n").split("\t")
        if f[4] == os.path.join(old, ".env"):
            f[1] = str(int(time.time()) - 5)
        elif f[4] == os.path.join(junk, ".env"):
            f = ["v1", "not-a-number"] + f[2:]
        with open(fp, "w") as fh:
            fh.write("\t".join(f) + "\n")
    link = os.path.join(ROOT, "w", "link-to-a")
    os.symlink(d, link)

    def sh(cmd, text=body, cwd=d):
        return bash(text, command=cmd, cwd=cwd)

    out = []
    top, _, _ = mk("f", ["notes.txt"])
    _, sbody, sgone = mk(os.path.join("f", "sub"), [".env"])
    grant(home, os.path.join(top, "sub", ".env"))

    exempt = [
        ("Read of the granted .env", read(body, envf, cwd=d)),
        ("Read through a symlinked directory", read(body, os.path.join(link, ".env"), cwd=link)),
        ("cat .env", sh("cat .env")),
        ("cat ./.env", sh("cat ./.env")),
        ("cat <absolute path>", sh("cat " + envf, cwd=PROJ)),
        ("head .env | sort", sh("head -n 20 .env | sort")),
        ("Grep of the granted .env", grep(body, envf, cwd=d)),
        ("two files, both granted", sh("cat .env .env.local", bbody, both)),
    ]
    for label, p in exempt:
        out += silent("window open: " + label, p, home)
        cg = bgone if p["cwd"] == both else gone
        out += redacts("control, no window: " + label, p, gone=cg, home=NOGRANT)

    for label, p, g in (
        ("cd sub && cat .env", sh("cd sub && cat .env", sbody, top), sgone),
        ("cat .env | sort | head", sh("cat .env | sort | head"), gone),
    ):
        out += silent("window open: " + label, p, home)
        out += redacts("control, no window: " + label, p, gone=g, home=NOGRANT)

    covered_not = [
        ("window for another file: Read", read(obody, os.path.join(other, ".env"), cwd=other), ogone),
        ("window for another file: cat .env", sh("cat .env", obody, other), ogone),
        ("expired window: Read", read(xbody, os.path.join(old, ".env"), cwd=old), xgone),
        ("expired window: cat", sh("cat .env", xbody, old), xgone),
        ("unparsable grant record", read(jbody, os.path.join(junk, ".env"), cwd=junk), jgone),
        ("Read of a non-secret file", read(body, os.path.join(d, "notes.txt"), cwd=d), gone),
        ("env (no file read)", sh("env"), gone),
        ("./deploy.sh (no file read)", sh("./deploy.sh"), gone),
        ("cat notes.txt", sh("cat notes.txt"), gone),
        ("cat .env.example", sh("cat .env.example"), gone),
        ("cat .env .env.local, one not granted", sh("cat .env .env.local"), gone),
        ("Grep over the directory", grep(body, d, cwd=d), gone),
        ("env | grep, plus a test -f .env", sh("env | grep TOKEN; test -f .env"), gone),
        ("cat .env; env", sh("cat .env; env"), gone),
        ("cat .env && ./deploy.sh", sh("cat .env && ./deploy.sh"), gone),
    ]
    for label, p, g in covered_not:
        out += redacts("window open but not covering: " + label, p, gone=g, home=home)
    return out


case("approval windows", windows)

# =============================================================================
# 11. PostToolUseFailure


def check_failure(name, error, gone, kinds_from=None):
    res = run(failure(error))
    bad = []
    if res.rc != 0:
        bad.append("rc=%s" % res.rc)
    if not res.out:
        return verdict(name, bad + ["printed nothing"])
    obj, err = parse_one(res)
    if err:
        return verdict(name, bad + [err])
    msg = obj.get("systemMessage")
    hso = obj.get("hookSpecificOutput")
    if not isinstance(msg, str) or "rotat" not in msg.lower():
        bad.append("systemMessage missing or does not say to rotate")
    if not isinstance(hso, dict) or hso.get("hookEventName") != "PostToolUseFailure":
        bad.append("hookSpecificOutput.hookEventName is not PostToolUseFailure")
    elif not isinstance(hso.get("additionalContext"), str) or not hso["additionalContext"].strip():
        bad.append("no additionalContext")
    if isinstance(hso, dict) and "updatedToolOutput" in hso:
        bad.append("updatedToolOutput cannot be used on a failure")
    if leaked(res, gone):
        bad.append("output repeats the value")
    if kinds_from and isinstance(msg, str):
        # "which kinds": the names used in the replacement markers for the same text.
        twin = run(bash(kinds_from))
        kinds = sorted(set(re.findall(r"\[REDACTED:([^\]\n]+)\]", twin.text)))
        missing = [k for k in kinds if k not in msg]
        if not kinds:
            bad.append("no kinds to compare")
        elif missing:
            bad.append("systemMessage does not name kind(s) %s" % ",".join(missing))
    return verdict(name, bad)


def failures():
    out = []
    s, a, v = ctl(), token("aws-akia"), pw(20)
    body = "API_TOKEN=" + v + "\nPORT=3000"
    out += check_failure("env form in the error", "Exit code 3\n" + body, [v], kinds_from=body)
    body = "got " + s.text + " and " + a.text
    out += check_failure("two token kinds", "Exit code 1\n" + body, s.cores + a.cores, kinds_from=body)
    k = key_body()
    t = "PRIVATE" + " KEY"
    out += check_failure("private key in the error", "Exit code 1\n" + begin(t) + "\n" + "\n".join(k), k)
    out += check_failure("URL password in the error",
                         "Exit code 2\ncould not connect to postgres://app:" + v + "@db.internal/x", [v])
    for err in ("Exit code 1\nnpm ERR! missing script: build", "Exit code 128\nfatal: not a git repository",
                "Exit code 3\nPORT=3000", ""):
        out += silent("failure without a secret: %r" % err[:30], failure(err))
    return out


case("PostToolUseFailure", failures)

# =============================================================================
# 12. robustness


def robustness():
    s = ctl()
    SENTINELS.extend(s.cores)
    good = json.dumps(bash("v " + s.text)).encode()
    out = []
    bad_inputs = [
        ("invalid JSON", good[:-3]),
        ("not JSON at all", b"v " + s.text.encode()),
        ("empty stdin", b""),
        ("a JSON array", json.dumps([s.text]).encode()),
        ("missing tool_response", json.dumps(payload("Bash", {"command": "echo " + s.text})).encode()),
        ("tool_response null", json.dumps(dict(payload("Bash", {"command": "x " + s.text}), tool_response=None)).encode()),
    ]
    for label, raw in bad_inputs:
        res = run(None, raw=raw)
        bad = []
        if res.rc != 0:
            bad.append("rc=%s" % res.rc)
        if leaked(res, s.cores):
            bad.append("payload content on stdout/stderr")
        if res.out:
            obj, err = parse_one(res)
            if err or "updatedToolOutput" in json.dumps(obj):
                bad.append("printed something other than nothing / a plain notice")
        out += verdict(label + ": exit 0, no content", bad)
    out += redacts("control: the well-formed version of that payload", json.loads(good), gone=s.cores)
    return out


case("robustness", robustness)

# =============================================================================
# 12b. review findings: what reached the model, and what was damaged
#
# Own generator, so that these cases leave the values of the sections above alone.

REV = random.Random(SEED + 100)
GAP = "review: must redact"
KEPT = "review: must come back unchanged"
TAIL = "review: keeps what follows"
GUARD = "review: guards for the fix"
FIELD_OF = {bash: "stdout", read: "file.content", grep: "content"}


def rv(n=24):
    """A value no name or shape of its own gives away: only its context can."""
    return mixed(n, REV)


def filled(section, name, template, *values, tool=bash):
    """template holds @0, @1 ... where the values go; only they may be replaced."""
    parts = re.split(r"@(\d)", template)
    text, rx, gone = tpl(*[plain(values[int(p)]) if i % 2 else p for i, p in enumerate(parts)])
    case(section, redacts, name, tool(text), gone=gone, exact={FIELD_OF[tool]: rx})


# -- Kubernetes: a } inside a string does not end the map

_inner = rv(20)
_cfg = json.dumps(json.dumps({"k": _inner}, separators=(",", ":")))[1:-1]  # {\"k\":\"...\"}
for _label, _a, _b, _c in (
    ("compact", '{"apiVersion":"v1","kind":"Secret","stringData":{"config.json":"', '","note":"', '"}}\n'),
    ("pretty, kind last", '{\n    "apiVersion": "v1",\n    "stringData": {\n        "config.json": "',
     '",\n        "note": "', '"\n    },\n    "kind": "Secret"\n}\n'),
):
    simple(GAP, "Secret JSON, a } in an earlier JSON string, " + _label, _a, Sec(_cfg, [_inner]), _b, plain(rv()), _c)
_x, _y = rv(10), rv(10)
simple(GAP, "Secret JSON, a } inside an earlier password", '{"kind":"Secret","stringData":{"first":"',
       Sec(_x + "}" + _y, [_x, _y]), '","note":"', plain(rv()), '"}}\n')
_x, _y = rv(10), rv(10)
simple(GAP, "Secret flow map, a } inside an earlier quoted value", 'kind: Secret\ndata: {a: "',
       Sec(_x + "}" + _y, [_x, _y]), '", note: ', plain(rv()), "}\n")

# -- Kubernetes: YAML flow maps

for _label, _a, _b in (
    ("unquoted", "kind: Secret\ndata: {note: ", "}\n"),
    ("single-quoted", "kind: Secret\ndata: {'note': '", "'}\n"),
    ("stringData, kind after", "apiVersion: v1\nstringData: {note: ", "}\nkind: Secret\n"),
):
    simple(GAP, "Secret flow map, " + _label, _a, plain(rv()), _b)
    simple(GAP, "Secret flow map (Read), " + _label, _a, plain(rv()), _b, tool=read)
simple(GAP, "Secret flow map, quoted pair then unquoted pair", 'kind: Secret\ndata: {"a": "', plain(rv()),
       '", note: ', plain(rv()), "}\n")

# -- Kubernetes: a comment at column 0 does not end the block

simple(GAP, "Secret YAML, comment at column 0 before the keys",
       "apiVersion: v1\ndata:\n# rotated by ops\n  note: ", plain(rv()), "\nkind: Secret\nmetadata:\n  name: s\n")
simple(GAP, "Secret YAML, comment at column 0 between the keys", "kind: Secret\nstringData:\n  first: ",
       plain(rv()), "\n# second below\n  note: ", plain(rv()), "\n")

# -- Kubernetes: SecretList items carry no kind of their own

filled(GAP, "SecretList JSON compact, kind last",
       '{"apiVersion":"v1","items":[{"apiVersion":"v1","data":{"note":"@0"},"metadata":{"name":"s"}}],'
       '"kind":"SecretList"}\n', rv())
filled(GAP, "SecretList JSON compact, kind first",
       '{"kind":"SecretList","items":[{"data":{"note":"@0"}},{"data":{"note":"@1"}}]}\n', rv(), rv())
filled(GAP, "SecretList JSON pretty", json.dumps(
    {"apiVersion": "v1", "items": [{"data": {"note": "@0"}, "metadata": {"name": "s"}}], "kind": "SecretList"},
    indent=4) + "\n", rv())
filled(GAP, "SecretList YAML",
       "apiVersion: v1\nitems:\n- data:\n    note: @0\n  metadata:\n    name: s\nkind: SecretList\n", rv())

# -- values

for _label, _before, _after in (("on its own line", "", "\n"),
                                ("in an env dump", "PATH=/usr/bin\n", "\nHOME=/Users/dev\n")):
    _v = rv()
    _rx = re.escape(_before + "AUTH_TOKEN=") + "(?:Bearer )?" + MARK + re.escape(_after)
    case(GAP, redacts, "AUTH_TOKEN=Bearer <value>, " + _label, bash(_before + "AUTH_TOKEN=Bearer " + _v + _after),
         gone=[_v], exact={"stdout": _rx})

_words = [rv(7) for _ in range(4)]
for _what, _phrase, _cores in (
    ("plain words", "my super secret pass", ["my super secret pass", "super secret pass"]),
    ("random words", " ".join(_words), _words),
):
    for _label, _before, _after in (
        ("NAME=value on both sides", "PORT=3000\n", "\nHOME=/Users/dev\n"),
        ("NAME=value on the next line only", "", "\nPORT=3000\n"),
        ("NAME=value on the line before only", "PORT=3000\n", "\n"),
    ):
        simple(GAP, "env dump, value with spaces (%s), %s" % (_what, _label), _before + DBPW,
               Sec(_phrase, _cores), _after)
simple(GAP, "env dump through Read, value with spaces", "PORT=3000\n" + DBPW,
       Sec("my super secret pass", ["my super secret pass", "super secret pass"]), "\nHOME=/Users/dev\n", tool=read)

# A $, % or < at the start does not make a value a reference or a placeholder.
_bcrypt = "$2b$" + "12$"
for _label, _lead, _value in (
    ("$ value that is not a variable name", DBPW, Sec("$tr0ng" + "P@" + rv(10))),
    ("bcrypt salt", "ADMIN_" + PWWORD + "=", Sec(_bcrypt + pick(ALNUM, 22, REV), None, "")),
    ("bcrypt hash under _PASSWORD_HASH", "ADMIN_" + PWWORD + "_HASH=", Sec(_bcrypt + pick(ALNUM, 53, REV))),
    ("value that starts with %s", DBPW, Sec("%sTr0ng" + "P@" + rv(8))),
    ("value that starts with < and never closes it", DBPW, Sec("<S3cr3t" + "P@" + rv(8))),
):
    if _value.text.startswith(_bcrypt):
        # The algorithm prefix is public and may stay in front of the marker.
        _value = Sec(_value.text, [_value.text[len(_bcrypt):]], _bcrypt)
    simple(GAP, _label, _lead, _value, "\nPORT=3000\n")
simple(GAP, "single-quoted $ value", "export " + DBPW + "'", Sec("$tr0ng" + "P@" + rv(10)), "'\n")

_t = rv(12)
simple(GAP, "URL password that starts with $ and holds @", "https://user:", Sec("$tr0ng" + "P@" + _t, ["$tr0ng", _t]),
       "@db.internal/app\n")
_x, _y = rv(10), rv(12)
simple(GAP, "URL password that holds @", "postgres://app:", Sec(_x + "@" + _y, [_x, _y]), "@db.internal/x\n")

# -- JSON escaping

for _label, _v in (("short", "My" + "Pass" + pick(DIGIT, 2, REV)), ("random", rv())):
    filled(GAP, "escaped quotes around an assignment in a JSON string, " + _label,
           '{"env": "' + DBPW + '\\"@0\\""}\n', _v)
for _label, _x, _y in (("long head", rv(20), rv(14)), ("short head", rv(6), rv(30))):
    simple(GAP, "JSON value with an escaped slash, " + _label, '{"api_secret": "',
           Sec(_x + "\\/" + _y + "==", [_x, _y]), '"}\n')
    simple(GAP, "JSON value with an escaped slash (Read), " + _label, '{"api_secret": "',
           Sec(_x + "\\/" + _y + "==", [_x, _y]), '"}\n', tool=read)

# -- private keys behind a line prefix, and the tail of an escaped one

_kt = "PRIVATE" + " KEY"
for _label, _tool, _fmt in (
    ("git diff, removed lines", bash, lambda i, line: "-" + line),
    ("git diff, added lines", bash, lambda i, line: "+" + line),
    ("cat -n", bash, lambda i, line: "%6d\t%s" % (i, line)),
    ("Grep path with a space", grep, lambda i, line: "/Users/x/My App/k.pem:%d:%s" % (i + 1, line)),
):
    for _part, _cut in (("whole block", slice(None)), ("END missing", slice(0, -1)), ("BEGIN missing", slice(1, None))):
        _body = key_body(REV)
        _lines = ([begin(_kt)] + _body + [end(_kt)])[_cut]
        _text = "".join(_fmt(i + 1, line) + "\n" for i, line in enumerate(_lines)) + "next line\n"
        case(GAP, redacts, "key, %s: %s" % (_label, _part), _tool(_text), gone=_body, keep=["next line"])

_mail = '"client_email": "svc@proj.iam.gserviceaccount.com"'
for _label, _head in (("output starts inside the key", ""), ("from the opening quote", '{"private_key_tail": "')):
    for _tool in (bash, read):
        _body = key_body(REV)
        _text = _head + "\\r\\n".join(_body + [end(_kt)]) + "\\r\\n\", " + _mail + "}\n"
        case(GAP, redacts, "tail of a key with literal \\r\\n, %s, %s" % (_label, _tool.__name__), _tool(_text),
             gone=_body, keep=[_mail])

# -- must come back byte-identical: alone, and next to a secret
#
# Deliberately not part of NEGATIVES: negative_tools() joins those into one block,
# which would make neighbours of these lines and so an env dump of them.

SHELL_REFS = [
    "TOKEN=$OTHER_TOKEN", "TOKEN=${X}", "TOKEN=$1", PWWORD + "=%s", url("postgres", "%s:%s@host"),
    PWWORD + "=<your password>",
]
for _text in SHELL_REFS + [
    "if (TOKEN===undefined) return;",
    "if (DB_PASSWORD==false)",
    "assert API_KEY==expected",
    PWWORD + "=read_password()",
    "const " + PWWORD + "=getPassword();",
    "foo(AUTH_TOKEN=get_token())",
    "foo(AUTH_TOKEN=get_token(ctx, x))",
    "SECRET=load_secret()",
    "PASS=TestLogin500",
    "PASS=100/100",
    DBPW + "******,port=1234",
    "export " + DBPW + "changeme; npm test",
    DBPW + "changeme npm run dev",
    "Authorization: Bearer example-placeholder-value",
    "https://example.invalid/?token=example-placeholder-value",
    "s" + "k-icon_arrow_right_large",
    "s" + "k-button-primary-v2",
    "s" + "k-button-primary-active-v2",  # long enough to reach the api-key pattern
    # A whole value of the form $name is a variable, however random the name looks.
    DBPW + "$tr0ng" + "pass",
    DBPW + "$k" + pick(LOWER + DIGIT, 11, REV),
]:
    case(KEPT, negative, _text)


def in_env_dump(text):
    return silent("untouched inside an env dump: " + text, bash("PORT=3000\n" + text + "\nHOME=/Users/dev\n"))


for _text in SHELL_REFS:
    case(KEPT, in_env_dump, _text)

simple(KEPT, "the bare name PASS with a random value still goes", "PASS=", plain(rv()), "\n")


def placeholder_at_end():
    text = "kind: Secret\nstringData:\n  description: placeholder   "
    name = "a Secret placeholder with trailing spaces and no final newline"
    out = silent("untouched: " + name, bash(text))
    out += silent("untouched (Read): " + name, read(text))
    s = ctl()
    full, rx, gone = tpl(text, "\nv ", s, "\n")
    out += redacts("survives next to a secret: " + name, bash(full), gone=gone, exact={"stdout": rx})
    return out


case(KEPT, placeholder_at_end)

# -- a ConfigMap beside a Secret in one List keeps its data


def _item(kind, key, value, data_first):
    if not data_first:
        return {"kind": kind, "data": {key: value}}
    return {"apiVersion": "v1", "data": {key: value}, "kind": kind, "metadata": {"name": "x"}}


for _order, _data_first in (("kind before data", False), ("data before kind", True)):
    _sec, _cm = _item("Secret", "note", "@0", _data_first), _item("ConfigMap", "title", "Welcome", _data_first)
    for _label, _items in (("Secret first", [_sec, _cm]), ("ConfigMap first", [_cm, _sec])):
        for _style, _kw in (("compact", {"separators": (",", ":")}), ("pretty", {"indent": 4})):
            filled(KEPT, "List JSON %s, %s, %s: the ConfigMap stays" % (_style, _order, _label),
                   json.dumps({"items": _items}, **_kw) + "\n", rv())

_LSEC = "- apiVersion: v1\n  data:\n    note: @0\n  kind: Secret\n  metadata:\n    name: s\n"
_LCM = "- apiVersion: v1\n  data:\n    title: Welcome\n  kind: ConfigMap\n  metadata:\n    name: c\n"
_LHEAD = "apiVersion: v1\nitems:\n"
_LFOOT = 'kind: List\nmetadata:\n  resourceVersion: ""\n'
_LCUT = "- apiVersion: v1\n  data:\n    note: @1"
filled(KEPT, "List YAML, Secret first: the ConfigMap stays", _LHEAD + _LSEC + _LCM + _LFOOT, rv())
filled(KEPT, "List YAML, ConfigMap first: the ConfigMap stays", _LHEAD + _LCM + _LSEC + _LFOOT, rv())
filled(KEPT, "List YAML, ConfigMap, Secret, cut-off item: only the ConfigMap stays", _LHEAD + _LCM + _LSEC + _LCUT,
       rv(), rv())
filled(GUARD, "List YAML, the last item cut off before its kind is redacted", _LHEAD + _LSEC + _LCUT, rv(), rv())
filled(GUARD, "List JSON, the last item cut off before its kind is redacted",
       '{"apiVersion":"v1","items":[{"apiVersion":"v1","data":{"note":"@0"},"kind":"Secret"},'
       '{"apiVersion":"v1","data":{"note":"@1"}', rv(), rv())

# A nested `kind` is not the object's kind.
filled(GUARD, "Secret YAML owned by a ConfigMap, owner after data",
       "apiVersion: v1\ndata:\n  note: @0\nkind: Secret\nmetadata:\n  name: s\n  ownerReferences:\n"
       "  - apiVersion: v1\n    kind: ConfigMap\n    name: owner\n", rv())
filled(GUARD, "Secret YAML owned by a ConfigMap, owner before data",
       "apiVersion: v1\nkind: Secret\nmetadata:\n  ownerReferences:\n  - kind: ConfigMap\n    name: owner\n"
       "data:\n  note: @0\n", rv())
filled(GUARD, "Secret JSON owned by a ConfigMap, owner before data",
       '{"apiVersion":"v1","kind":"Secret","metadata":{"ownerReferences":[{"kind":"ConfigMap"}]},'
       '"data":{"note":"@0"}}\n', rv())
filled(GUARD, "Secret JSON owned by a ConfigMap, owner after data",
       '{"apiVersion":"v1","data":{"note":"@0"},"kind":"Secret","metadata":{"ownerReferences":'
       '[{"kind":"ConfigMap","name":"owner"}]}}\n', rv())
for _label, _a, _b in (
    ("YAML", "kind: Secret\nstringData:\n  kind: ConfigMap\n  note: ", "\n"),
    ("JSON", '{"kind":"Secret","stringData":{"kind":"ConfigMap","note":"', '"}}\n'),
):
    _v = rv()
    case(GUARD, redacts, "Secret %s with a data key called kind" % _label, bash(_a + _v + _b), gone=[_v])

# -- a redacted value keeps what follows it

for _label, _template in (
    ("export, then ;", "export " + DBPW + "@0; npm test\n"),
    ("export with quotes, then ;", "export " + DBPW + '"@0"; npm test\n'),
    ("export after another export, then ;", "export PORT=3000\nexport " + DBPW + "@0; npm test\n"),
    ("quoted argument, then a second one", "f(" + PWWORD + "='@0', x=1)\n"),
    ("unquoted argument, then a second one", "f(" + PWWORD + "=@0, x=1)\n"),
    ("argument, then )", "foo(AUTH_TOKEN=@0)\n"),
    ("assignment in front of a command", DBPW + "@0 npm run dev\n"),
    ("Secret value with trailing spaces, no final newline", "kind: Secret\nstringData:\n  note: @0   "),
    ("URL, a later @ in the query", "https://deploy:@0@git.internal/r?notify=ops@example.org\n"),
    ("URL, a later @ in another JSON field", '{"u":"https://a:@0@h.internal","mail":"ops@example.org"}\n'),
):
    filled(TAIL, _label, _template, rv())

# ... but in an env dump, punctuation inside a password does not cut it.
for _ch in (";", ",", ")", "}", "&", "|"):
    _x, _y = rv(10), rv(10)
    simple(GUARD, "env dump, %s inside a password does not cut it" % _ch, "PORT=3000\n" + DBPW,
           Sec(_x + _ch + _y, [_x, _y]), "\nHOME=/Users/dev\n")

# =============================================================================
# 12c. the hook's answer when it cannot do its work


def strict_json(res):
    def refuse(constant):
        raise ValueError("non-standard constant " + constant)

    try:
        obj = json.loads(res.out.decode("utf-8"), parse_constant=refuse)
    except (UnicodeDecodeError, ValueError) as e:
        return None, "stdout is not strict JSON (%s)" % e.__class__.__name__
    if not isinstance(obj, dict):
        return None, "stdout is not a JSON object"
    return obj, None


def unchecked(name, res, private):
    """The hook could not check the output: it has to say so, and quote nothing."""
    bad = []
    if res.rc != 0:
        bad.append("rc=%s" % res.rc)
    if any(x in res.text for x in private):
        bad.append("quotes the payload")
    if not res.out:
        return verdict(name, bad + ["printed nothing: the raw output passes unannounced"])
    obj, err = strict_json(res)
    if err:
        return verdict(name, bad + [err])
    msg = obj.get("systemMessage")
    if not isinstance(msg, str) or "not checked" not in msg.lower():
        bad.append("no systemMessage saying the output was NOT checked")
    if "updatedToolOutput" in json.dumps(obj):
        bad.append("claims to have updated the output")
    return verdict(name, bad)


def redacted_strictly(name, res, gone):
    bad = []
    if res.rc != 0:
        bad.append("rc=%s" % res.rc)
    if not res.out:
        return verdict(name, bad + ["printed nothing"])
    obj, err = strict_json(res)
    if err:
        return verdict(name, bad + [err])
    hso = obj.get("hookSpecificOutput")
    new = hso.get("updatedToolOutput") if isinstance(hso, dict) else None
    if not isinstance(new, dict) or not MARK_RE.search(json.dumps(new)):
        bad.append("no redacted updatedToolOutput")
    if leaked(res, gone):
        bad.append("SECRET SURVIVED")
    return verdict(name, bad)


def canary_payload():
    s = ctl()
    SENTINELS.extend(s.cores)
    canary = "zq" + "canary" + pick(ALNUM, 12)
    good = json.dumps(bash("v " + s.text + " " + canary + " @@", command="./" + canary)).encode()
    return s, canary, good


def odd_payloads():
    s, canary, good = canary_payload()
    private = s.cores + [canary]
    out = []
    huge = good.replace(b'"interrupted": false', b'"interrupted": false, "duration": 1e400, "low": -1e400', 1)
    if huge == good:
        return [(False, "the 1e400 payload was not built")]
    out += redacted_strictly("tool_response with duration 1e400: strict JSON, redacted", run(None, raw=huge), s.cores)
    deep = good[:-1] + b', "x": '
    for label, raw in (
        ("an invalid UTF-8 byte", good.replace(b"@@", b"\xff\xfe", 1)),
        ("truncated JSON", good[:-3]),
        ("a JSON array instead of an object", json.dumps([s.text, canary]).encode()),
        ("200000 nested [", b"[" * 200000),
        ("200000 unclosed [ inside a payload", deep + b"[" * 200000),
    ):
        out += unchecked(label + ": says NOT checked", run(None, raw=raw), private)
    # A well-formed payload this deep may be handled either way, but not silently.
    name = "200000 balanced [ inside a payload: redacted, or says NOT checked"
    res = run(None, raw=deep + b"[" * 200000 + b"]" * 200000 + b"}")
    if b"updatedToolOutput" in res.out:
        out += redacted_strictly(name, res, s.cores)
    else:
        out += unchecked(name, res, private)
    return out


case("review: hook answers", odd_payloads)


def without_python():
    bindir = os.path.join(ROOT, "w", "bin-without-python3")
    os.makedirs(bindir)
    for tool in ("bash", "sh", "env", "cat", "jq", "sed", "grep", "awk", "head", "tail", "tr", "cut", "wc", "sort",
                 "date", "stat", "dirname", "basename", "readlink", "mktemp", "mkdir", "rm", "printf"):
        found = shutil.which(tool, path="/bin:/usr/bin:" + os.environ["PATH"])
        if found:
            os.symlink(found, os.path.join(bindir, tool))
    probe = subprocess.run(
        [os.path.join(bindir, "bash"), "-c", "command -v cat >/dev/null || exit 3; command -v python3"],
        env=dict(hook_env(NOGRANT), PATH=bindir), capture_output=True)
    if probe.returncode != 1:
        return [(False, "the PATH without python3 was not set up (probe rc=%s)" % probe.returncode)]

    def go(raw, home):
        c = subprocess.run([HOOK], input=raw, capture_output=True, env=dict(hook_env(home), PATH=bindir), cwd=ROOT,
                           timeout=30)
        return Res(c.returncode, c.stdout, c.stderr, 0)

    s, canary, good = canary_payload()
    private = s.cores + [canary]
    out = unchecked("python3 missing, PostToolUse: says NOT checked", go(good, NOGRANT), private)
    fail = json.dumps(failure("Exit code 1\nv " + s.text + " " + canary)).encode()
    out += unchecked("python3 missing, PostToolUseFailure: says NOT checked", go(fail, NOGRANT), private)
    # With a window open the script takes its other path.
    home = os.path.join(ROOT, "home-nopython")
    os.makedirs(home)
    d, body, gone = mk("nopython", [".env"])
    grant(home, os.path.join(d, ".env"))
    raw = json.dumps(read(body + canary, os.path.join(d, ".env"), cwd=d)).encode()
    out += unchecked("python3 missing, a window open: says NOT checked", go(raw, home), gone + [canary])
    return out


case("review: hook answers", without_python)

# =============================================================================
# 13. property: only the secret's characters vary -> identical bytes

N = 300


def prop(name, gen, tool="bash", head="", tail="", joiner="\n", kept=None):
    """gen(rng, i) -> (line, [cores]); lengths depend on i only, never on rng.

    kept: a literal that stands behind every value and has to stay there.
    """
    runs, gone_all = [], []
    for seed in (SEED + 1, SEED + 2):
        r = random.Random(seed)
        lines, gone = [], []
        for i in range(N):
            line, cores = gen(r, i)
            lines.append(line)
            gone += cores
        text = head + joiner.join(lines) + tail
        _ids[0] = 500000
        if tool == "failure":
            p = failure("Exit code 1\n" + text)
        else:
            p = {"bash": bash, "read": read, "grep": grep}[tool](text)
        p["tool_use_id"] = "toolu_prop"
        runs.append(run(p))
        gone_all += gone
    bad = []
    a, b = runs
    if a.rc != 0 or b.rc != 0:
        bad.append("rc=%s/%s" % (a.rc, b.rc))
    if not a.out:
        bad.append("printed nothing")
    elif a.out != b.out or a.err != b.err:
        bad.append("output depends on the secret's characters")
    elif tool != "failure":
        marks = len(MARK_RE.findall(a.out.decode("utf-8", "replace")))
        if marks < (N if name not in ("private keys", "private keys, one-line") else 1):
            bad.append("only %d markers for %d secrets" % (marks, N))
        if kept:
            there = a.out.decode("utf-8", "replace").count(kept)
            if there < N:
                bad.append("%r behind the value: only %d of %d left" % (kept, there, N))
    hay = a.text + b.text
    survivors = sum(1 for g in gone_all if any(f in hay for f in forms(g)))
    if survivors:
        bad.append("%d values survive (plain/JSON/base64/hex)" % survivors)
    return verdict("property x%d: %s" % (N, name), bad)


def tok_gen(kind):
    def g(r, i):
        s = token(kind, r)
        return "%d item %s end" % (i, s.text), s.cores

    return g


def one(prefix, make, suffix=""):
    def g(r, i):
        v = make(r, i)
        return prefix.replace("#", str(i)) + v + suffix, [v]

    return g


def jwt_gen(r, i):
    s = jwt(r)
    return "j " + s.text + " .", s.cores


def pem_gen(sep):
    t = "PRIVATE" + " KEY"

    def g(r, i):
        body = key_body(r, 2)
        return "k%d\n%s" % (i, sep.join([begin(t)] + body + [end(t)])), body

    return g


_tools = ["bash", "read", "grep"]
for n, kind in enumerate(TOKENS):
    if kind == "1password-sa":
        continue
    case("property", prop, kind, tok_gen(kind), _tools[n % 3])
case("property", prop, "1password-sa", tok_gen("1password-sa"))
case("property", prop, "JWT", jwt_gen)
case("property", prop, "private keys", pem_gen("\n"))
case("property", prop, "private keys, one-line", pem_gen("\\n"), "read")
case("property", prop, "URL password", one("postgres://app:", lambda r, i: pw(12 + i % 20, r), "@h#.internal/db"))
case("property", prop, "query value", one("https://h/x?n=#&token=", lambda r, i: mixed(16 + i % 30, r)), "read")
case("property", prop, "Bearer", one("Authorization: Bearer ", lambda r, i: mixed(16 + i % 30, r)), "grep")
case("property", prop, "env form", one(
    "V#_PASSWORD=", lambda r, i: r.choice(ALNUM) + pick(ALNUM + "!#%^*+=.,_-/@~?:", 7 + i % 25, r)))
case("property", prop, "env form, quoted with spaces",
     one('A#_SECRET="', lambda r, i: pw(8, r) + " " + pw(5 + i % 9, r), '"'), "read")
case("property", prop, "plain _KEY, random", one("S#_KEY=", lambda r, i: mixed(24 + i % 16, r)))
case("property", prop, "code form", one('{"' + PWWORD.lower() + '": "', lambda r, i: mixed(16 + i % 30, r), '"}'))
case("property", prop, "Kubernetes data", one("  k#: ", lambda r, i: b64(pick(ALNUM, 6 + i % 40, r))),
     head="apiVersion: v1\ndata:\n", tail="\nkind: Secret\nmetadata:\n  name: s\n")
case("property", prop, "failure event", one("V#_TOKEN=", lambda r, i: pw(20, r)), "failure")

for _name, _alpha in (("alnum", ALNUM), ("base64url", B64URL32), ("base36", BASE36), ("base32", BASE32), ("hex", HEX)):
    case("property", prop, _name + " 32, env form", one("API_TOKEN=", lambda r, i, a=_alpha: pick(a, 32, r)))
    case("property", prop, _name + " 32, code form", one('{"token": "', lambda r, i, a=_alpha: pick(a, 32, r), '"}'))


def shaped(alphabet, before, after):
    """# is the line number; a trailing $D is a $ and a digit that belong to the secret."""

    def g(r, i):
        v = draw(alphabet, 24 + i % 16, r)
        lead = before.replace("#", str(i))
        if lead.endswith("$D"):
            lead = lead[:-1] + r.choice(DIGIT)
        return lead + v + after, [v]

    return g


for _name, _alpha in (("hex", HEX), ("base36", BASE36), ("base32", BASE32), ("base64", B64), ("base64url", B64URL32),
                      ("alnum", ALNUM)):
    for _shape, _before, _after, _kept in (
        ("after Bearer, env form", "V#_TOKEN=Bearer ", "", None),
        ("after Bearer, code form", 'const token = "Bearer ', '";', None),
        ("after Bearer, JSON", '{"api_secret": "Bearer ', '"}', None),
        ("before ;, env form", "V#_TOKEN=", "; echo ok", "; echo ok"),
        ("before ;, code form", "password = ", ";", ";"),
        ("before ;, JSON", '{"cmd": "API_TOKEN=', '; npm test"}', None),
        ("after $ and a digit, env form", "V#_" + PWWORD + "=$D", "", None),
        ("after $ and a digit, code form", 'secret: "$D', '"', None),
        ("after $ and a digit, JSON", '{"api_secret": "$D', '"}', None),
    ):
        case("property", prop, "%s %s" % (_name, _shape), shaped(_alpha, _before, _after), kept=_kept)
    for _shape, _head, _before, _after, _tail in (
        ("plain", "kind: Secret\ndata: {", "k#: ", "", "}\n"),
        ("single-quoted", "kind: Secret\ndata: {", "'k#': '", "'", "}\n"),
        ("JSON", '{"kind":"Secret","data":{', '"k#": "', '"', "}}\n"),
    ):
        case("property", prop, "%s in a flow map, %s" % (_name, _shape), shaped(_alpha, _before, _after),
             head=_head, joiner=", ", tail=_tail)

# =============================================================================
# 13b. round-2 review findings
#
# Own generator again, so that the values of the sections above stay what they were.

TWO = random.Random(SEED + 200)
ESC = "round 2, R1: assignments behind an escaped line break"
PAIR = "round 2, R2: the placeholder word belongs to the next pair"
WEAKHEAD = "round 2, R3: env dump, the first word of the value is weak"
FILES = "round 2, R4: .netrc, .pgpass, .npmrc"
SCHEMES = "round 2, R5: authorization schemes"
PLAIN = "round 2, R6: ordinary text comes back unchanged"
CTX = "round 2, R7: the fixed context"
PK = "PRIVATE" + " KEY"


def exact_prop(name, gen, check=None):
    """N values in one output: each is gone and every other byte is what it was."""
    r = random.Random(SEED + 201)
    parts = []
    for i in range(N):
        parts += gen(r, i)
        parts.append("\n")
    text, rx, gone = tpl(*parts)
    p = bash(text)
    res = run(p)
    bad, new = check_post(p, res, gone)
    if new:
        out = new.get("stdout", "")
        if not re.fullmatch(rx, out, re.S):
            bad.append("not the input with only the values replaced (%d markers for %d values)"
                       % (len(MARK_RE.findall(out)), len(gone)))
        elif check:
            bad += check(out)
    return verdict("property x%d: %s" % (N, name), bad)


# -- R1: an .env file inside a JSON string


def json_lines(out):
    for line in out.splitlines():
        try:
            json.loads(line)
        except ValueError:
            return ["a line is no longer valid JSON"]
    return []


def in_json(name, parts, tool=bash):
    text, rx, gone = tpl(*parts)
    p = tool(text)
    res = run(p)
    bad, new = check_post(p, res, gone)
    if new:
        out = new.get(FIELD_OF[tool], "")
        if not re.fullmatch(rx, out, re.S):
            bad.append("not the input with only the value replaced")
        bad += json_lines(out)
    return verdict(name, bad)


for _label, _sep, _on in (
    ("\\n", "\\n", (bash, read, grep)),
    ("\\r\\n", "\\r\\n", (bash, read)),
    ("\\t", "\\t", (bash, read)),
    ("doubly escaped \\\\n", "\\\\n", (bash, read)),
):
    for _tool in _on:
        case(ESC, in_json, "R1: %s in front of the name (%s)" % (_label, _tool.__name__),
             ['{"env": "HOST=localhost' + _sep + DBPW, plain(draw(BASE36, 10, TWO)), _sep + 'PORT=5432"}\n'], _tool)

for _label, _head in (("first in the string", '{"env": "'), ("after an escaped break", '{"env": "HOST=localhost\\n')):
    for _what, _len in (("short first word", 3), ("two long words", 7)):
        _first = pick(LOWER, _len, TWO)
        _second = pick(LOWER, 5, TWO) + pick(DIGIT, 1, TWO) + pick(LOWER, 1, TWO)
        _phrase = _first + " " + _second
        case(ESC, in_json, "R1: value with a space, %s, %s" % (_what, _label),
             [_head + DBPW, Sec(_phrase, [_phrase, _second]), '\\nPORT=1"}\n'])


def escaped_gen(r, i):
    sep = ("\\n", "\\r\\n", "\\t", "\\\\n")[i % 4]
    # 8 to 15 characters: below what the generic rules look at.
    return ['{"env": "HOST=localhost%sV%d_%s=' % (sep, i, PWWORD), plain(draw(ALNUM, 8 + i % 8, r)),
            sep + 'PORT=5432"}']


case(ESC, exact_prop, "R1: values after escaped breaks, JSON stays valid", escaped_gen, json_lines)

# -- R2: NAME=value;OTHER=example.com

for _sep in (";", ",", "&"):
    _v = mixed(12, TWO)
    case(PAIR, redacts, "R2: value%sHOST=example.com" % _sep, bash(DBPW + _v + _sep + "HOST=example.com\n"),
         gone=[_v])
    _v = mixed(12, TWO)
    case(PAIR, redacts, "R2: env dump, value%sHOST=example.com" % _sep,
         bash("PORT=3000\n" + DBPW + _v + _sep + "HOST=example.com\nHOME=/Users/dev\n"),
         gone=[_v], keep=["PORT=3000\n", "\nHOME=/Users/dev\n"])
    _v = mixed(12, TWO)
    case(PAIR, redacts, "R2 control: value%sHOST=db.internal" % _sep, bash(DBPW + _v + _sep + "HOST=db.internal\n"),
         gone=[_v])
    case(PAIR, negative, DBPW + "******" + _sep + "HOST=example.com")

# -- R3: a value with a space whose first word is weak

for _first in ("test", "password", "admin", "example"):
    for _tool in (bash, read):
        _rest = mixed(14, TWO)
        _phrase = _first + " " + _rest
        simple(WEAKHEAD, "R3: env dump, value starts with %r (%s)" % (_first, _tool.__name__),
               "APP_ENV=prod\n" + DBPW, Sec(_phrase, [_phrase, _rest]), "\nHOST=localhost\n", tool=_tool)

for _line in (DBPW + "test", DBPW + "<your password>", DBPW + "changeme  # set me"):
    case(WEAKHEAD, negative, "APP_ENV=prod\n" + _line + "\nHOST=localhost")

# -- R4: the formats of the credential files


def short_pw():
    """hunter22: a word and two digits, which no shape rule takes for random."""
    return pick(LOWER, 6, TWO) + pick(DIGIT, 2, TWO)


def long_pw():
    return pw(15 + TWO.randrange(6), TWO)


for _label, _template, _on, _with_short in (
    ("netrc, one line", "machine h.example.invalid login bob password @0\n", (bash, read), True),
    ("netrc, three indented lines", "machine h.example.invalid\n  login bob\n  password @0\n", (bash, read), True),
    ("netrc, three lines through cat -n",
     "     1\tmachine h.example.invalid\n     2\t  login bob\n     3\t  password @0\n", (bash,), True),
    ("netrc, default entry", "default login bob password @0\n", (bash, read), False),
    ("netrc, a grep -n line", "3:  password @0\n", (bash, grep), False),
    ("pgpass, host and port", "db.example.invalid:5432:app:bob:@0\n", (bash, read), True),
    ("pgpass, wildcards", "*:*:*:bob:@0\n", (bash, read), True),
):
    for _tool in _on:
        filled(FILES, "R4: %s (%s)" % (_label, _tool.__name__), _template, long_pw(), tool=_tool)
        if _with_short:
            filled(FILES, "R4: %s, 8 characters (%s)" % (_label, _tool.__name__), _template, short_pw(), tool=_tool)

for _label, _lead, _value in (
    ("_authToken, a uuid", "//registry.example.invalid/:_authToken=", uuid(TWO)),
    ("_auth, base64 of user:pass", "//r.example.invalid/:_auth=", b64("bob:" + pw(16, TWO))),
    ("_password, base64", "//r.example.invalid/:_password=", b64(pw(18, TWO))),
):
    for _tool in (bash, read):
        simple(FILES, "R4: npmrc %s (%s)" % (_label, _tool.__name__), _lead, plain(_value), "\n", tool=_tool)

FILE_PROSE = [
    "Reset the login page password today",
    "The default password is set by the admin",
    "a machine learning password manager",
    "password required",
    "12:30:45:info:started",
    "src/app.ts:12:5:error:something",
    "_authToken=${NPM_TOKEN}",
    "//registry.example.invalid/:_authToken=${NPM_TOKEN}",
    "password changed",
]
for _text in FILE_PROSE:
    case(FILES, negative, _text)
case(FILES, silent, "untouched (Read): the R4 controls in one file", read("\n".join(FILE_PROSE) + "\n"))

# Own generator, so that the values of the rows around these stay what they were.
THREE = random.Random(SEED + 202)

# From real transcripts: grep -n lines of five colon fields, which is the shape of .pgpass.
for _label, _text in (
    ("an image digest in a CI file", "ci.yml:1234:postgres:17.5-alpine@sha256:" + pick(HEX, 64, THREE)),
    ("a line of Go source", "main.go:1234:case:name:value"),
):
    case(FILES, negative, _text)
    case(FILES, silent, "untouched (Grep): " + _label, grep(_text + "\n"))

for _tool in (bash, read):
    filled(FILES, "R4: pgpass, port 25060 (%s)" % _tool.__name__, "db.example.invalid:25060:app:bob:@0\n",
           pw(20, THREE), tool=_tool)
    filled(FILES, "R4: a password line on its own (%s)" % _tool.__name__, "password @0\n", pw(20, THREE), tool=_tool)


def file_value(r, i):
    """By turns hunter22 and whatever a password file holds without a separator."""
    if i % 2:
        return r.choice(LOWER) + pick(ALNUM + "!^*+=._-@~?", 7 + i % 13, r)
    return pick(LOWER, 6, r) + pick(DIGIT, 2, r)


def netrc_line_gen(r, i):
    return ["machine h%d.example.invalid login bob password " % i, plain(file_value(r, i))]


def netrc_block_gen(r, i):
    return ["machine h%d.example.invalid\n  login bob\n  password " % i, plain(file_value(r, i))]


def pgpass_gen(r, i):
    lead = "db%d.example.invalid:5432:app:bob:" % i if i % 4 < 2 else "*:*:*:u%d:" % i
    return [lead, plain(file_value(r, i))]


def npmrc_gen(r, i):
    if i % 3 == 0:
        key, value = "_authToken", uuid(r)
    else:
        key, value = ("_auth", "_password")[i % 3 - 1], b64(draw(ALNUM, 8 + i % 16, r))
    return ["//r%d.example.invalid/:%s=" % (i, key), plain(value)]


case(FILES, exact_prop, "R4: netrc, one line each", netrc_line_gen)
case(FILES, exact_prop, "R4: netrc, three lines each", netrc_block_gen)
case(FILES, exact_prop, "R4: pgpass", pgpass_gen)
case(FILES, exact_prop, "R4: npmrc", npmrc_gen)

# -- R5: schemes; the scheme word stays readable

for _label, _template, _value in (
    ("YAML, api_token: Bearer", "api_token: Bearer @0\n", mixed(32, TWO)),
    ("YAML, auth_token: Basic", "auth_token: Basic @0\n", b64("svc:" + pw(20, TWO))),
    ("log line, api_token: Bearer", "2026-01-02 INFO sending api_token: Bearer @0 upstream\n", mixed(32, TWO)),
):
    for _tool in (bash, read):
        filled(SCHEMES, "R5: %s (%s)" % (_label, _tool.__name__), _template, _value, tool=_tool)

for _scheme in ("ApiKey ", "Bot ", "SSWS ", "Key ", "Xyz ", ""):
    filled(SCHEMES, "R5: header 'Authorization: %s<value>'" % _scheme,
           "> Authorization: " + _scheme + "@0\n> Accept: */*\n", mixed(40, TWO))

# `Authorization: Bearer <token>` and `... ${API_TOKEN}` are already in NEGATIVES.
for _text in (
    "authorization: the middleware checks permissions-for-every-user",
    "api_token: Bearer tokens-are-documented-elsewhere",
    "Authorization: ApiKey <token>",
    "Authorization: ApiKey ${API_TOKEN}",
    "Authorization: ${AUTH_HEADER}",
):
    case(SCHEMES, negative, _text)

# -- R6: ordinary text that must come back byte for byte


def unchanged(label, text):
    out = silent("untouched: " + label, bash(text + "\n"))
    out += silent("untouched (Read): " + label, read(text + "\n"))
    s = ctl()
    full, rx, gone = tpl(text, "\nv ", s, "\n")
    out += redacts("survives next to a secret: " + label, bash(full), gone=gone, exact={"stdout": rx})
    return out


for _decl in ("const", "let", "var"):
    for _rhs in ('fields["password"]', "messages.required", '"Enter a password"'):
        _text = "%s %s=%s;" % (_decl, PWWORD, _rhs)
        case(PLAIN, unchanged, "R6: " + _text, _text)

for _label, _text in (
    ("Python, no const: a lookup", PWWORD + '=fields["password"]'),
    ("empty key fixture in quotes, two lines", '"' + begin(PK) + "\n" + end(PK) + '"'),
    ("empty key fixture, bare", begin(PK) + "\n" + end(PK)),
    ("empty key fixture, one line with a literal \\n", '"' + begin(PK) + "\\n" + end(PK) + '"'),
    ("echo of a masked value", 'echo "' + PWWORD + '=****** is masked"'),
):
    case(PLAIN, unchanged, "R6: " + _label, _text)

# A real key is redacted and its END line keeps all five dashes.
for _label, _type, _head, _lead, _brk, _tail, _on in (
    ("PRIVATE", PK, "intro\n", "", "\n", "\nafter\n", (bash, read)),
    ("RSA", "RSA " + PK, "intro\n", "", "\n", "\nafter\n", (bash,)),
    ("OPENSSH", "OPENSSH " + PK, "intro\n", "", "\n", "\nafter\n", (bash,)),
    ("PGP", "PGP " + PK + " BLOCK", "intro\n", "", "\n", "\nafter\n", (bash,)),
    ("CRLF", PK, "intro\r\n", "", "\r\n", "\r\nafter\r\n", (read,)),
    ("indented in YAML", PK, "key: |\n    ", "    ", "\n", "\nname: app\n", (read,)),
    ("one line with \\n escapes", PK, '{"private_key": "', "", "\\n", '\\n"}\n', (bash, read)),
):
    for _tool in _on:
        _body = key_body(TWO)
        _text = _head + _brk.join([begin(_type)] + [_lead + x for x in _body + [end(_type)]]) + _tail
        _gap = r"(?:\r?\n|\\n)?[ \t]*"
        _rx = re.escape(_head + begin(_type)) + _gap + MARK + _gap + re.escape(end(_type) + _tail)
        case(PLAIN, redacts, "R6: END keeps five dashes, %s (%s)" % (_label, _tool.__name__), _tool(_text),
             gone=_body, exact={FIELD_OF[_tool]: _rx})

# Controls: close to the text above, and still secrets.
simple(PLAIN, "R6 control: const with a random quoted value", "const " + PWWORD + '="', plain(pw(20, TWO)), '";\n')
_w = short_pw()
simple(PLAIN, "R6 control: quoted words on a plain line", PWWORD + '="', Sec(_w + " is it", [_w + " is it", _w]), '"\n')
simple(PLAIN, "R6 control: export with 8 characters", "export " + PWWORD + "=", plain(pw(8, TWO)), "\n")
_body = key_body(TWO)
_text = "".join("-" + x + "\n" for x in [begin(PK)] + _body + [end(PK)]) + "next line\n"
case(PLAIN, redacts, "R6 control: a key on removed diff lines: body gone, END whole", bash(_text), gone=_body,
     keep=[end(PK) + "\n", "next line\n"])
_body = key_body(TWO)
_text = "".join(" " + x + "\n" for x in [begin(PK)] + _body) + "-" + end(PK) + "\n+" + end(PK) + " \nnext line\n"
case(PLAIN, redacts, "R6 control: only the END line changed in a diff: body gone, END whole", bash(_text),
     gone=_body, keep=[end(PK) + " \n", "next line\n"])

# -- R7: the context also says when an open window shows a file


def context_says_window():
    name = "R7: the context says a window shows a file only to a command that just reads it"
    res = run(bash("v " + token("github-ghp").text))
    try:
        ctx = json.loads(res.out)["hookSpecificOutput"]["additionalContext"]
    except (ValueError, KeyError, TypeError):
        return verdict(name, ["no additionalContext to read"])
    bad = ["no %r" % w for w in ("redact", "opgate unlock", "only", "window") if w not in ctx.lower()]
    if len(ctx) > 600:
        bad.append("%d characters" % len(ctx))
    return verdict(name, bad)


case(CTX, context_says_window)

# =============================================================================
# 14. size and hostile input (run one at a time, after everything else)


def perf(name, filler):
    s = pw(24)
    text = filler + "\nAPI_TOKEN=" + s + "\n"
    p = bash(text)
    res = run(p, timeout=15)
    bad = []
    if res.secs >= 4:
        bad.append("took %.1f s (limit 4)" % res.secs)
    if res.rc != 0:
        bad.append("rc=%s" % res.rc)
    elif not res.out or s in res.text:
        bad.append("the secret after the filler was not redacted")
    return verdict("%s: %d KB in < 4 s" % (name, len(text) // 1024), bad)


def reps(unit, size=1 << 20):
    return unit * (size // len(unit) + 1)


def log_lines():
    r = random.Random(SEED)
    lines = []
    size = 0
    i = 0
    while size < (1 << 20):
        line = "2026-01-02T03:04:05Z INFO request=%s status=200 path=/api/v1/items/%d ms=%d" % (uuid(r), i, i % 97)
        if i % 500 == 0:
            line += " auth " + token("github-ghp", r).text
        lines.append(line)
        size += len(line) + 1
        i += 1
    return "\n".join(lines)


PERF = [
    ("1 MB of log lines", log_lines),
    ("hostile: a...", lambda: reps("a")),
    ("hostile: A...", lambda: reps("A")),
    ("hostile: A_...", lambda: reps("A_")),
    ("hostile: A=...", lambda: reps("A=")),
    ("hostile: TOKEN=...", lambda: reps("TOKEN=")),
    ("hostile: -----BEGIN ...", lambda: reps(END5 + "BEGIN ")),
    ("hostile: eyJ...", lambda: reps("ey" + "J")),
    ("hostile: eyJa.eyJa. ...", lambda: reps("ey" + "Ja.")),
    ("hostile: x://a: ...", lambda: reps("x://a:")),
    ('hostile: "password": " ...', lambda: reps('"password": "')),
    ("hostile: base64 lines then END", lambda: reps(pick(B64, 64) + "\n") + end("PRIVATE" + " KEY")),
    ("hostile: kind: Secret ...", lambda: reps("kind: Secret\ndata:\n")),
    # aimed at the round-2 patterns: credential files, lookups, schemes, escaped breaks
    ("hostile: password x ...", lambda: reps("password x ")),
    ("hostile: machine a.b login c password dd ...", lambda: reps("machine a.b login c password dd ")),
    ("hostile: machine machine ...", lambda: reps("machine machine machine ")),
    ("hostile: a:5432:b:c:d lines", lambda: reps("a:5432:b:c:d\n")),
    ("hostile: a.b:5432:b:c: ...", lambda: reps("a.b:5432:b:c:")),
    ('hostile: A_TOKEN=a["b"] ...', lambda: reps('A_TOKEN=a["b"]')),
    ("hostile: _authToken = lines", lambda: reps("_authToken = \n")),
    ("hostile: authorization: abc ...", lambda: reps("authorization: abc ")),
    ("hostile: token: Bearer ...", lambda: reps("token: Bearer aaaaaaaaaaaaaaaa1 ")),
    ("hostile: \\nA_TOKEN=abc ...", lambda: reps("\\nA_TOKEN=abc")),
]


def bounded(name, filler, limit=3, hard=4):
    """Like perf(), with the whole process group killed at `hard` seconds."""
    s = pw(24)
    text = filler + "\nAPI_TOKEN=" + s + "\n"
    name = "%s: %d KB in < %d s" % (name, len(text) // 1024, limit)
    data = json.dumps(bash(text)).encode()
    t = time.monotonic()
    proc = subprocess.Popen([HOOK], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=hook_env(NOGRANT), cwd=ROOT, start_new_session=True)
    try:
        out, err = proc.communicate(data, timeout=hard)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        return verdict(name, ["no answer in %d s, killed" % hard])
    res = Res(proc.returncode, out, err, time.monotonic() - t)
    bad = []
    if res.secs >= limit:
        bad.append("took %.1f s" % res.secs)
    if res.rc != 0:
        bad.append("rc=%s" % res.rc)
    elif not res.out or s in res.text:
        bad.append("the secret after the filler was not redacted")
    return verdict(name, bad)


def nreps(unit, kb):
    return unit * (kb * 1024 // len(unit))


BACKSLASH = "\\"
BOUNDED = [
    ("backslashes in a Secret's flow map", lambda: "kind: Secret\ndata: {" + nreps(BACKSLASH, 200)),
    ("backslashes in a quoted value of a flow map",
     lambda: 'kind: Secret\ndata: {"a": "' + nreps(BACKSLASH, 200) + 'x"'),
    ("API_KEY=example,", lambda: nreps("API_KEY=example,", 400)),
    ("API_KEY=test-key,", lambda: nreps("API_KEY=test-key,", 400)),
    ("A=", lambda: nreps("A=", 400)),
    ("://a:", lambda: nreps("://a:", 400)),
    ("f( after " + PWWORD + "=", lambda: PWWORD + "=" + nreps("f(", 400)),
    ('{"kind": nesting', lambda: nreps('{"kind":', 200)),
    ('{"kind": nesting inside a Secret', lambda: '{"kind":"Secret","data":' + nreps('{"kind":', 200)),
    # aimed at what the review fixes will have to add
    ("{ in a Secret's flow map", lambda: "kind: Secret\ndata: " + nreps("{a: ", 200)),
    ('" in a Secret\'s flow map', lambda: "kind: Secret\ndata: {" + nreps('"', 200)),
    ("@ in a URL password", lambda: "://u:" + nreps("@", 400)),
]

# =============================================================================


def leftovers():
    name = "no file left in HOME or TMPDIR holds a value"
    s = ctl()
    if not run(bash("v " + s.text)).out:
        return verdict(name, ["not checked: the hook never answered"])
    SENTINELS.extend(s.cores)
    hits = []
    for base, _dirs, files in os.walk(ROOT):
        if base.startswith(os.path.join(ROOT, "w")):
            continue
        for f in files:
            try:
                with open(os.path.join(base, f), "rb") as fh:
                    data = fh.read()
            except OSError:
                continue
            if any(s.encode() in data for s in SENTINELS):
                hits.append(os.path.relpath(os.path.join(base, f), ROOT))
    return verdict(name, hits[:3])


def main():
    print("hook under test: " + HOOK)
    passed = failed = 0

    def report(section, results):
        nonlocal passed, failed
        for ok, name in results:
            passed += ok
            failed += not ok
            print("  %s %s" % ("ok  " if ok else "FAIL", name))

    ok = os.path.isfile(HOOK) and os.access(HOOK, os.X_OK)
    report("", verdict("the hook exists and is executable", [] if ok else ["missing: " + HOOK]))

    def guarded(thunk):
        try:
            return thunk()
        except Exception as e:  # a broken case is a failure, never a silent skip
            return [(False, "case raised %s: %s" % (e.__class__.__name__, str(e)[:80]))]

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        futures = [(sec, ex.submit(guarded, thunk)) for sec, thunk in CASES]
        last = None
        for sec, fu in futures:
            if sec != last:
                print(sec)
                last = sec
            report(sec, fu.result())

    print("size and hostile input")
    for name, make in PERF:
        report("perf", guarded(lambda: perf(name, make())))
    for name, make in BOUNDED:
        report("perf", guarded(lambda: bounded(name, make())))
    report("", leftovers())

    print("\n%d passed, %d failed" % (passed, failed))
    return 1 if failed else 0


try:
    rc = main()
finally:
    shutil.rmtree(ROOT, ignore_errors=True)
sys.exit(rc)

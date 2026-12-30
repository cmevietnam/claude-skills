#!/usr/bin/env bash
# Shared harness for test-guards.sh and test-grants.sh. Sourced, never run.
#
# A case is declared in bash with tc(); run_cases hands all of them to ONE python
# process, which builds the payloads and runs the hooks in parallel. Timed cases
# (MAXSEC) run alone afterwards, so that load from the others cannot fail them.
#
# Every case checks: exit 0, empty stderr, no file content in the output, and
# stdout that is either empty or exactly one JSON deny object.
set -uo pipefail

dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
pass=0 fail=0 declared=0

# The directory name must not contain a word a hook's fast path looks for ("op",
# "env", "credential"): every payload carries these paths, so a dir called
# opgate-* would carry every case straight past the fast path.
root=$(mktemp -d "${TMPDIR:-/tmp}/tg.XXXXXX") || exit 1
trap 'chmod -R u+rwx "$root" 2>/dev/null; rm -rf -- "$root"' EXIT
root=$(cd -- "$root" && pwd -P)
cases="$root/cases"
: >"$cases"
# The hooks run with their own cwd here, not in the payload's cwd. A hook that
# resolves a path against its process cwd finds nothing (or the wrong file).
mkdir -p "$root/decoy" "$root/homes"
: >"$root/decoy/.env.nope"
# Written into every secret fixture and searched for in every output.
SENTINEL=zzsentinel

ok_() { pass=$((pass + 1)); printf '  ok   %s\n' "$1"; }
no_() { fail=$((fail + 1)); printf '  FAIL %s: %s\n' "$1" "$2"; }

section() { printf '%s\0' section "$1" '' '' '' '' '' '' '' '' '' '' '' '' '' '' >>"$cases"; }

# tc <want> <tool> <cwd> <input>
#   want    file   = deny by the secret-file rule (reason is checked)
#           op     = deny by the direct-op rule
#           silent = no output at all
#           any    = silent or deny (only "does not crash")
#   input   command (Bash), file_path (Read), path (Grep, may be empty).
#           @@raw:<payload>  @@file:<file with the input>  @@json:<JSON string>
#   Optional, as prefix assignments:
#     LABEL GLOB OMODE PMODE("none" omits it) DESC(Bash description)
#     ENVX      newline-separated NAME=VALUE for the hook; {HOME} is replaced
#     CASE_HOME HOME for this case; "new" makes a private one
#     SETUP     bash run first, with lib/grants.sh sourced, under that HOME
#     USED      exact number of GRANT-USED records the call must add
#     MAXSEC    time limit
#     VIA       "hooks.json" runs the registered command instead of the script
tc() {
  declared=$((declared + 1))
  printf '%s\0' case "$1" "$2" "$3" "$4" "${LABEL:-}" "${GLOB:-}" "${OMODE:-}" \
    "${PMODE:-default}" "${ENVX:-}" "${CASE_HOME:-}" "${SETUP:-}" "${USED:-}" \
    "${MAXSEC:-}" "${DESC:-}" "${VIA:-}" >>"$cases"
}

run_cases() {
  local summary="$root/summary" rc p f n
  rm -f -- "$summary"
  python3 -I - "$cases" "$dir" "$root" "$HOME" "$summary" <<'PY'
import json, os, signal, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor

cases_path, scripts_dir, root, default_home, summary_path = sys.argv[1:6]
plugin = os.path.dirname(scripts_dir)
SENTINEL = b"zzsentinel"
FILE_REASON = ("opgate import --dry-run", "opgate run", "opgate unlock")
KEYS = ("kind want tool cwd input label glob omode pmode envx home setup used "
        "maxsec desc via").split()

with open(cases_path, "rb") as fh:
    fields = fh.read().decode("utf-8", "surrogateescape").split("\0")[:-1]
assert len(fields) % len(KEYS) == 0, "case file is torn"
records = [dict(zip(KEYS, fields[i:i + len(KEYS)]))
           for i in range(0, len(fields), len(KEYS))]


def command_text(c):
    text = c["input"]
    if text.startswith("@@file:"):
        with open(text[7:], encoding="utf-8") as fh:
            return fh.read()
    if text.startswith("@@json:"):
        return json.loads(text[7:])
    return text


def payload(c, idx):
    if c["input"].startswith("@@raw:"):
        return c["input"][6:].encode()
    text = command_text(c)
    if c["tool"] == "Bash":
        ti = {"command": text, "description": c["desc"] or "do the step"}
    elif c["tool"] == "Read":
        ti = {"file_path": text}
    else:
        ti = {"pattern": "KEY"}
        if text:
            ti["path"] = text
        if c["glob"]:
            ti["glob"] = c["glob"]
        if c["omode"]:
            ti["output_mode"] = c["omode"]
    p = {"session_id": "s1", "transcript_path": "/nowhere/t.jsonl", "cwd": c["cwd"]}
    if c["pmode"] != "none":
        p["permission_mode"] = c["pmode"]
    p.update(hook_event_name="PreToolUse", tool_name=c["tool"], tool_input=ti,
             tool_use_id="toolu_%d" % idx)
    # Compact and unescaped, like the JSON.stringify that Claude Code uses.
    try:
        return json.dumps(p, ensure_ascii=False, separators=(",", ":")).encode()
    except UnicodeEncodeError:  # a lone surrogate travels escaped
        return json.dumps(p, separators=(",", ":")).encode()


def environment(c, home):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("OPGATE_") and k != "CLAUDE_PLUGIN_ROOT"}
    env["HOME"] = home
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    for line in filter(None, c["envx"].split("\n")):
        name, value = line.split("=", 1)
        env[name] = value.replace("{HOME}", home)
    return env


def run(argv, data, env):
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=env,
                            cwd=os.path.join(root, "decoy"), start_new_session=True)
    try:
        out, err = proc.communicate(data, timeout=10)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        return None
    return proc.returncode, out, err


def used_records(home):
    try:
        with open(os.path.join(home, ".local/state/opgate/access.log"), "rb") as fh:
            return fh.read().count(b"\tGRANT-USED\t")
    except FileNotFoundError:
        return 0


def registered(tool):
    with open(os.path.join(plugin, "hooks/hooks.json")) as fh:
        for entry in json.load(fh)["hooks"].get("PreToolUse", []):
            if tool in entry.get("matcher", "").split("|"):
                return entry["hooks"][0]["command"]
    return None


def decision(out):
    def unique(items):
        if len(items) != len({k for k, _ in items}):
            raise ValueError("duplicate key")
        return dict(items)
    try:
        h = json.loads(out.decode("utf-8"), object_pairs_hook=unique)["hookSpecificOutput"]
        if h["hookEventName"] != "PreToolUse":
            return "?", "", "wrong hookEventName"
        return h["permissionDecision"], h.get("permissionDecisionReason") or "", ""
    except Exception as exc:
        return "?", "", "not one JSON decision object (%s)" % type(exc).__name__


def check(item):
    idx, c = item
    home = c["home"] or default_home
    if home == "new":
        home = os.path.join(root, "homes", str(idx))
        os.makedirs(home, exist_ok=True)
    env = environment(c, home)
    if c["setup"]:
        result = run(["/bin/bash", "-c", 'set -e; source "$1"; ' + c["setup"], "setup",
                      os.path.join(scripts_dir, "lib", "grants.sh")], b"", env)
        if result is None or result[0] != 0:
            return ["setup failed"], "-", ""
    if c["via"] == "hooks.json":
        cmd = registered(c["tool"])
        if cmd is None:
            return ["no PreToolUse hook registered for " + c["tool"]], "-", ""
        argv = ["/bin/sh", "-c", cmd]
        env["CLAUDE_PLUGIN_ROOT"] = plugin
    else:
        script = "guard-bash.sh" if c["tool"] == "Bash" else "guard-files.sh"
        argv = ["/bin/bash", os.path.join(scripts_dir, script)]
        if not os.path.exists(argv[1]):
            return ["scripts/%s does not exist" % script], "-", ""
    data = payload(c, idx)
    before = used_records(home)
    started = time.time()
    result = run(argv, data, env)
    took = time.time() - started
    if result is None:
        return ["no answer within 10 s"], "hang", ""
    rc, out, err = result
    problems = []
    got, reason = "silent", ""
    if out:
        got, reason, why = decision(out)
        if why:
            problems.append(why)
    if rc:
        problems.append("exit %d" % rc)
    if err:
        problems.append("stderr: %s" % err.decode("utf-8", "replace").strip().split("\n")[-1][-120:])
    if SENTINEL in out or SENTINEL in err:
        problems.append("secret file content in the output")
    want = c["want"]
    if want == "silent" and out:
        problems.append("want silent")
    elif want in ("file", "op") and got != "deny":
        problems.append("want deny")
    elif want == "any" and out and got != "deny":
        problems.append("want silent or deny")
    if want == "file" and got == "deny":
        missing = [s for s in FILE_REASON if s not in reason]
        if missing:
            problems.append("reason does not name: " + ", ".join(missing))
    if c["used"]:
        added = used_records(home) - before
        if added != int(c["used"]):
            problems.append("added %d GRANT-USED records, want %s" % (added, c["used"]))
    if c["maxsec"] and took >= float(c["maxsec"]):
        problems.append("took %.1f s, limit %s s" % (took, c["maxsec"]))
    return problems, got, reason


todo = [(i, c) for i, c in enumerate(records) if c["kind"] == "case"]
results = {}
quick = [item for item in todo if not item[1]["maxsec"]]
with ThreadPoolExecutor(max_workers=min(12, os.cpu_count() or 4)) as pool:
    for (i, _), res in zip(quick, pool.map(check, quick)):
        results[i] = res
for item in todo:
    if item[1]["maxsec"]:
        results[item[0]] = check(item)


def label(c):
    text = c["label"]
    if not text:
        text = "" if c["tool"] == "Bash" else c["tool"] + " "
        text += c["input"]
        if c["glob"]:
            text += " glob=" + c["glob"]
        if c["omode"]:
            text += " mode=" + c["omode"]
    text = text.replace(root, "$T").replace("\n", "\\n").replace("\t", "\\t")
    text = text.encode("utf-8", "replace").decode("utf-8")
    return text if len(text) <= 72 else text[:69] + "..."


passed = failed = 0
texts = {}
for i, c in enumerate(records):
    if c["kind"] == "section":
        print(c["want"])
        continue
    problems, got, reason = results[i]
    if c["want"] == "file":
        texts.setdefault(c["tool"], set())
        if got == "deny":
            texts[c["tool"]].add(reason)
    if problems:
        failed += 1
        print("  FAIL %-72s got=%s: %s" % (label(c), got, "; ".join(problems)))
    else:
        passed += 1
        print("  ok   %-72s %s" % (label(c), got))
ran = passed + failed
for tool, seen in sorted(texts.items()):
    name = "%s: the secret-file reason is one fixed text for every file name" % tool
    if len(seen) == 1:
        passed += 1
        print("  ok   " + name)
    else:
        failed += 1
        print("  FAIL %s: %d distinct texts seen" % (name, len(seen)))
with open(summary_path, "w") as fh:
    fh.write("%d %d %d\n" % (passed, failed, ran))
PY
  rc=$?
  if (( rc != 0 )) || ! read -r p f n <"$summary"; then
    no_ "case runner" "crashed (exit $rc)"
  else
    pass=$((pass + p)); fail=$((fail + f))
    (( n == declared )) || no_ "case runner" "ran $n of $declared declared cases"
  fi
  : >"$cases"
  declared=0
}

finish() {
  printf '\n%d passed, %d failed\n' "$pass" "$fail"
  (( fail == 0 ))
}

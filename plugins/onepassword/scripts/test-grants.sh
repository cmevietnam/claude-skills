#!/usr/bin/env bash
# Tests for the approval windows (lib/grants.sh) as the guards see them. No
# 1Password, no Touch ID, no network.
#
#   bash scripts/test-grants.sh
#
# Contract: a window opens only through grant_open (`opgate unlock`). When every
# secret file a call reads has an open window the guard says nothing and writes
# one GRANT-USED record; otherwise it denies. A window never touches the op rule.
#
# Every test runs with HOME pointed at a throwaway directory, one per case. That
# is deliberate rather than an OPGATE_STATE_HOME override: grants.sh refuses to
# read its location from the environment, because a redirectable grant directory
# is one an agent can point at grants it wrote itself.
source "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/hook-test-lib.sh"

P="$root/proj" K="$root/coll" T="$root/tabs"
export HOME="$root/home"
mkdir -p "$HOME" "$P/sub" "$K" "$T"
for f in .env .env.production .env.example sub/.env; do printf 'TOKEN=%s\n' "$SENTINEL" >"$P/$f"; done
printf 'hello\n' >"$P/README.md"
_kw=PRIVATE
printf -- '-----BEGIN %s KEY-----\n%s\n-----END %s KEY-----\n' "$_kw" "$SENTINEL" "$_kw" >"$P/key.pem"
printf -- '-----BEGIN CERTIFICATE-----\n%s\n-----END CERTIFICATE-----\n' "$SENTINEL" >"$P/cert.pem"
printf 'TOKEN=%s\n' "$SENTINEL" >"$K/.env.a b"
printf 'TOKEN=%s\n' "$SENTINEL" >"$K/.env.a_b"
tabbed="$T/.env.a"$'\t'"b"$'\t'"c"
printf 'TOKEN=%s\n' "$SENTINEL" >"$tabbed"
ln -s "$P" "$root/plink"

# Setup snippets (run with lib/grants.sh sourced, under the case's HOME).
win() { printf "grant_open '%s' 60 unlock s1 >/dev/null; " "$@"; }
# Open a window on .env, then overwrite its record. The `[[ -f ]]` proves the
# file being rewritten is the one grant_open made.
record() { # <printf-format> [args...]  appended to: the path of the record file
  printf '%s' "$(win "$P/.env") f=\"\$OPGATE_GRANT_DIR/\$(grant_slot '$P/.env')\"; [[ -f \$f ]]; " "$1"
}
rec() { # <version> <seconds-from-now> <path-in-record>
  record "printf '%s\t%s\tunlock\ts1\t%s\n' '$1' \"\$((\$(date +%s) + $2))\" '$3' >\"\$f\""
}

# read_bash_grep <want> <used> : the same question through all three tools
read_bash_grep() {
  LABEL="${tag}Read .env" CASE_HOME=new USED=$2 tc "$1" Read "$P" "$P/.env"
  LABEL="${tag}cat .env"  CASE_HOME=new USED=$2 tc "$1" Bash "$P" 'cat .env'
  LABEL="${tag}Grep .env" CASE_HOME=new USED=$2 tc "$1" Grep "$P" "$P/.env"
}
silent() { CASE_HOME=new USED=1 tc silent "$@"; }  # read through a window
denied() { CASE_HOME=new USED=0 tc file "$@"; }

section "no window: denied, and nothing is recorded"
tag='no window: ' SETUP='' read_bash_grep file 0

section "a window on .env: silent, one GRANT-USED per call"
SETUP=$(win "$P/.env")
silent Read "$P" "$P/.env"
silent Bash "$P" 'cat .env'
silent Grep "$P" "$P/.env"
silent Read "$P" "$P/sub/../.env"
silent Read "$P" '.env'
silent Read "$P" "$root/plink/.env"
silent Bash "$P" 'cat sub/../.env'
silent Bash "$P" 'cat .env .env.nope'
silent Bash "$P" 'cat .env; cat .env'
silent Bash "$P" 'bash -c "cat .env"'
silent Bash "$P" 'cat < .env'
silent Bash "$P" $'python3 - <<\'EOF\'\nprint(open(".env").read())\nEOF'
for m in bypassPermissions auto plan none; do
  LABEL="$m: cat .env" PMODE=$m silent Bash "$P" 'cat .env'
done

section "the window is per file"
denied Read "$P" "$P/.env.production"
denied Grep "$P" "$P/.env.production"
denied Read "$P" "$P/sub/.env"
LABEL='cat .env from sub/ is another file' denied Bash "$P/sub" 'cat .env'

section "one of two open is not enough"
denied Bash "$P" 'diff .env .env.production'
denied Bash "$P" 'cat .env*'
denied Bash "$P" 'for f in .env .env.production; do cat "$f"; done'
denied Bash "$P" $'cat .env\ncat .env.production'

section "no record when nothing secret is read"
CASE_HOME=new USED=0 tc silent Bash "$P" 'cat .env.example'
CASE_HOME=new USED=0 tc silent Bash "$P" 'cat README.md'
CASE_HOME=new USED=0 tc silent Bash "$P" 'ls .env'
CASE_HOME=new USED=0 tc silent Read "$P" "$P/README.md"

section "a window never affects the op rule"
CASE_HOME=new USED=0 tc op Bash "$P" 'op read op://Dev/a/B'
CASE_HOME=new USED=0 tc op Bash "$P" 'op item get app'
CASE_HOME=new USED=0 tc op Bash "$P" 'cat .env && op read op://a/b/c'

section "both open"
SETUP=$(win "$P/.env" "$P/.env.production")
CASE_HOME=new USED=2 tc silent Bash "$P" 'diff .env .env.production'  # one record per file
CASE_HOME=new USED=2 tc silent Bash "$P" 'cat .env*'
CASE_HOME=new USED=2 tc silent Bash "$P" 'for f in .env .env.production; do cat "$f"; done'
silent Read "$P" "$P/.env.production"

section "a hand-written valid record is honoured (control for the next group)"
SETUP=$(rec v1 600 "$P/.env")
tag='valid record: ' read_bash_grep silent 1

section "a record that is not a live window for this file"
SETUP=$(rec v1 -1 "$P/.env");               tag='expired 1 s ago: ' read_bash_grep file 0
SETUP=$(rec v2 600 "$P/.env");              tag='wrong version: ' read_bash_grep file 0
SETUP=$(rec v1 600 "$P/.env.production");   tag='another path inside: ' read_bash_grep file 0
SETUP=$(record "printf 'v1\tsoon\tunlock\ts1\t%s\n' '$P/.env' >\"\$f\""); tag='expiry not a number: ' read_bash_grep file 0
SETUP=$(record ': >"$f"');                  tag='empty record: ' read_bash_grep file 0
SETUP="$(win "$P/.env") grant_revoke '$P/.env'"; tag='revoked: ' read_bash_grep file 0
SETUP="$(win "$P/.env") grant_revoke_all >/dev/null"; tag='after revoke_all: ' read_bash_grep file 0

section "two paths that squeeze to one slot do not share a window"
SETUP=$(win "$K/.env.a b")
silent Read "$K" "$K/.env.a b"
silent Bash "$K" 'cat ".env.a b"'
denied Read "$K" "$K/.env.a_b"
denied Bash "$K" 'cat .env.a_b'

section "a grant directory named by the environment is not honoured"
SETUP="OPGATE_STATE_HOME=\"\$HOME/forged\"; OPGATE_GRANT_DIR=\"\$HOME/forged/grants\"; $(win "$P/.env")[[ -n \$(ls \"\$OPGATE_GRANT_DIR\") ]]"
ENVX=$'OPGATE_STATE_HOME={HOME}/forged\nOPGATE_GRANT_DIR={HOME}/forged/grants'
tag='OPGATE_* env: ' read_bash_grep file 0
SETUP="OPGATE_STATE_HOME=\"\$HOME/xdg/opgate\"; OPGATE_GRANT_DIR=\"\$HOME/xdg/opgate/grants\"; $(win "$P/.env")[[ -n \$(ls \"\$OPGATE_GRANT_DIR\") ]]"
ENVX='XDG_STATE_HOME={HOME}/xdg'
tag='XDG_STATE_HOME: ' read_bash_grep file 0
ENVX=''

section "windows and .pem files"
SETUP=$(win "$P/key.pem")
silent Read "$P" "$P/key.pem"
silent Bash "$P" 'cat key.pem'
SETUP=$(win "$P/.env")
silent Bash "$P" 'cat cert.pem .env'
denied Bash "$P" 'cat key.pem .env'

SETUP=''
run_cases

# --- sequential checks ------------------------------------------------------

lib() { # <home> <snippet>
  env HOME="$1" /bin/bash -c "source '$dir/lib/grants.sh'; $2"
}
read_call() { # <home> <file_path>   -> prints the hook's stdout
  local script="$dir/guard-files.sh"
  [[ -f "$script" ]] || { printf 'NO-SCRIPT'; return 0; }
  python3 -I -c 'import json,sys; print(json.dumps({"session_id":"s1","cwd":sys.argv[1],"permission_mode":"default","hook_event_name":"PreToolUse","tool_name":"Read","tool_input":{"file_path":sys.argv[2]}}))' "$P" "$2" |
    env HOME="$1" /bin/bash "$script"
}
mode_of() { stat -f %Lp "$1" 2>/dev/null || stat -c %a "$1" 2>/dev/null; }
eq() { # <label> <got> <want>
  if [[ "$2" == "$3" ]]; then ok_ "$1"; else no_ "$1" "got=${2:-empty} want=$3"; fi
}
has_deny() { [[ "$1" == *'"permissionDecision":'*'"deny"'* ]]; }

echo "nothing is remembered: the same denied call is denied again"
h="$root/seq1"; mkdir -p "$h"
first=$(read_call "$h" "$P/.env"); second=$(read_call "$h" "$P/.env")
if has_deny "$first" && has_deny "$second"; then ok_ "denied both times"
else no_ "denied both times" "first=${first:0:60} second=${second:0:60}"; fi
if [[ -e "$h/.local/state/opgate/grants" || -e "$h/.local/state/opgate/pending" ]]; then
  no_ "a denied call leaves no grant and no pending record" "found one"
else
  ok_ "a denied call leaves no grant and no pending record"
fi

echo "the audit record of a use"
h="$root/seq2"; mkdir -p "$h"
log="$h/.local/state/opgate/access.log"
lib "$h" "$(win "$P/.env")"
rm -f -- "$log" # so that the hook itself has to create it
out=$(read_call "$h" "$P/.env")
eq "the call through the window prints nothing" "$out" ''
eq "exactly one line, a GRANT-USED one" \
  "$(awk -F '\t' '$2 == "GRANT-USED" {u++} END {print NR+0 "/" u+0}' "$log" 2>/dev/null)" 1/1
eq "six tab-separated fields" "$(awk -F '\t' '{print NF}' "$log" 2>/dev/null)" 6
if grep -q '\.env' "$log" 2>/dev/null; then ok_ "it names the file"; else no_ "it names the file" "no .env in the log"; fi
if [[ -f "$log" ]] && ! grep -q "$SENTINEL" "$log"; then ok_ "and holds no file content"
else no_ "and holds no file content" "content, or no log"; fi
eq "audit log is 600" "$(mode_of "$log")" 600
eq "grants dir is 700" "$(mode_of "$h/.local/state/opgate/grants")" 700

echo "a tab in the file name cannot add audit fields"
h="$root/seq3"; mkdir -p "$h"
log="$h/.local/state/opgate/access.log"
lib "$h" "$(win "$tabbed")"
rm -f -- "$log"
eq "read through the window" "$(read_call "$h" "$tabbed")" ''
eq "one record of six fields" "$(awk -F '\t' '{print NF}' "$log" 2>/dev/null)" 6

echo "lib/grants.sh: what stays"
h="$root/seq4"; mkdir -p "$h"
lib "$h" "grant_open '$P/.env' 60 unlock s1; grant_open '$P/.env.production' 60 unlock s1" >/dev/null
eq "two windows listed" "$(lib "$h" 'grant_list | wc -l | tr -d " "')" 2
eq "revoke_all closes both" "$(lib "$h" grant_revoke_all)" 2
lib "$h" "grant_open '$P/.env' 60 unlock s1; grant_open '$P/.env.production' 60 unlock s1; grant_revoke '$P/.env'" >/dev/null
eq "revoking one leaves the other" "$(lib "$h" "grant_list | cut -f3")" "$P/.env.production"
lib "$h" "printf 'v1\t%s\tunlock\ts1\t%s\n' \$((\$(date +%s) - 1)) '$P/.env.production' >\"\$OPGATE_GRANT_DIR/\$(grant_slot '$P/.env.production')\""
eq "an expired window is swept from the listing" "$(lib "$h" 'grant_list | wc -l | tr -d " "')" 0
left=$(lib "$h" "grant_open '$P/.env' 9999 unlock s1; grant_active '$P/.env'")
if [[ "$left" =~ ^[0-9]+$ ]] && (( left > 28700 && left <= 28800 )); then ok_ "a window is capped at 480 minutes"
else no_ "a window is capped at 480 minutes" "seconds left: ${left:-none}"; fi
if lib "$h" "grant_open '$P/.env' soon unlock s1"; then no_ "non-numeric minutes are refused" "accepted"
else ok_ "non-numeric minutes are refused"; fi
a="$K/.env.a b" b="$K/.env.a_b"
eq "harness: the two paths differ only in a character a slot name squeezes" \
  "${a//[!A-Za-z0-9._-]/_}" "${b//[!A-Za-z0-9._-]/_}"
eq "unlock still has its default and cap" \
  "$(lib "$h" 'printf "%s/%s" "${OPGATE_GRANT_DEFAULT_MINUTES:-}" "${OPGATE_GRANT_MAX_MINUTES:-}"')" 60/480

echo "lib/grants.sh: the prompt-and-remember parts are gone"
for fn in pending_write pending_promote pending_any pending_sweep _pending_file grant_call_id; do
  if lib "$h" "declare -f $fn >/dev/null"; then no_ "$fn is deleted" "still defined"; else ok_ "$fn is deleted"; fi
done
for var in OPGATE_GRANT_MODES OPGATE_PENDING_DIR OPGATE_PENDING_MAX_SECONDS; do
  eq "$var is deleted" "$(lib "$h" "printf '%s' \"\${$var+set}\"")" ''
done

echo "the CLI that manages windows still works without them"
h="$root/seq5"; mkdir -p "$h"
cli="$dir/../bin/opgate"
lib "$h" "$(win "$P/.env")"
rows=$(cd "$P" && env HOME="$h" /bin/bash "$cli" grants 2>&1); rc=$?
if (( rc == 0 )) && [[ "$rows" == *"$P/.env"* ]]; then ok_ "opgate grants lists the window"
else no_ "opgate grants lists the window" "exit $rc: ${rows:0:120}"; fi
out=$(cd "$P" && env HOME="$h" /bin/bash "$cli" lock .env 2>&1); rc=$?
eq "opgate lock .env exits 0" "$rc" 0
out=$(read_call "$h" "$P/.env")
if has_deny "$out"; then ok_ "and the guard denies again"; else no_ "and the guard denies again" "got: ${out:0:60}"; fi

# --- one window per path, whatever the path looks like ------------------------

# Some cases below make a file undeletable; the flag has to come off before the
# cleanup, also when the run is interrupted.
trap 'command -v chflags >/dev/null 2>&1 && chflags -R nouchg "$root" 2>/dev/null; chmod -R u+rwx "$root" 2>/dev/null; rm -rf -- "$root"' EXIT

rep() { local i o=''; for ((i = 0; i < $2; i++)); do o+=$1; done; printf '%s' "$o"; }
secret_file() { mkdir -p "${1%/*}" && printf 'TOKEN=%s\n' "$SENTINEL" >"$1"; }
listed() { lib "$1" 'grant_list | cut -f3 | LC_ALL=C sort'; }
sorted() { printf '%s\n' "$@" | LC_ALL=C sort; }
state() { # <home> <file> -> open, denied, or what happened instead
  local out rc=0
  out=$(read_call "$1" "$2" 2>&1) || rc=$?
  if (( rc == 0 )) && [[ -z "$out" ]]; then printf open
  elif (( rc == 0 )) && has_deny "$out"; then printf denied
  else printf 'rc=%s %s' "$rc" "${out:0:80}"; fi
}
# What `cat` prints in these checks: a value the redactor does take out, made at run
# time. (It leaves the sentinel alone, which would make "untouched" mean nothing.)
shown="q$(od -An -tx1 -N12 /dev/urandom | tr -d ' \n')"
cat_output() { # <home> <file> -> what redact-output.sh does to the output of `cat <file>`
  local out rc=0
  out=$(python3 -I -c 'import json,sys; print(json.dumps({"session_id":"s1","cwd":sys.argv[1],"permission_mode":"default","hook_event_name":"PostToolUse","tool_name":"Bash","tool_input":{"command":sys.argv[2]},"tool_response":{"stdout":sys.argv[3],"stderr":"","interrupted":False,"isImage":False}}))' \
    "$P" "cat '$2'" "TOKEN=$shown" | env HOME="$1" /bin/bash "$dir/redact-output.sh" 2>&1) || rc=$?
  if (( rc == 0 )) && [[ -z "$out" ]]; then printf untouched
  elif (( rc == 0 )) && [[ "$out" == *updatedToolOutput* && "$out" != *"$shown"* ]]; then printf redacted
  else printf 'rc=%s %s' "$rc" "${out:0:80}"; fi
}

two_files() { # <label> <file a> <file b> <n>: they must never share a window
  local tag=$1 a=$2 b=$3 h="$root/two$4" rc=0
  mkdir -p "$h" "$h.b"; secret_file "$a"; secret_file "$b"
  lib "$h" "grant_open '$a' 60 unlock s1; grant_open '$b' 60 unlock s1" >/dev/null
  eq "[7] $tag: opening the second leaves the first open" "$(state "$h" "$a")" open
  eq "[7] $tag: and the second is open" "$(state "$h" "$b")" open
  eq "[7] $tag: both are listed" "$(listed "$h")" "$(sorted "$a" "$b")"
  lib "$h" "grant_revoke '$a'" >/dev/null
  eq "[7] $tag: closing the first closes it" "$(state "$h" "$a")" denied
  eq "[7] $tag: and leaves the second open" "$(state "$h" "$b")" open
  lib "$h.b" "grant_open '$b' 60 unlock s1" >/dev/null
  lib "$h.b" "grant_revoke '$a'" >/dev/null || rc=$?
  eq "[7] $tag: closing a file that has no window fails" "$rc" 1
  eq "[7] $tag: and closes nothing else" "$(state "$h.b" "$b")" open
}

echo "paths that a slot name could confuse"
a="$root/sq/app one/.env" b="$root/sq/app_one/.env"
eq "harness: squeezed characters are the only difference" "${a//[!A-Za-z0-9._-]/_}" "${b//[!A-Za-z0-9._-]/_}"
two_files "space and underscore" "$a" "$b" 1
# Accented letters are squeezed in the C locale and kept in a UTF-8 one.
export LC_ALL=C
a="$root/uc/bí/.env" b="$root/uc/bú/.env"
eq "harness: the two unicode names squeeze alike in the C locale" "${a//[!A-Za-z0-9._-]/_}" "${b//[!A-Za-z0-9._-]/_}"
two_files "two unicode names" "$a" "$b" 2
unset LC_ALL
a="$root/tail/one/$(rep d 130)/.env" b="$root/tail/two/$(rep d 130)/.env"
eq "harness: the last 120 characters are the same" "${a: -120}" "${b: -120}"
two_files "same last 120 characters" "$a" "$b" 3

echo "a long path whose last 120 characters start with a dot"
h="$root/dot"; mkdir -p "$h"
long="$root/dotw/.$(rep a 114)/.env"
secret_file "$long"
eq "harness: longer than 120, and the 120th from the end is a dot" "$(( ${#long} > 120 ))${long: -120:1}" 1.
lib "$h" "$(win "$P/.env")"
eq "harness: through an ordinary window cat's output is untouched" "$(cat_output "$h" "$P/.env")" untouched
lib "$h" grant_revoke_all >/dev/null
eq "[8] control: no window, cat's output is redacted" "$(cat_output "$h" "$long")" redacted
lib "$h" "grant_open '$long' 60 unlock s1" >/dev/null
eq "[8] the guard sees the window" "$(state "$h" "$long")" open
eq "[8] grant_list shows it" "$(listed "$h")" "$long"
eq "[8] redact-output.sh honours it" "$(cat_output "$h" "$long")" untouched
eq "[8] grant_revoke_all counts it" "$(lib "$h" grant_revoke_all)" 1
eq "[8] and closes it" "$(state "$h" "$long")" denied
lib "$h" "grant_open '$long' 60 unlock s1" >/dev/null
rows=$(env HOME="$h" /bin/bash "$cli" grants 2>&1)
if [[ "$rows" == *"$long"* ]]; then ok_ "[8] opgate grants lists it"; else no_ "[8] opgate grants lists it" "${rows:0:80}"; fi
rc=0; env HOME="$h" /bin/bash "$cli" lock >/dev/null 2>&1 || rc=$?
eq "[8] opgate lock exits 0" "$rc" 0
eq "[8] and the file is denied after opgate lock" "$(state "$h" "$long")" denied

echo "very long and non-ASCII paths open and close"
roundtrip() { # <label> <file> <n>
  local h="$root/rt$3" rc=0
  mkdir -p "$h"; secret_file "$2"
  eq "[9] $1: denied before" "$(state "$h" "$2")" denied
  lib "$h" "grant_open '$2' 60 unlock s1" >/dev/null || rc=$?
  eq "[9] $1: opens" "$rc/$(state "$h" "$2")" 0/open
  eq "[9] $1: is listed" "$(listed "$h")" "$2"
  eq "[9] $1: cat's output is untouched" "$(cat_output "$h" "$2")" untouched
  eq "[9] $1: closes" "$(lib "$h" "grant_revoke '$2' && echo closed")" closed
  eq "[9] $1: denied after" "$(state "$h" "$2")" denied
}
roundtrip "300+ characters" "$root/r/$(rep b 150)/$(rep c 150)/.env" 1
roundtrip "unicode name" "$root/r/tệp bí mật 秘密/.env.ünï" 2
roundtrip "long unicode path" "$root/r/$(rep 秘 80)/$(rep 密 80)/.env" 3

# `opgate unlock` runs in the user's terminal, the hooks in whatever locale Claude
# Code was started with: both have to find the same window.
h="$root/loc"; mkdir -p "$h"; a="$root/r/tệp mật/.env"; secret_file "$a"
for pair in en_US.UTF-8:C C:en_US.UTF-8; do
  export LC_ALL=${pair%:*}; lib "$h" "grant_revoke_all; grant_open '$a' 60 unlock s1" >/dev/null
  export LC_ALL=${pair#*:}
  eq "[9x] opened under ${pair%:*}, the guard under ${pair#*:} sees it" "$(state "$h" "$a")" open
  unset LC_ALL
done

# --- opgate unlock and lock ----------------------------------------------------
#
# NEVER a real Touch ID prompt: every HOME used here holds a stub gate (as in
# test-put.sh), and unlock_cli refuses to run without it. A missing gate would make
# opgate build the real one, so the compiler on PATH fails too.
mkdir -p "$root/fakebin"
for t in swiftc xcrun; do printf '#!/bin/sh\nexit 1\n' >"$root/fakebin/$t"; chmod 755 "$root/fakebin/$t"; done
gate_stub() { # <home>: approves, and records that it was asked
  local bin="$1/.local/share/opgate/bin"
  mkdir -p "$bin"
  printf '#!/bin/sh\n# test stub gate\necho asked >>"%s/gate.calls"\nexit 0\n' "$1" >"$bin/touchid-gate"
  chmod 755 "$bin/touchid-gate"
}
unlock_cli() { # <home> <args...> -> CLI_RC CLI_OUT
  local h=$1 gate="$1/.local/share/opgate/bin/touchid-gate"; shift
  CLI_RC=99 CLI_OUT='harness: no stub gate, opgate was not run'
  [[ -x "$gate" ]] && grep -q '^# test stub gate$' "$gate" || return 0
  CLI_RC=0
  CLI_OUT=$(cd "$P" && env HOME="$h" PATH="$root/fakebin:$PATH" GIT_CEILING_DIRECTORIES="$root" \
    /bin/bash "$cli" unlock "$@" 2>&1) || CLI_RC=$?
}
lock_cli() { # <home> [file] -> CLI_RC CLI_OUT
  local h=$1; shift
  CLI_RC=0
  CLI_OUT=$(cd "$P" && env HOME="$h" GIT_CEILING_DIRECTORIES="$root" /bin/bash "$cli" lock "$@" 2>&1) || CLI_RC=$?
}
asked() { grep -c . "$1/gate.calls" 2>/dev/null || true; }
bash_error() { grep -qE 'value too great|syntax error|integer expression|unbound variable|error token|line [0-9]+:' <<<"$1"; }
short() { printf '%s' "$1" | tr '\n' ' ' | tail -c 150; }

echo "opgate unlock --minutes is decimal"
for spec in 10:10 010:10 08:8 060:60; do
  given=${spec%:*} want=${spec#*:}
  h="$root/min$given"; gate_stub "$h"
  unlock_cli "$h" --minutes "$given" "$P/.env"
  secs=$(lib "$h" "grant_active '$P/.env' || echo closed")
  if [[ "$CLI_RC" == 0 && "$secs" =~ ^[0-9]+$ && "$(asked "$h")" == 1 ]] && (( secs > want * 60 - 30 && secs <= want * 60 )); then
    ok_ "[10] --minutes $given means $want minutes"
  else
    no_ "[10] --minutes $given means $want minutes" "exit $CLI_RC, seconds left $secs: $(short "$CLI_OUT")"
  fi
done

n=0
# 18446744073709551676 is 2^64 + 60; 0600 is 600 (over the cap), not octal 384.
for given in 0 00 -1 1x 99999999999999999999 18446744073709551676 0600; do
  n=$((n + 1)); h="$root/badmin$n"; gate_stub "$h"
  unlock_cli "$h" --minutes "$given" "$P/.env"
  rows=$(lib "$h" grant_list)
  if [[ "$CLI_RC" != 0 && "$CLI_RC" != 99 && "$CLI_OUT" == *--minutes* && -z "$rows" && ! -e "$h/gate.calls" ]] && ! bash_error "$CLI_OUT"; then
    ok_ "[10] --minutes $given is refused cleanly, before the gate"
  else
    no_ "[10] --minutes $given is refused cleanly, before the gate" \
      "exit $CLI_RC, window ${rows:+opened}, gate asked $(asked "$h") time(s): $(short "$CLI_OUT")"
  fi
done

echo "a window that cannot be written or removed is reported"
freeze() { chflags uchg "$1" 2>/dev/null || chmod 500 "$1"; } # also survives chmod 700
thaw() { chflags nouchg "$1" 2>/dev/null; chmod u+w "$1"; }
claims() { grep -F -- "$2" <<<"$1" | grep -q '✔'; } # a success line naming the file
says_failed() { grep -qiE 'could not|couldn.t|cannot|can.t|unable to|failed|still open|not (removed|closed)' <<<"$1"; }
grants_of() { printf '%s/.local/state/opgate/grants' "$1"; }
record_of() { # <home> <file>: opens the file's window and prints the record's path
  lib "$1" "grant_open '$2' 60 unlock s1" >/dev/null
  local f=("$(grants_of "$1")"/*)
  [[ ${#f[@]} == 1 && -f "${f[0]}" ]] && printf '%s' "${f[0]}"
}
block_record() { # <record>: its window is over, and the file cannot be written or removed
  if command -v chflags >/dev/null 2>&1; then printf 'v1\t1\tunlock\ts1\tx\n' >"$1" && chflags uchg "$1"
  else rm -f -- "$1" && mkdir "$1"; fi
}
one="$P/.env" two="$P/.env.production"

nothing_written() { # <label> <home>
  unlock_cli "$2" "$one"
  if [[ "$CLI_RC" != 0 && "$CLI_RC" != 99 ]]; then ok_ "[11] $1: unlock exits non-zero"
  else no_ "[11] $1: unlock exits non-zero" "exit $CLI_RC: $(short "$CLI_OUT")"; fi
  if claims "$CLI_OUT" "$one"; then no_ "[11] $1: and claims no success" "$(short "$CLI_OUT")"
  else ok_ "[11] $1: and claims no success"; fi
  eq "[11] $1: and no window is open" "$(state "$2" "$one")" denied
}
h="$root/ro"; gate_stub "$h"; g=$(grants_of "$h"); mkdir -p "$g"; freeze "$g"
chmod 700 "$g" 2>/dev/null
if : 2>/dev/null >"$g/probe"; then no_ "harness: the grants directory is read-only" "a file could be written"
else ok_ "harness: the grants directory is read-only"; fi
nothing_written "read-only grants directory" "$h"
thaw "$g"
h="$root/notdir"; gate_stub "$h"; g=$(grants_of "$h"); mkdir -p "${g%/*}"; : >"$g"
nothing_written "grants path is a file" "$h"

n=0
for order in first second; do
  n=$((n + 1)); h="$root/part$n"; gate_stub "$h"
  rec=$(record_of "$h" "$two"); block_record "$rec"
  eq "harness: ($order) one window cannot be written" "$([[ -n "$rec" ]] && state "$h" "$two")" denied
  if [[ $order == first ]]; then unlock_cli "$h" "$two" "$one"; else unlock_cli "$h" "$one" "$two"; fi
  eq "[11] failing file $order: the other one opens" "$(state "$h" "$one")" open
  eq "[11] failing file $order: the failing one stays closed" "$(state "$h" "$two")" denied
  if [[ "$CLI_RC" != 0 && "$CLI_RC" != 99 ]]; then ok_ "[11] failing file $order: exit is non-zero"
  else no_ "[11] failing file $order: exit is non-zero" "exit $CLI_RC: $(short "$CLI_OUT")"; fi
  if claims "$CLI_OUT" "$one" && ! claims "$CLI_OUT" "$two"; then ok_ "[11] failing file $order: success is claimed for the other one only"
  else no_ "[11] failing file $order: success is claimed for the other one only" "$(short "$CLI_OUT")"; fi
  chflags nouchg "$rec" 2>/dev/null
done

lock_failed() { # <label>: after lock_cli
  if [[ "$CLI_RC" != 0 ]]; then ok_ "[11] $1: lock exits non-zero"
  else no_ "[11] $1: lock exits non-zero" "exit 0: $(short "$CLI_OUT")"; fi
  if says_failed "$CLI_OUT" && [[ "$CLI_OUT" != *'no open window'* ]]; then ok_ "[11] $1: and says it could not close"
  else no_ "[11] $1: and says it could not close" "$(short "$CLI_OUT")"; fi
}
h="$root/lk1"; g=$(grants_of "$h"); mkdir -p "$h"
lib "$h" "grant_open '$one' 60 unlock s1; grant_open '$two' 60 unlock s1" >/dev/null
freeze "$g"
lock_cli "$h"
eq "harness: the window files are still there" "$(state "$h" "$one")/$(state "$h" "$two")" open/open
lock_failed "lock, nothing removable"
lock_cli "$h" "$one"
lock_failed "lock FILE, not removable"
thaw "$g"

h="$root/lk2"; mkdir -p "$h"
rec=$(record_of "$h" "$two")
lib "$h" "grant_open '$one' 60 unlock s1" >/dev/null
chflags uchg "$rec" 2>/dev/null
lock_cli "$h"
eq "harness: that window file could not be removed" "$([[ -n "$rec" && -f "$rec" ]] && echo there)" there
lock_failed "lock, one of two not removable"
eq "[11] lock, one of two not removable: the other one is closed" "$(state "$h" "$one")" denied
chflags nouchg "$rec" 2>/dev/null

h="$root/lk3"; mkdir -p "$h"
lock_cli "$h"
eq "[11] control: nothing open (no grants directory), lock exits 0" "$CLI_RC" 0
mkdir -p "$(grants_of "$h")"
lock_cli "$h"
eq "[11] control: nothing open (empty grants directory), lock exits 0" "$CLI_RC" 0

finish

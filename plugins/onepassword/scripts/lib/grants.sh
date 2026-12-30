#!/usr/bin/env bash
# Time-bounded approval windows for the Claude Code hooks ONLY: the PreToolUse guards
# and the output redactor.
#
# What this is for: the guards deny a read of a plaintext secret file, and
# redact-output.sh takes secret values out of what a tool prints. A grant records
# that you approved the contents of one specific file with Touch ID (`opgate
# unlock`), and both stay quiet about that file until the window closes. It never
# answers "allow": the call still goes through the normal permission flow.
#
# What this is NOT for: the Touch ID gate in gate.sh. That gate is the layer that
# actually enforces something, and an earlier OPGATE_TTL that cached it was
# removed on purpose — see references/security-model.md. Nothing here touches it.
#
# Why caching layer 3 is defensible when caching layer 1 was not: layer 3 guards a
# file that is already plaintext on disk. Its threat model, stated in
# security-model.md, is "the agent leaks by accident", not "the agent evades on
# purpose" — an agent that wants the file can already reach it with a command the
# tokenizer does not recognise. A window does not lower that ceiling. It does
# widen the accident surface for one named file for one hour, which is the trade
# being made, and `opgate grants` / `opgate lock` are how you take it back.
#
# Forgery: a grant is a file in a directory you own, so anything running as you can
# write one. That is the same objection that killed OPGATE_TTL, and it is still
# true. The answer here is not prevention but evidence — every window opened and
# every window used writes an audit record, so a grant with no matching GRANT
# record in `opgate audit` is a forgery you can see.

# --- paths ------------------------------------------------------------------
# Derived from HOME unconditionally. Deliberately NOT honouring an environment
# variable: a redirectable grant directory is a grant directory an agent can point
# at one it prepared. Tests isolate themselves by overriding HOME instead.
OPGATE_STATE_HOME="$HOME/.local/state/opgate"
OPGATE_GRANT_DIR="$OPGATE_STATE_HOME/grants"

# Constants, not knobs. A knob that widens a security window is a knob the thing being
# guarded can turn: an agent that can set OPGATE_GRANT_MINUTES=480 has silently bought
# itself a working day. `opgate unlock --minutes N` can ask for longer, because that
# path shows the number on the Touch ID sheet before it takes effect.
OPGATE_GRANT_DEFAULT_MINUTES=60
OPGATE_GRANT_MAX_MINUTES=480

# --- small helpers ----------------------------------------------------------

_grant_now() { printf '%s' "${EPOCHSECONDS:-$(date +%s)}"; }

# Tab and newline are the audit log's field and record separators; a path
# containing either would forge a record.
_grant_clean() { local s="${1//	/ }"; s="${s//$'\n'/ }"; s="${s//$'\r'/ }"; printf '%s' "${s:0:200}"; }

# Prefer the real audit() from gate.sh when opgate is the caller, so CLI and hook
# records are identical. Hooks source this file alone and get the fallback.
grant_audit() { # <status> <action> <detail>
  if declare -f audit >/dev/null 2>&1; then audit "$1" "$2" "$3"; return 0; fi
  mkdir -p -- "$OPGATE_STATE_HOME" 2>/dev/null || return 0
  local log="$OPGATE_STATE_HOME/access.log" caller=shell
  [[ -n "${OPGATE_CALLER:-}" ]] && caller="${OPGATE_CALLER}"
  [[ "$caller" == shell && -n "${CLAUDE_PLUGIN_ROOT:-}${CLAUDECODE:-}" ]] && caller=claude
  printf '%s\t%s\t%s\t%s\t%s\t%s\n' \
    "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$1" "$(_grant_clean "$caller")" \
    "$(_grant_clean "${PWD##*/}")" "$(_grant_clean "$2")" "$(_grant_clean "$3")" \
    >>"$log" 2>/dev/null || true
  chmod 600 "$log" 2>/dev/null || true
  return 0
}

# --- keys -------------------------------------------------------------------

# Absolute path with the directory's symlinks resolved. canonical() in
# secret_reads.py must give the same answer, or a window is never found.
grant_canonical_path() { # <path> [cwd]
  local p="${1:-}" base dir rdir
  [[ -n "$p" ]] || return 1
  case "$p" in
    /*)   ;;
    '~')  p="$HOME" ;;
    '~/'*) p="$HOME/${p#\~/}" ;;
    *)    p="${2:-$PWD}/$p" ;;
  esac
  base="${p##*/}"
  dir="${p%/*}"
  [[ -n "$dir" ]] || dir=/
  rdir=$(cd -- "$dir" 2>/dev/null && pwd -P) || rdir="$dir"
  printf '%s/%s' "${rdir%/}" "$base"
}

# Filename for a canonical path: its SHA-256, so two paths never share a window and the
# locale does not matter. It costs a process, but only a call that reads a secret file
# gets here.
grant_slot() { # <canonical-path>
  local sum
  if [[ -x /usr/bin/shasum ]]; then sum=$(printf '%s' "$1" | /usr/bin/shasum -a 256)
  else sum=$(printf '%s' "$1" | sha256sum); fi 2>/dev/null
  sum="${sum%% *}"
  [[ "$sum" =~ ^[0-9a-f]{64}$ ]] || return 1
  printf 'g-%s' "$sum"
}

# --- grants -----------------------------------------------------------------
#
# Record format, one line, tab separated:
#   v1 <TAB> expiry-epoch <TAB> origin <TAB> session-id <TAB> canonical-path
#
# Anything that does not parse exactly is treated as no grant. A half-written or
# hand-edited file must not be able to mean "allow".

# Prints the seconds remaining and returns 0 while a grant is live.
grant_active() { # <canonical-path>
  local canon="${1:-}" slot file line ver exp origin sess path now
  [[ -n "$canon" ]] || return 1
  slot=$(grant_slot "$canon") || return 1
  file="$OPGATE_GRANT_DIR/$slot"
  [[ -f "$file" ]] || return 1
  IFS= read -r line <"$file" 2>/dev/null || return 1
  IFS=$'\t' read -r ver exp origin sess path <<<"$line"
  [[ "$ver" == v1 ]] || return 1
  [[ "$exp" =~ ^[0-9]+$ ]] || return 1
  # The stored path is the authority, not the filename.
  [[ "$path" == "$canon" ]] || return 1
  now=$(_grant_now)
  (( exp > now )) || return 1
  printf '%s' $(( exp - now ))
  return 0
}

grant_open() { # <path> <minutes> <origin> [session]
  # Canonicalise here too, not only in the callers. A caller that passes an
  # uncanonical path would otherwise write a grant under a key nothing ever looks
  # up — a window that silently does nothing, which is the worst kind.
  local canon minutes="$2" origin="$3" sess="${4:-unknown}" exp slot
  canon=$(grant_canonical_path "$1") || return 1
  [[ "$minutes" =~ ^[0-9]{1,9}$ ]] || return 1
  minutes=$(( 10#$minutes ))  # 010 is ten, not eight
  (( minutes >= 1 )) || return 1
  slot=$(grant_slot "$canon") || return 1
  (( minutes <= OPGATE_GRANT_MAX_MINUTES )) || minutes=$OPGATE_GRANT_MAX_MINUTES
  mkdir -p -- "$OPGATE_GRANT_DIR" 2>/dev/null || return 1
  chmod 700 "$OPGATE_STATE_HOME" "$OPGATE_GRANT_DIR" 2>/dev/null || true
  exp=$(( $(_grant_now) + minutes * 60 ))
  local file="$OPGATE_GRANT_DIR/$slot"
  # umask so the window is never briefly world-readable between create and chmod.
  ( umask 077
    printf 'v1\t%s\t%s\t%s\t%s\n' "$exp" "$(_grant_clean "$origin")" \
      "$(_grant_clean "$sess")" "$canon" >"$file" ) 2>/dev/null || return 1
  chmod 600 "$file" 2>/dev/null || true
  # The action field carries the origin. Before 0.8.0 an approved prompt opened
  # windows too, recorded as `auto`; now it is always `unlock`.
  grant_audit "GRANT" "$origin" "${minutes}m ${canon}"
  return 0
}

grant_revoke() { # <path>: 1 = no window there, 2 = it could not be closed
  local canon slot file
  canon=$(grant_canonical_path "$1") && slot=$(grant_slot "$canon") || return 1
  file="$OPGATE_GRANT_DIR/$slot"
  [[ -f "$file" ]] || return 1
  rm -f -- "$file" 2>/dev/null || return 2
  grant_audit "GRANT-REVOKED" "lock" "${canon##*/}"
  return 0
}

# Prints how many it closed; fails when one is left. Dotfiles too: before 0.8.0 a slot
# name could start with a dot.
grant_revoke_all() {
  local n=0 rc=0 f
  for f in "$OPGATE_GRANT_DIR"/* "$OPGATE_GRANT_DIR"/.[!.]*; do
    [[ -f "$f" ]] || continue
    if rm -f -- "$f" 2>/dev/null; then n=$(( n + 1 )); else rc=1; fi
  done
  (( n )) && grant_audit "GRANT-REVOKED" "lock" "all ($n)"
  printf '%s' "$n"
  return "$rc"
}

# Prints "<seconds-left><TAB><origin><TAB><path>" per live grant, and sweeps the
# expired ones on the way past so the directory does not grow without bound.
grant_list() {
  local f line ver exp origin sess path now
  [[ -d "$OPGATE_GRANT_DIR" ]] || return 0
  now=$(_grant_now)
  for f in "$OPGATE_GRANT_DIR"/*; do
    [[ -f "$f" ]] || continue
    IFS= read -r line <"$f" 2>/dev/null || { rm -f -- "$f"; continue; }
    IFS=$'\t' read -r ver exp origin sess path <<<"$line"
    if [[ "$ver" != v1 || ! "$exp" =~ ^[0-9]+$ ]]; then rm -f -- "$f"; continue; fi
    if (( exp <= now )); then rm -f -- "$f"; continue; fi
    printf '%s\t%s\t%s\n' $(( exp - now )) "$origin" "$path"
  done
}

#!/usr/bin/env bash
# The plaintext-secret-file rule, shared by guard-bash.sh and guard-files.sh.
# redact-output.sh uses guard_find_files and guard_all_open for the open windows.
#
# It denies or says nothing; it never asks. The earlier version asked, on a match
# loose enough to fire on a heredoc or a jq field, and 315 prompts in two weeks held
# five certain reads. A deny does not stop the user: the model reads the reason and
# takes the other route. The way to a file's contents is `opgate unlock`, which is
# the user's fingerprint.
#
# "deny" also holds in every permission mode, bypassPermissions included.

guard_deny() { # <fixed text>: never interpolate a file name into hand-built JSON
  printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"%s"}}\n' "$1"
  exit 0
}

# Could the payload name a secret file at all? Pure bash: this is the whole cost for
# nearly every call. It has to list every name secret_reads.py knows.
guard_names_secret() { # <payload>
  local rc=1
  shopt -s nocasematch
  case "$1" in
    *.env*|*.pem*|*.p12*|*.pfx*|*.jks*|*.key*|*id_rsa*|*id_ed25519*|*id_ecdsa*|*.netrc*|*.pgpass*|*.npmrc*|*credentials*|*opgate/backups/*) rc=0 ;;
  esac
  shopt -u nocasematch
  return "$rc"
}

# `cat .en*` and `cat ~/.ssh/id_*` name no file, so only the reader can tell.
guard_has_glob() { # <command>
  [[ "$1" == *[*?[]* ]] || [[ "$1" == *"{"* && "$1" == *,* && "$1" == *"}"* ]]
}

# Sets GUARD_FILES to the secret files the call reads. Fails when the reader did not
# finish: its last record is END, so a crash cannot look like "found nothing".
guard_find_files() { # <lib dir> <payload> [--only]
  local record rc=1
  GUARD_FILES=()
  while IFS= read -r -d '' record; do
    if [[ "$record" == END ]]; then rc=0; else GUARD_FILES+=("$record"); fi
  done < <(printf '%s' "$2" | python3 -I -S -B "$1/secret_reads.py" ${3+"$3"} 2>/dev/null)
  return "$rc"
}

# 0 when there is at least one file and every one has an open window.
guard_all_open() {
  local path
  (( ${#GUARD_FILES[@]} )) || return 1
  for path in "${GUARD_FILES[@]}"; do grant_active "$path" >/dev/null || return 1; done
}

guard_files() { # <lib dir> <payload> <tool, for the audit log> [command]
  local path named=1
  guard_names_secret "$2" || named=0
  (( named )) || guard_has_glob "${4:-}" || return 0
  if ! guard_find_files "$1" "$2"; then
    # More than half of all commands hold a glob character. One that names no secret
    # file is no reason to block them all on a machine whose python3 is broken.
    (( named )) || return 0
    guard_deny "$GUARD_BROKEN"
  fi
  (( ${#GUARD_FILES[@]} )) || return 0
  # shellcheck source=grants.sh
  source "$1/grants.sh"
  guard_all_open || guard_deny "$GUARD_REASON"
  for path in "${GUARD_FILES[@]}"; do grant_audit "GRANT-USED" "$3" "${path##*/}"; done
}

GUARD_REASON="opgate blocked this: it reads a plaintext secret file, and the values would go into the model context. Do not look for another way to print it. For the variable names, which are safe: opgate import --dry-run FILE (prints no value). To run something with the secrets: opgate run -- CMD. Only if the user asked for the contents: opgate unlock FILE, which the user approves with Touch ID and which opens that one file for 60 minutes."
GUARD_BROKEN="opgate could not check whether this reads a secret file (python3 is missing, or the call could not be parsed), so it was blocked. Run opgate doctor, or leave the secret file's name out of the command."

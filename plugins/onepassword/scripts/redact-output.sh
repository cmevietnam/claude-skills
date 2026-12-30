#!/usr/bin/env bash
# PostToolUse(Bash|Read|Grep) and PostToolUseFailure(Bash): take secret values out of
# a tool's output before the model sees it. The rules are in lib/redact.py.
#
# This is what lets the PreToolUse guards be narrow. They look at what a command
# says; this looks at what came out, so it also covers a directory-wide grep, a
# script that prints its config, or kubectl.
lib="${BASH_SOURCE[0]%/*}/lib"

# A redactor that did not run must say so: its silence means "nothing to redact".
redact() {
  python3 -I -S -B "$lib/redact.py" 2>/dev/null && exit 0
  cat >/dev/null
  printf '{"systemMessage":"opgate: the output redactor could not run (python3 is missing or failed); this output was NOT checked for secrets. Run opgate doctor."}\n'
  exit 0
}

# No window open, which is nearly always: straight to the redactor.
set -- "$HOME/.local/state/opgate/grants"/*
[[ -e "$1" ]] || redact

payload=$(cat)
# shellcheck source=lib/guard.sh
source "$lib/guard.sh"
# shellcheck source=lib/grants.sh
source "$lib/grants.sh"
# The user approved the contents of these files with Touch ID, so an output that is
# only their contents goes through. `cat .env; env` is not only that: --only makes
# the reader answer nothing for it, and it is redacted like any other output.
if guard_find_files "$lib" "$payload" --only && guard_all_open; then exit 0; fi
redact < <(printf '%s' "$payload")

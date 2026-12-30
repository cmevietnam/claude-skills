#!/usr/bin/env bash
# PreToolUse(Bash) guard.
#
# Two rules, both about keeping secret VALUES out of the conversation transcript:
#   1. direct `op read` / `op item get` / `op run` … -> deny, and point at opgate
#   2. a command that reads an existing plaintext secret file -> deny (lib/guard.sh)
#
# This is an accident-preventer, not a sandbox: a caller that wants to evade it
# can. Its value is stopping the ordinary, likely mistake before the value is
# echoed. See references/security-model.md.
#
# Rule 1 scans TOKENS rather than matching the whole command string. An earlier
# regex-based version missed `/opt/homebrew/bin/op read`, `op --account work read`
# and `bash -c 'op read …'`, all invisible to a pattern anchored on "starts with
# `op `". It needs nothing beyond bash and awk: a guard that breaks when jq is
# missing is worse than no guard.
payload=$(cat)
lib="${BASH_SOURCE[0]%/*}/lib"
# shellcheck source=lib/guard.sh
source "$lib/guard.sh"

# Extract .tool_input.command without jq: walk the JSON string honouring backslash
# escapes, so an embedded `\"` (as in `bash -c "op read ..."`) does not truncate the
# command we inspect.
_command_scan() {
  printf '%s' "$payload" | LC_ALL=C awk '
    { line = line $0 "\n" }
    END {
      # Tolerate whitespace before the colon: `"command" : "..."` is valid JSON,
      # and the jq path accepts it, so this path must too.
      if (!match(line, /"command"[ \t\r\n]*:[ \t\r\n]*"/)) exit
      rest = substr(line, RSTART + RLENGTH)
      # Up to the closing quote, one escape-free run at a time.
      while (match(rest, /["\\]/)) {
        printf "%s", substr(rest, 1, RSTART - 1)
        if (substr(rest, RSTART, 1) == "\"") exit
        n = substr(rest, RSTART + 1, 1)
        printf "%s", (n == "n" || n == "t" || n == "r") ? " " : n
        rest = substr(rest, RSTART + 2)
      }
    }'
}

# jq rejects a payload with a lone surrogate, so its failure is not an empty command.
command_line=""
if command -v jq >/dev/null 2>&1; then
  command_line=$(printf '%s' "$payload" | jq -r '.tool_input.command // "" | tostring' 2>/dev/null) || command_line=""
fi
[[ -n "$command_line" ]] || command_line=$(_command_scan)
# Still empty is not "nothing to check": rule 2 blocks a payload it cannot read.

# --- 1. direct `op` calls that can surface a secret value -------------------
# Split into tokens on whitespace and shell metacharacters. Quotes are separators,
# which is what lets `bash -c 'op read x'` be seen as the tokens that matter. Find
# an `op` invocation (bare or by path), then look at what follows it. Listing
# metadata is fine; anything that resolves a secret is not.
#
# One awk pass: the same loop in bash took 6.6 s on a 200 KB heredoc, close to the
# 10 s hook timeout, past which the guard silently does not run at all.
danger=$(printf '%s\n' "$command_line" | LC_ALL=C awk '
  {
    gsub(/\\/, "")          # left over from shell quoting
    n = split($0, token, /[ \t"\047`;|&()<>{}]+/)
    for (i = 1; i <= n; i++) {
      b = token[i]
      if (b == "") continue
      sub(/^.*\//, "", b)
      # Look at most 6 tokens past `op`: enough for `op --account work --format
      # json read`. Prose that mentions op and read further apart is not an
      # invocation. Adjacent prose ("docs: op read") still trips it; documented.
      if (saw && ++since > 6) { saw = 0; noun = "" }
      if (saw) {
        if (b == "read" || b == "inject" || b == "run") hit = 1
        else if (b == "--reveal" || b == "--raw") hit = 1   # prints a value whatever the subcommand
        else if (b == "item" || b == "document" || b == "connect" || b == "service-account" || b == "account") noun = b
        else if (b == "get" && (noun == "item" || noun == "document")) hit = 1
        else if (b == "share" && noun == "item") hit = 1               # prints a bearer link
        else if (b == "create" && noun == "service-account") hit = 1   # prints a token
        else if (b == "token" && noun == "connect") hit = 1            # connect token create
        if (hit) { print "hit"; exit }
      }
      if (b == "op") { saw = 1; noun = ""; since = 0 }
    }
  }')

if [[ -n "$danger" ]]; then
  guard_deny "Calling op directly is blocked. Use opgate instead: 'opgate run -- <cmd>' loads the secrets into a child process env (Touch ID gate + audit log), 'opgate copy <ref>' puts one on the clipboard, 'opgate list' shows which secrets exist. Never print a secret value to stdout - it lands in the transcript and is shipped to the model provider. No approval window applies here."
fi

# --- 2. reading a plaintext secret file -------------------------------------
# After rule 1, so a window never reaches it: a window makes one file on your disk
# readable, not the vault.
guard_files "$lib" "$payload" bash "$command_line"
exit 0

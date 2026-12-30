#!/usr/bin/env bash
# PreToolUse(Read|Grep) guard: keep a plaintext secret file out of the conversation.
#
# Limit, stated plainly: a Grep over a directory also reads any .env inside it. That is
# blocked only when its glob asks for secret files by name (`.env*`, `*.pem`); for any
# other Grep, redact-output.sh sees the output.
payload=$(cat)
lib="${BASH_SOURCE[0]%/*}/lib"
# shellcheck source=lib/guard.sh
source "$lib/guard.sh"
guard_files "$lib" "$payload" file
exit 0

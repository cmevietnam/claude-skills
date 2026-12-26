#!/usr/bin/env bash
# check-moved-docs.sh — fails when a tracked file sits where documents moved away from.
#
# Plans, reports and the documents that belong to no code live in {{knowledge_repo}}. A second copy here
# would drift from the one people and agents search, so this repository tracks no file at the old
# places. An untracked draft is fine: only tracked files count.
#
# The places are in moved-docs.txt beside this script, one per line:
#   moved <path>   a file, or a folder with its slash; its spelling in another case counts too
#   keep <path>    stays for good, matched exactly: a file code cites, a folder of templates
#   until <path>   stays until the branch that still works on it merges; say which in a comment
# Run it on every event in CI, not only when code changed. Self-test: test/check-moved-docs_test.sh.
#
# Usage: check-moved-docs.sh [repo-root]   (default: the repository holding this script)
# Exit:  0 clean; 1 a file at a moved place, or the tracked files could not be listed; 2 usage.
set -uo pipefail

say() { printf 'check-moved-docs: %s\n' "$*"; }

# The answer is about the repository of the argument, whatever git variables the caller has: a hook sets
# GIT_INDEX_FILE, and GIT_LITERAL_PATHSPECS would turn every pattern below into a name that no file has.
# shellcheck disable=SC2046 # one name to a word
unset CDPATH $(git rev-parse --local-env-vars) GIT_LITERAL_PATHSPECS GIT_GLOB_PATHSPECS GIT_NOGLOB_PATHSPECS GIT_ICASE_PATHSPECS

[ $# -le 1 ] || { echo "usage: check-moved-docs.sh [repo-root]" >&2; exit 2; }
root=${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)}
[ -d "$root" ] || { say "FAIL: no such directory: $root"; exit 2; }

# A line this script does not understand must not read as "nothing moved".
list=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)/moved-docs.txt
[ -f "$list" ] || { say "FAIL: no list of places: $list"; exit 1; }
MOVED=(); KEEP=()
while IFS= read -r line || [ -n "$line" ]; do
  line=${line%%#*}; line=${line%"${line##*[![:space:]]}"}
  case "$line" in
    '') ;;
    'moved '?*) MOVED+=("${line#moved }") ;;
    'keep '?* | 'until '?*) KEEP+=("${line#* }") ;;
    *) say "FAIL: $list: not a line of the list: $line"; exit 1 ;;
  esac
done < "$list"
[ ${#MOVED[@]} -gt 0 ] || { say "FAIL: $list names no moved place"; exit 1; }

# A listing that fails, or finds nothing, must never read as "nothing is there".
all=$(git -C "$root" ls-files 2>/dev/null) || { say "FAIL: git ls-files failed in $root"; exit 1; }
[ -n "$all" ] || { say "FAIL: git ls-files listed no file in $root"; exit 1; }

specs=()
# Without its slash a folder also matches a symlink of that name; icase, because macOS and Windows open
# docs/PRD.md as docs/prd.md. What stays is matched exactly.
for p in "${MOVED[@]}"; do specs+=(":(top,literal,icase)${p%/}"); done
# bash 3.2 calls an empty array unbound.
for p in ${KEEP[@]+"${KEEP[@]}"}; do specs+=(":(top,literal,exclude)$p"); done
found=$(git -C "$root" ls-files -- "${specs[@]}" 2>/dev/null) || { say "FAIL: git ls-files failed on the list of places"; exit 1; }
# A pattern without a slash at its end also covers a folder of that name: a kept file is kept as a file only.
specs=()
for p in ${KEEP[@]+"${KEEP[@]}"}; do case "$p" in */) ;; *) specs+=(":(top,literal)$p/") ;; esac; done
below=
# Without a pattern ls-files would list everything.
if [ ${#specs[@]} -gt 0 ]; then
  below=$(git -C "$root" ls-files -- "${specs[@]}" 2>/dev/null) || { say "FAIL: git ls-files failed on the list of places"; exit 1; }
fi
[ -z "$below" ] || found="${found:+$found$'\n'}$below"

if [ -n "$found" ]; then
  while IFS= read -r p; do say "moved: $p"; done <<< "$found"
  say "FAIL: $(printf '%s\n' "$found" | wc -l | tr -d ' ') tracked file(s) at a place whose documents live in {{knowledge_repo}}."
  say "Put them there: scripts/kb edit <name>, add the files in the folder it prints, run the save command it prints. Then git rm --cached them here."
  exit 1
fi
say "OK: none of $(printf '%s\n' "$all" | wc -l | tr -d ' ') tracked files is at one of ${#MOVED[@]} moved places"

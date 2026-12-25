#!/bin/bash
# Test suite for scripts/ci/check-moved-docs.sh (documents that moved to {{knowledge}} are not tracked
# here again) and scripts/kb (the way from a checkout to that repository).
#
# Each case builds its own temporary repositories and list of places, so the verdicts never depend on the real tree or
# on the project's own moved-docs.txt. The last case reads that list, to say when it cannot be used.
#
# Run:  /bin/bash scripts/ci/test/check-moved-docs_test.sh [case-name-substring]
# Env:  CHECK_MOVED_DOCS_SCRIPT=PATH, KB_SCRIPT=PATH, SUITE=PATH   scripts under test (SUITE: this file)
#
# Output: "PASS <case>" / "FAIL <case>" per case, then "RESULT: <p> passed, <f> failed".
# Exits 1 on any failure AND when zero cases ran. Portable to macOS bash 3.2.

TEST_DIR="$(cd "$(dirname "$0")" && pwd -P)"
SCRIPT="${CHECK_MOVED_DOCS_SCRIPT:-$TEST_DIR/../check-moved-docs.sh}"
KB="${KB_SCRIPT:-$TEST_DIR/../../kb}"
SUITE="${SUITE:-$TEST_DIR/$(basename "$0")}"
FILTER="${1:-}"
PASSED=0; FAILED=0
die() { echo "HARNESS ERROR: $*" >&2; exit 3; }

# The trap comes last: it may only ever delete a folder that mktemp has just made. `cd ""` succeeds and
# stays where it is, so a failed mktemp inside `cd "$(...)"` would name the caller's own folder.
MADE=$(mktemp -d "${TMPDIR:-/tmp}/check-moved-docs-test.XXXXXX") || die "mktemp failed"
[ -n "$MADE" ] && [ -d "$MADE" ] || die "mktemp made no folder"
SANDBOX=$(cd "$MADE" && pwd -P) || die "cannot enter $MADE"
case "$SANDBOX" in */check-moved-docs-test.??????) ;; *) die "not a folder of this suite: $SANDBOX" ;; esac
trap 'rm -rf "$SANDBOX"' EXIT

# A git hook sets GIT_INDEX_FILE and GIT_DIR: the fixtures would then write into the caller's repository.
# shellcheck disable=SC2046 # one name to a word
unset $(git rev-parse --local-env-vars) GIT_LITERAL_PATHSPECS GIT_GLOB_PATHSPECS GIT_NOGLOB_PATHSPECS GIT_ICASE_PATHSPECS
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.com GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.com
unset KB_REPO

# The script under test, beside a list of places made for these cases.
REAL_LIST=$(cd "$(dirname "$SCRIPT")" && pwd -P)/moved-docs.txt
mkdir -p "$SANDBOX/guard" && cp "$SCRIPT" "$SANDBOX/guard/check-moved-docs.sh" || die "cannot copy the script"
SCRIPT="$SANDBOX/guard/check-moved-docs.sh"
cat > "$SANDBOX/guard/moved-docs.txt" <<'LIST'
# a comment, and an empty line

moved plans/
moved web/plans/
moved docs/assets/
moved docs/policy drafts/   # a name with a space
moved docs/prd.md
keep plans/README.md
keep plans/templates/
keep plans/reports/phase1-spec.md
until plans/261210-1219-move-db/ # feat/move-db
LIST

# new_repo NAME — a repository holding one ordinary file; its path is in MADE. Not run in $( ), so that a
# failure ends the suite.
new_repo() {
  MADE="$SANDBOX/$1"
  if ! { mkdir -p "$MADE" && git -C "$MADE" init -q; }; then die "no repository at $MADE"; fi
  put "$MADE" docs/deployment-guide.md
}
put() { # REPO PATH — write a file and track it
  case "$1" in "$SANDBOX"/?*) ;; *) die "not in the sandbox: '$1'" ;; esac
  if ! { mkdir -p "$(dirname "$1/$2")" && echo x > "$1/$2" && git -C "$1" add -- "$2"; }; then die "cannot track $2 in $1"; fi
}
run() { OUT=$("$@" 2>&1); RC=$?; }

REASONS=""
expect_rc() { [ "$RC" -eq "$1" ] || REASONS="${REASONS}want exit $1 got $RC\n"; }
expect_line() { printf '%s\n' "$OUT" | grep -qxF -- "$1" || REASONS="${REASONS}missing line: $1\n"; }
expect_has() { printf '%s\n' "$OUT" | grep -qF -- "$1" || REASONS="${REASONS}missing text: $1\n"; }
expect_not() { printf '%s\n' "$OUT" | grep -qF -- "$1" && REASONS="${REASONS}unexpected text: $1\n"; }

# --- this suite ----------------------------------------------------------------

case_without_a_temporary_folder_nothing_is_deleted() {
  # Both commands are fakes: whatever the suite does here, `rm` only writes down what it was asked.
  local bin="$SANDBOX/no-mktemp" here="$SANDBOX/caller"
  mkdir -p "$bin" "$here"
  printf '#!/bin/sh\nexit 1\n' > "$bin/mktemp"
  printf '#!/bin/sh\necho "$*" >> "%s/asked"\n' "$bin" > "$bin/rm"
  chmod +x "$bin/mktemp" "$bin/rm"
  OUT=$(cd "$here" && PATH="$bin:$PATH" /bin/bash "$SUITE" no-such-case 2>&1); RC=$?
  expect_rc 3; expect_has "HARNESS ERROR: mktemp failed"
  [ ! -e "$bin/asked" ] || REASONS="${REASONS}rm was asked: $(cat "$bin/asked")\n"
}
case_the_suite_leaves_the_callers_index_alone() {
  local r before; new_repo caller-index; r=$MADE; before=$(git -C "$r" ls-files -s)
  run env GIT_INDEX_FILE="$r/.git/index" /bin/bash "$SUITE" what_stays_is_green
  expect_rc 0; expect_line "RESULT: 1 passed, 0 failed"
  [ "$(git -C "$r" ls-files -s)" = "$before" ] || REASONS="${REASONS}the caller's index changed\n"
}

# --- the guard -----------------------------------------------------------------

case_each_moved_place_goes_red() {
  local r p n=0; new_repo places; r=$MADE
  for p in plans/x/plan.md web/plans/a.md docs/assets/a.png "docs/policy drafts/a.md" docs/prd.md; do
    put "$r" "$p"; run "$SCRIPT" "$r"
    expect_rc 1; expect_line "check-moved-docs: moved: $p"; expect_has "FAIL: 1 tracked file(s)"; expect_has "scripts/kb edit"
    git -C "$r" rm -q --cached -- "$p"; n=$((n + 1))
  done
  [ "$n" -eq 5 ] || REASONS="${REASONS}ran $n places, not 5\n"
}
case_what_stays_is_green() {
  local r p; new_repo stays; r=$MADE
  for p in plans/README.md plans/templates/bug-fix-template.md plans/reports/phase1-spec.md plans/261210-1219-move-db/plan.md \
    docs/other.md api/internal/plans/a.go; do put "$r" "$p"; done
  run "$SCRIPT" "$r"
  expect_rc 0; expect_line "check-moved-docs: OK: none of 7 tracked files is at one of 5 moved places"
}
case_a_neighbour_of_what_stays_goes_red() {
  local r p; new_repo neighbours; r=$MADE
  for p in plans/templates.md plans/reports/phase1-spec.md.bak plans/reports/phase2-spec.md plans/261210-1219-move-db-2/plan.md \
    plans/sub/README.md; do put "$r" "$p"; done
  run "$SCRIPT" "$r"
  expect_rc 1; expect_has "FAIL: 5 tracked file(s)"
}
case_an_untracked_draft_is_green() {
  local r; new_repo draft; r=$MADE; mkdir -p "$r/plans/x"; echo x > "$r/plans/x/plan.md"
  run "$SCRIPT" "$r"; expect_rc 0; expect_has "OK: none of 1 tracked files"
}
case_no_listing_is_a_failure() {
  mkdir -p "$SANDBOX/plain" "$SANDBOX/empty"; git -C "$SANDBOX/empty" init -q
  run env GIT_CEILING_DIRECTORIES="$SANDBOX" "$SCRIPT" "$SANDBOX/plain"; expect_rc 1; expect_has "git ls-files failed"; expect_not OK
  run "$SCRIPT" "$SANDBOX/empty"; expect_rc 1; expect_has "listed no file"; expect_not OK
  run "$SCRIPT" "$SANDBOX/nosuch"; expect_rc 2
}
case_an_extra_argument_is_refused() {
  local r; new_repo extra; r=$MADE
  run "$SCRIPT" "$r" "$r"; expect_rc 2; expect_has "usage:"; expect_not OK
}
case_a_failed_lookup_of_the_places_is_a_failure() {
  # The first listing works, the one with the places fails.
  local r real; new_repo lookup; r=$MADE; real=$(command -v git); mkdir -p "$SANDBOX/fakebin"
  printf '#!/bin/sh\ncase "$*" in *":(top"*) exit 128 ;; esac\nexec "%s" "$@"\n' "$real" > "$SANDBOX/fakebin/git"; chmod +x "$SANDBOX/fakebin/git"
  run env PATH="$SANDBOX/fakebin:$PATH" "$SCRIPT" "$r"
  expect_rc 1; expect_has "git ls-files failed on the list of places"; expect_not OK
}
case_without_an_argument_it_reads_its_own_repository() {
  # As test.yml calls it, and from another folder.
  local r; new_repo own; r=$MADE; mkdir -p "$r/scripts/ci"; cp "$SANDBOX/guard/"* "$r/scripts/ci/"
  OUT=$(cd / && "$r/scripts/ci/check-moved-docs.sh" 2>&1); RC=$?; expect_rc 0; expect_has "OK: none of 1 tracked files"
  put "$r" docs/prd.md
  OUT=$(cd / && "$r/scripts/ci/check-moved-docs.sh" 2>&1); RC=$?; expect_rc 1; expect_line "check-moved-docs: moved: docs/prd.md"
  mkdir -p "$SANDBOX/cdpath/scripts/ci"; git init -q "$SANDBOX/cdpath"; put "$SANDBOX/cdpath" docs/other.md
  OUT=$(cd "$r" && CDPATH="$SANDBOX/cdpath" bash scripts/ci/check-moved-docs.sh 2>&1); RC=$?; expect_rc 1; expect_line "check-moved-docs: moved: docs/prd.md"
}
case_another_case_and_a_link_go_red() {
  local r p; new_repo spelling; r=$MADE
  for p in docs/PRD.md docs/Assets/a.png Plans/README.md; do put "$r" "$p"; done
  ln -s /nowhere "$r/docs/policy drafts"; git -C "$r" add "docs/policy drafts"
  put "$r" docs/prd.md.txt; put "$r" docs/plans-index.md
  run "$SCRIPT" "$r"
  expect_rc 1; expect_has "FAIL: 4 tracked file(s)"
  for p in docs/PRD.md docs/Assets/a.png Plans/README.md "docs/policy drafts"; do expect_line "check-moved-docs: moved: $p"; done
}
case_the_callers_git_variables_change_nothing() {
  # GIT_LITERAL_PATHSPECS=1 made git look for a file named ":(top,literal...", find none and report success.
  local r clean v; new_repo clean; clean=$MADE; new_repo variables; r=$MADE
  put "$r" plans/x/plan.md; put "$r" plans/Templates/plan.md
  for v in GIT_LITERAL_PATHSPECS=1 GIT_ICASE_PATHSPECS=1 GIT_GLOB_PATHSPECS=1 GIT_NOGLOB_PATHSPECS=1 \
    "GIT_INDEX_FILE=$clean/.git/index" "GIT_DIR=$clean/.git"; do
    run env "$v" "$SCRIPT" "$r"
    expect_rc 1; expect_has "FAIL: 2 tracked file(s)"
  done
}
case_a_folder_named_like_a_kept_file_goes_red() {
  local r p; new_repo folders; r=$MADE
  for p in plans/README.md/plan.md plans/reports/phase1-spec.md/plan.md plans/templates/new-template.md; do put "$r" "$p"; done
  run "$SCRIPT" "$r"
  expect_rc 1; expect_has "FAIL: 2 tracked file(s)"; expect_line "check-moved-docs: moved: plans/README.md/plan.md"
}
# with_list TEXT — the script beside a list of its own; its path is in MADE.
with_list() { MADE="$SANDBOX/list-$RANDOM$RANDOM"; mkdir -p "$MADE" && cp "$SCRIPT" "$MADE/" && printf "$1" > "$MADE/moved-docs.txt" || die "no list"; MADE="$MADE/check-moved-docs.sh"; }
case_a_list_that_keeps_nothing_works() {
  # macOS bash 3.2 calls an empty array unbound, and ls-files without a pattern lists everything.
  local r s; new_repo permanent; r=$MADE; with_list 'moved plans/'; s=$MADE
  run "$s" "$r"; expect_rc 0; expect_has "OK: none of 1 tracked files is at one of 1 moved places"
  put "$r" plans/README.md; run "$s" "$r"; expect_rc 1; expect_has "FAIL: 1 tracked file(s)"
}
case_a_list_that_cannot_be_read_is_a_failure() {
  local r s; new_repo list; r=$MADE
  with_list 'moved plans/\nmove docs/prd.md\n'; s=$MADE; run "$s" "$r"; expect_rc 1; expect_has "not a line of the list: move docs/prd.md"; expect_not OK
  with_list '# nothing yet\nkeep plans/README.md\n'; s=$MADE; run "$s" "$r"; expect_rc 1; expect_has "names no moved place"; expect_not OK
  rm "$(dirname "$s")/moved-docs.txt"; run "$s" "$r"; expect_rc 1; expect_has "no list of places"; expect_not OK
}
case_the_projects_own_list_is_usable() {
  local r; new_repo real-list; r=$MADE; mkdir -p "$r/scripts/ci"; cp "$SCRIPT" "$REAL_LIST" "$r/scripts/ci/"
  run "$r/scripts/ci/check-moved-docs.sh" "$r"; expect_not "not a line of the list"; expect_not "names no moved place"; expect_not "no list of places"
}

# --- scripts/kb ----------------------------------------------------------------

# kb_layout NAME [git init option...] — a main checkout, a linked worktree inside it and a clone beside it
# that prints its arguments; their folder is in MADE.
kb_layout() {
  local base="$SANDBOX/$1"; shift; MADE=$base
  if ! { mkdir -p "$base/code/scripts" "$base/{{knowledge}}/tools" && git init -q "$@" "$base/code" \
    && cp "$KB" "$base/code/scripts/kb" && git -C "$base/code" add -A && git -C "$base/code" commit -qm x \
    && git -C "$base/code" worktree add -q "$base/code/.claude/worktrees/w" -b w 2>/dev/null; }; then die "no layout at $base"; fi
  printf 'import sys\nprint("clone:" + sys.argv[0])\nprint("args:" + "|".join(sys.argv[1:]))\nsys.exit(7 if "fail" in sys.argv else 0)\n' > "$base/{{knowledge}}/tools/kb.py"
}
case_kb_finds_the_clone_from_everywhere() {
  local b; kb_layout everywhere; b=$MADE
  run "$b/code/scripts/kb" find "a b" c
  expect_rc 0; expect_line "clone:$b/{{knowledge}}/tools/kb.py"; expect_line "args:--checkout|{{project}}=$b/code|find|a b|c"
  OUT=$(cd / && "$b/code/.claude/worktrees/w/scripts/kb" find x 2>&1); RC=$?
  expect_rc 0; expect_line "clone:$b/{{knowledge}}/tools/kb.py"; expect_line "args:--checkout|{{project}}=$b/code/.claude/worktrees/w|find|x"
}
case_kb_exits_as_the_tool_does() {
  local b; kb_layout exits; b=$MADE; run "$b/code/scripts/kb" fail; expect_rc 7; expect_has "|fail"
}
case_kb_works_through_a_link() {
  local b; kb_layout link; b=$MADE; mkdir -p "$b/bin"; ln -s ../code/scripts/kb "$b/bin/relative"; ln -s "$b/bin/relative" "$b/bin/kb"
  OUT=$(cd / && "$b/bin/kb" find x 2>&1); RC=$?
  expect_rc 0; expect_line "clone:$b/{{knowledge}}/tools/kb.py"; expect_line "args:--checkout|{{project}}=$b/code|find|x"
}
case_kb_ignores_cdpath() {
  local b; kb_layout cdpath; b=$MADE; mkdir -p "$b/other/scripts"
  OUT=$(cd "$b/code" && CDPATH="$b/other" scripts/kb find x 2>&1); RC=$?
  expect_rc 0; expect_line "args:--checkout|{{project}}=$b/code|find|x"
}
case_kb_ignores_the_callers_git_variables() {
  local b; kb_layout variables; b=$MADE; mkdir -p "$b/code/sub"; git init -q "$b/elsewhere"
  OUT=$(cd "$b/code/sub" && GIT_DIR=../.git ../scripts/kb find x 2>&1); RC=$?
  expect_rc 0; expect_line "clone:$b/{{knowledge}}/tools/kb.py"
  run env GIT_DIR="$b/elsewhere/.git" "$b/code/.claude/worktrees/w/scripts/kb" find x
  expect_rc 0; expect_line "clone:$b/{{knowledge}}/tools/kb.py"; expect_line "args:--checkout|{{project}}=$b/code/.claude/worktrees/w|find|x"
}
case_kb_works_when_the_git_folder_is_elsewhere() {
  local b; mkdir -p "$SANDBOX/git-folders"; kb_layout separate --separate-git-dir "$SANDBOX/git-folders/code.git"; b=$MADE
  run "$b/code/scripts/kb" find x; expect_rc 0; expect_line "clone:$b/{{knowledge}}/tools/kb.py"
}
case_kb_works_through_a_link_to_its_folder() {
  local b; kb_layout folder-link; b=$MADE; mkdir -p "$b/far/away"; ln -s "$b/code/scripts" "$b/far/away/tools"
  run "$b/far/away/tools/kb" find x
  expect_rc 0; expect_line "clone:$b/{{knowledge}}/tools/kb.py"; expect_line "args:--checkout|{{project}}=$b/code|find|x"
}
case_kb_outside_git_says_so() {
  local b; kb_layout outside; b=$MADE; mkdir -p "$b/copy/scripts"; cp "$KB" "$b/copy/scripts/kb"
  run env GIT_CEILING_DIRECTORIES="$SANDBOX" "$b/copy/scripts/kb" find x
  expect_rc 2; expect_has "is not a git checkout"; expect_not "git clone"
}
case_kb_repo_wins() {
  local b; kb_layout wins; b=$MADE; mkdir -p "$b/other/tools"; cp "$b/{{knowledge}}/tools/kb.py" "$b/other/tools/"
  run env KB_REPO="$b/other" "$b/code/scripts/kb" find x; expect_rc 0; expect_line "clone:$b/other/tools/kb.py"
}
case_kb_without_a_clone_says_how_to_make_one() {
  local b; kb_layout none; b=$MADE; rm -rf "$b/{{knowledge}}"
  run "$b/code/scripts/kb" find x
  expect_rc 2; expect_has "git clone -c core.hooksPath=.githooks {{knowledge_url}} '$b/{{knowledge}}'"
}

for c in $(declare -F | awk '{print $3}' | grep '^case_'); do
  case "$c" in *"$FILTER"*) ;; *) continue ;; esac
  REASONS=""; "$c"
  if [ -z "$REASONS" ]; then PASSED=$((PASSED + 1)); echo "PASS ${c#case_}"
  else FAILED=$((FAILED + 1)); echo "FAIL ${c#case_}"; printf '%b' "$REASONS" | sed 's/^/  /'; printf '%s\n' "$OUT" | sed 's/^/  | /' | head -8; fi
done
echo "RESULT: $PASSED passed, $FAILED failed"
[ "$FAILED" -eq 0 ] && [ "$PASSED" -gt 0 ]

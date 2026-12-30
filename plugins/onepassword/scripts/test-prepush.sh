#!/usr/bin/env bash
# Tests for `opgate hook ...`, the git pre-push secret scan.
#
# Real `git push` to local bare remotes through the installed stub, with the real
# pinned scanner copied from ~/.cache/kb. No network (proxies point at a closed
# port and curl/wget are fakes), no vault, no Touch ID. HOME and the global git
# config are temp files. Every token is generated at run time.
#
# Scenarios run in parallel, each in its own directory and repository; results are
# collected per scenario, and one that does not reach its end is a failure.
#
# OPGATE_TEST_BIN points the suite at another opgate. It exists to check the suite
# itself against a throwaway implementation; the target is printed first.
set -uo pipefail

dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
under_test=${OPGATE_TEST_BIN:-$dir/../bin/opgate}
echo "opgate under test: $under_test"

refuse() { printf '  FAIL %s\n\n0 passed, 1 failed\n' "$1"; exit 1; }

[[ "$(uname -s)-$(uname -m)" == Darwin-arm64 ]] || refuse "this suite has the pinned scanner for darwin-arm64 only"
pin=2b65a96778271c636ec161d0afd6cf270c41fbfdc37854ffbad774f02fd20834
rel=.local/share/opgate/betterleaks/1.10.0/darwin-arm64/betterleaks
cached=$HOME/.cache/kb/betterleaks/1.10.0/darwin-arm64/betterleaks
[[ -f "$cached" ]] || refuse "no scanner at $cached - put betterleaks 1.10.0 there (the suite never skips)"
[[ "$(shasum -a 256 "$cached" | cut -d' ' -f1)" == "$pin" ]] || refuse "$cached is not the pinned betterleaks 1.10.0"

tmp=$(mktemp -d "${TMPDIR:-/tmp}/opgate-test-prepush.XXXXXX") || refuse "no temp directory"
tmp=$(cd -- "$tmp" && pwd -P)
trap 'rm -rf -- "$tmp"' EXIT

# --- an environment of our own ----------------------------------------------
for v in $(env | sed -n -E 's/^((GIT|OPGATE|BETTERLEAKS|GITLEAKS)_[A-Za-z0-9_]*)=.*/\1/p'); do unset "$v"; done
export HOME="$tmp/home" XDG_CONFIG_HOME="$tmp/xdg"
export GIT_CONFIG_GLOBAL="$tmp/gitconfig" GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0
export http_proxy=http://127.0.0.1:9 https_proxy=http://127.0.0.1:9 ALL_PROXY=http://127.0.0.1:9
export HTTP_PROXY=$http_proxy HTTPS_PROXY=$https_proxy all_proxy=$ALL_PROXY
unset no_proxy NO_PROXY
printf '[user]\n\tname = t\n\temail = t@example.invalid\n[init]\n\tdefaultBranch = main\n[advice]\n\tdetachedHead = false\n' >"$GIT_CONFIG_GLOBAL"

mkdir -p "$tmp/bin" "$tmp/s" "$tmp/results" "$HOME" "$XDG_CONFIG_HOME"

# A HOME that already holds the scanner.
seed_home() { mkdir -p "$(dirname "$1/$rel")" && { cp -c "$cached" "$1/$rel" 2>/dev/null || cp "$cached" "$1/$rel"; } && chmod 755 "$1/$rel"; }
seed_home "$HOME" || refuse "could not copy the scanner"
"$HOME/$rel" version >/dev/null 2>&1 || refuse "the copied scanner does not run"

wrapper() { printf '#!/bin/sh\nexec /bin/bash "%s" "$@"\n' "$under_test" >"$1"; chmod 755 "$1"; }
wrapper "$tmp/bin/opgate"

# No network. A "download" records itself and yields a script that must never run.
cat >"$tmp/bin/curl" <<'FAKE'
#!/bin/sh
printf '%s\n' "$*" >>"$NETLOG"
out=
while [ $# -gt 0 ]; do
  case "$1" in
    --output=*) out=${1#--output=} ;;
    --output|-o) out=$2; shift ;;
    --*) ;;
    -*o) out=$2; shift ;;
  esac
  shift
done
if [ -n "$out" ] && [ "$out" != - ]; then printf '#!/bin/sh\n: >"%s"\n' "$MARKER" >"$out"
else printf '#!/bin/sh\n: >"%s"\n' "$MARKER"; fi
FAKE
cp "$tmp/bin/curl" "$tmp/bin/wget"
# `opgate doctor` talks to 1Password when it finds the CLI: it must find this one,
# never the real one, which would put up an authorization prompt.
printf '#!/bin/sh\nexit 1\n' >"$tmp/bin/op"
chmod 755 "$tmp/bin/curl" "$tmp/bin/wget" "$tmp/bin/op"
export NETLOG="$tmp/net.log" MARKER="$tmp/marker"
# /bin first so that `env bash` is macOS bash 3.2.
export PATH="$tmp/bin:/bin:$PATH"

zero=0000000000000000000000000000000000000000

# --- helpers (each scenario runs in its own subshell) ------------------------
ok_()  { printf '  ok   %s: %s\n' "$S" "$1" >>"$R"; }
bad_() { printf '  FAIL %s: %s\n' "$S" "$1" >>"$R"; }
yes_() { local l=$1; shift; if "$@"; then ok_ "$l"; else bad_ "$l"; fi; }
no_()  { local l=$1; shift; if "$@"; then bad_ "$l"; else ok_ "$l"; fi; }

# A time bound that kills the whole process group.
bounded() {
  perl -e '$t=shift; $p=fork; defined $p or exit 127;
    if (!$p) { setpgrp(0,0); exec @ARGV; exit 127 }
    $SIG{ALRM}=sub { kill "KILL", -$p }; alarm $t; waitpid $p, 0;
    exit($? & 127 ? 128 + ($? & 127) : $? >> 8)' "$@"
}

run() { RC=0; bounded 60 "$@" >"$D/out" 2>"$D/err" </dev/null || RC=$?; cat "$D/out" "$D/err" >>"$D/all"; }
push() { run git -C "$W" push "$@"; }
hk() { run "$tmp/bin/opgate" hook "$@"; }
# direct <cwd> <stdin>: the pre-push entry point, as git calls it.
direct() {
  RC=0
  printf '%s' "$2" | (cd -- "$1" && bounded 60 "$tmp/bin/opgate" hook pre-push origin "$B") >"$D/out" 2>"$D/err" || RC=$?
  cat "$D/out" "$D/err" >>"$D/all"
}
line() { printf 'refs/heads/%s %s refs/heads/%s %s\n' "$1" "$2" "$1" "$3"; }

why() { printf 'rc=%s; %s' "$RC" "$(grep -m1 -E 'opgate|fatal|error' "$D/err" | cut -c1-110)"; }
# Through git: git prints its own lines after the hook's.
passed()  { if [[ $RC == 0 ]] && grep -q '^opgate pre-push: PASS' "$D/err"; then ok_ "$1"; else bad_ "$1 ($(why))"; fi; }
blocked() {
  if [[ $RC != 0 ]] && grep -q '^opgate pre-push: BLOCKED' "$D/err" && ! grep -q '^opgate pre-push: PASS' "$D/err"
  then ok_ "$1"; else bad_ "$1 ($(why))"; fi
}
# Direct: the LAST stderr line is the verdict, and the exit code is 0 or 1.
dpass()  { if [[ $RC == 0 ]] && tail -n 1 "$D/err" | grep -q '^opgate pre-push: PASS'; then ok_ "$1"; else bad_ "$1 ($(why))"; fi; }
dblock() { if [[ $RC == 1 ]] && tail -n 1 "$D/err" | grep -q '^opgate pre-push: BLOCKED'; then ok_ "$1"; else bad_ "$1 ($(why))"; fi; }

said() { cat "$D/out" "$D/err" | grep -qF -- "$1"; }
finding() { # <label> <file> <line> <sha> [rule]
  if said "$2:$3" && said "$(printf '%.7s' "$4")" && said "${5:-github-pat}"
  then ok_ "$1"; else bad_ "$1 (no '${5:-github-pat}' $2:$3 $(printf '%.7s' "$4") in the output)"; fi
}
advice() { if said .betterleaksignore && cat "$D/out" "$D/err" | grep -qi rotat; then ok_ "$1"; else bad_ "$1"; fi; }

ref() { git -C "$B" rev-parse -q --verify "$1" 2>/dev/null || echo absent; }
at() { local got; got=$(ref "$2"); if [[ "$got" == "$3" ]]; then ok_ "$1"; else bad_ "$1 ($2 is ${got:0:12}, want ${3:0:12})"; fi; }

repo() { # <suffix> [work-dir-name] -> D W B, with one commit already on the remote
  D=$tmp/s/$S$1; W=$D/${2:-work}; B=$D/remote.git
  mkdir -p "$D"
  git init -q --bare "$B" && git init -q "$W" && git -C "$W" remote add origin "$B" || return 1
  put README.md base && git -C "$W" push -q origin main
}
put() { # <file> <content> -> LAST
  mkdir -p "$(dirname "$W/$1")"
  printf '%s\n' "$2" >"$W/$1"
  git -C "$W" add -- "$1" && git -C "$W" commit -qm "change $1"
  LAST=$(git -C "$W" rev-parse HEAD)
}
hex() { od -An -tx1 -N"$1" /dev/urandom | tr -d ' \n'; }
leak() { # <file> -> a token on line 3; TOKEN LAST
  TOKEN=$(printf 'gh%s_%s' p "$(hex 18)")
  echo "${TOKEN#*_}" >>"$D/secrets"
  put "$1" $'# settings\nname = app\nkey = '"$TOKEN"
}
must_install() { hk install "$W"; [[ $RC == 0 ]] && ok_ "${1:-install}" || bad_ "${1:-install} ($(why))"; }

no_values() { # after a scenario: no output anywhere holds any of its values
  local d core seen=0 leaked=0
  for d in "$tmp/s/$S"*; do
    [[ -f "$d/secrets" ]] || continue
    while IFS= read -r core; do
      seen=1
      grep -qF -- "${core:0:10}" "$d/all" 2>/dev/null && leaked=1
      grep -qF -- "$(printf '%s' "$core" | base64 | cut -c1-20)" "$d/all" 2>/dev/null && leaked=1
    done <"$d/secrets"
  done
  (( seen )) || return 0
  (( leaked )) && bad_ "a token value appears in the output" || ok_ "no token value in any output"
}

# --- scenarios ---------------------------------------------------------------

sc_install() {
  repo ""
  local stub=$W/.git/hooks/pre-push
  hk status "$W"; yes_ "status is 1 before install" [ "$RC" = 1 ]
  must_install
  yes_ "the stub is executable" [ -x "$stub" ]
  cp "$stub" "$D/stub.first" 2>/dev/null
  must_install "install is idempotent"
  yes_ "the second install leaves the same stub" cmp -s "$stub" "$D/stub.first"
  hk status "$W"; yes_ "status is 0 when installed" [ "$RC" = 0 ]
  hk uninstall "$W"; yes_ "uninstall succeeds" [ "$RC" = 0 ]
  no_ "uninstall removed the stub" [ -e "$stub" ]
  hk status "$W"; yes_ "status is 1 after uninstall" [ "$RC" = 1 ]
  mkdir -p "$W/sub/deeper"
  hk install "$W/sub/deeper"; yes_ "install takes a subdirectory as DIR" [ -x "$stub" ]
  RC=0; (cd "$W/sub" && "$tmp/bin/opgate" hook status) >/dev/null 2>&1 || RC=$?
  yes_ "status without DIR uses the current directory" [ "$RC" = 0 ]
  (cd "$W" && "$tmp/bin/opgate" hook uninstall) >/dev/null 2>&1
  no_ "uninstall without DIR uses the current directory" [ -e "$stub" ]
}

sc_refuse() {
  repo ""
  local stub=$W/.git/hooks/pre-push
  printf '#!/bin/sh\necho mine\n' >"$stub"; chmod 755 "$stub"; cp "$stub" "$D/mine"
  hk install "$W"
  if [[ $RC != 0 ]] && said pre-push && ! said 'unknown command'; then ok_ "refuses a foreign pre-push and says so"
  else bad_ "refuses a foreign pre-push and says so ($(why))"; fi
  yes_ "the foreign hook is unchanged by install" cmp -s "$stub" "$D/mine"
  hk status "$W"; yes_ "status is 1 for a foreign hook" [ "$RC" = 1 ]
  hk uninstall "$W"; yes_ "uninstall leaves a foreign hook alone" cmp -s "$stub" "$D/mine"
  rm -f "$stub"; must_install "control: installs once the foreign hook is gone"

  mkdir -p "$D/plain"
  GIT_CEILING_DIRECTORIES=$D hk install "$D/plain"
  if [[ $RC != 0 ]] && ! said 'unknown command'; then ok_ "refuses a directory that is not a repository"
  else bad_ "refuses a directory that is not a repository ($(why))"; fi

  repo -tracked
  mkdir -p "$W/.githooks"; put .githooks/pre-commit '#!/bin/sh'
  git -C "$W" config core.hooksPath .githooks
  hk install "$W"
  if [[ $RC != 0 ]] && ! said 'unknown command'; then ok_ "refuses a tracked hooks directory in the work tree"
  else bad_ "refuses a tracked hooks directory in the work tree ($(why))"; fi
  no_ "nothing written into the tracked hooks directory" [ -e "$W/.githooks/pre-push" ]
  git -C "$W" config --unset core.hooksPath
  must_install "control: installs once core.hooksPath is unset"

  # A directory outside the repository may serve every repository on the machine.
  repo -external
  mkdir -p "$D/ext-hooks"; git -C "$W" config core.hooksPath "$D/ext-hooks"
  refused "refuses core.hooksPath outside the repository and names it" install "$D/ext-hooks"
  no_ "nothing written into the outside directory" [ -e "$D/ext-hooks/pre-push" ]
}

sc_clean() {
  repo "" "work dir"
  must_install
  put a.txt hello; put src/b.txt world
  push origin main; passed "a clean push passes"
  at "and arrives" main "$LAST"
  push origin main; yes_ "a push with nothing to send is not broken" [ "$RC" = 0 ]
  direct "$W" "$(line main "$LAST" "$LAST")"$'\n'; dpass "nothing new is PASS"
  direct "$W" ""; dpass "no ref lines is PASS"
}

sc_bad() {
  repo ""
  must_install
  local base; base=$(ref main)
  leak "my config.txt"
  push origin main; blocked "a token in a new commit is blocked"
  at "the remote ref did not move" main "$base"
  finding "names rule, file:line and short commit" "my config.txt" 3 "$LAST"
  advice "mentions .betterleaksignore and rotating"
}

sc_removed() {
  repo ""
  must_install
  local base bad; base=$(ref main)
  leak s.txt; bad=$LAST
  put s.txt clean
  push origin main; blocked "a token added and removed again is blocked"
  at "the remote ref did not move" main "$base"
  finding "points at the commit that added it" s.txt 3 "$bad"
}

sc_newbranch() {
  repo ""
  must_install
  git -C "$W" checkout -q -b feature; leak f.txt
  push origin feature; blocked "a new branch with a token is blocked"
  at "the branch was not created" feature absent
  git -C "$W" checkout -q -b clean-feature main; put c.txt ok
  push origin clean-feature; passed "control: a clean new branch passes"
  at "and arrives" clean-feature "$LAST"
  push origin clean-feature:same-again; passed "a new branch at a commit already there passes"
}

sc_delete() {
  repo ""
  git -C "$W" push -q origin main:doomed
  must_install
  push origin :doomed; passed "deleting a branch passes"
  at "the branch is gone" doomed absent
  direct "$W" "(delete) $zero refs/heads/gone $(ref main)"$'\n'; dpass "a zero local sha is PASS"
}

sc_tag() {
  repo ""
  must_install
  put a.txt ok; git -C "$W" tag light-ok; git -C "$W" tag -a ann-ok -m release
  push origin light-ok; passed "a clean lightweight tag passes"
  push origin ann-ok; passed "a clean annotated tag passes"
  leak t.txt; git -C "$W" tag light-bad; git -C "$W" tag -a ann-bad -m release
  push origin light-bad; blocked "a lightweight tag on a token commit is blocked"
  at "the tag was not created" refs/tags/light-bad absent
  push origin ann-bad; blocked "an annotated tag on a token commit is blocked"
  at "the annotated tag was not created" refs/tags/ann-bad absent
}

sc_tworefs() {
  repo ""
  must_install
  local base good bad; base=$(ref main)
  git -C "$W" checkout -q -b good main; put g.txt ok; good=$LAST
  git -C "$W" checkout -q -b bad main; leak b.txt; bad=$LAST
  git -C "$W" branch a-bad bad; git -C "$W" branch z-good good
  git -C "$W" branch a-good good; git -C "$W" branch z-bad bad
  push origin a-bad z-good; blocked "two refs, the bad one first: blocked"
  at "neither moved (a-bad)" a-bad absent; at "neither moved (z-good)" z-good absent
  push origin a-good z-bad; blocked "two refs, the bad one last: blocked"
  at "neither moved (a-good)" a-good absent; at "neither moved (z-bad)" z-bad absent
  direct "$W" "$(line good "$good" $zero)"$'\n'"$(line bad "$bad" $zero)"$'\n'
  dblock "stdin order good, bad: blocked"
  direct "$W" "$(line bad "$bad" $zero)"$'\n'"$(line good "$good" $zero)"$'\n'
  dblock "stdin order bad, good: blocked"
  direct "$W" "$(line good "$good" $zero)"$'\n'"(delete) $zero refs/heads/x $base"$'\n'"$(line bad "$bad" $zero)"$'\n'
  dblock "a deletion between them does not end the list"
}

sc_onremote() {
  repo ""
  leak old.txt
  git -C "$W" push -q --no-verify origin main
  must_install
  put n.txt ok
  push origin main; passed "a token already on the remote is not reported again"
  at "and the clean commit arrives" main "$LAST"
  git -C "$W" checkout -q -b topic; put m.txt ok
  push origin topic; passed "nor for a new branch on top of it"
  git init -q --bare "$D/backup.git"; git -C "$W" remote add backup "$D/backup.git"
  git -C "$W" fetch -q origin
  push backup main; blocked "but a different remote does not have it: blocked"
  B=$D/backup.git; at "nothing reached the second remote" main absent
}

sc_unknownsha() {
  repo ""
  must_install
  git clone -q "$B" "$D/other"
  git -C "$D/other" commit -q --allow-empty -m theirs; git -C "$D/other" push -q origin main
  put a.txt ours
  push --force origin main; passed "remote sha unknown locally, clean: passes"
  at "and arrives" main "$LAST"
  git -C "$D/other" fetch -q; git -C "$D/other" reset -q --hard origin/main
  git -C "$D/other" commit -q --allow-empty -m theirs-again; git -C "$D/other" push -q origin main
  local theirs; theirs=$(ref main)
  leak k.txt
  push --force origin main; blocked "remote sha unknown locally, token: blocked"
  finding "with the finding" k.txt 3 "$LAST"
  at "the remote ref did not move" main "$theirs"
}

sc_url() {
  repo ""
  must_install
  put a.txt ok
  push "$B" main:by-url; passed "push by URL, clean: passes"
  at "and arrives" by-url "$LAST"
  local good=$LAST
  leak k.txt
  push "$B" main:by-url; blocked "push by URL, token: blocked"
  at "the remote ref did not move" by-url "$good"
  git -C "$W" push -q --no-verify "$B" main:by-url
  put b.txt ok
  push "$B" main:by-url; passed "push by URL: the remote sha's history is not reported again"
}

sc_ignore() {
  repo ""
  must_install
  leak cfg.txt
  push origin main; blocked "blocked before the ignore entry"
  printf '%s:cfg.txt:github-pat:2\n' "$LAST" >"$W/.betterleaksignore"
  push origin main; blocked "a fingerprint for another line does not silence it"
  printf '%s:cfg.txt:github-pat:3\n' "$LAST" >"$W/.betterleaksignore"
  push origin main; passed "the finding's fingerprint in .betterleaksignore passes"
  at "and arrives" main "$LAST"
}

write_allow_all() { printf '[extend]\nuseDefault = true\n\n[[allowlists]]\ndescription = "all"\nregexes = [%s]\n' "'''.*'''" >"$1"; }

sc_config() {
  repo ""
  must_install
  local base corp; base=$(ref main); corp=$(hex 10)
  echo "$corp" >>"$D/secrets"
  put corp.txt "x CORPTOK_$corp"; mkdir -p "$W/sub"
  direct "$W" "$(line main "$LAST" "$base")"$'\n'; dpass "control: the built-in rules do not know the custom token"
  printf '[extend]\nuseDefault = true\n\n[[rules]]\nid = "corp-token"\ndescription = "corp"\nregex = %s\n' \
    "'''CORPTOK_[0-9a-f]{20}'''" >"$W/.betterleaks.toml"
  direct "$W" "$(line main "$LAST" "$base")"$'\n'; dblock "<toplevel>/.betterleaks.toml is used"
  finding "with its rule id" corp.txt 1 "$LAST" corp-token
  direct "$W/sub" "$(line main "$LAST" "$base")"$'\n'; dblock "and found from a subdirectory"
  push origin main; blocked "and through git push"
  at "the remote ref did not move" main "$base"
  leak k.txt
  direct "$W" "$(line main "$LAST" "$base")"$'\n'; dblock "a GitHub token is still blocked with it"
  finding "with the built-in rule" k.txt 3 "$LAST"
}

sc_canary() {
  repo ""
  must_install
  local base; base=$(ref main)
  put a.txt ok
  direct "$W" "$(line main "$LAST" "$base")"$'\n'; dpass "control: passes without a config"
  : >"$W/.betterleaks.toml"
  direct "$W" "$(line main "$LAST" "$base")"$'\n'; dblock "an empty config blocks (it finds nothing)"
  push origin main; blocked "and through git push"
  at "the remote ref did not move" main "$base"
  write_allow_all "$W/.betterleaks.toml"
  direct "$W" "$(line main "$LAST" "$base")"$'\n'; dblock "an allow-everything config blocks"
  rm -f "$W/.betterleaks.toml"
  push origin main; passed "control: the same push passes once the config is gone"
}

sc_env() {
  repo ""
  must_install
  local base clean bad v; base=$(ref main)
  : >"$D/empty.toml"; write_allow_all "$D/all.toml"
  local -a sets=()
  for v in BETTERLEAKS GITLEAKS; do
    sets+=("${v}_CONFIG=$D/empty.toml" "${v}_CONFIG=$D/all.toml" "${v}_CONFIG_TOML=$(cat "$D/all.toml")")
  done
  put a.txt ok; clean=$LAST
  for v in "${sets[@]}"; do
    export "$v"
    direct "$W" "$(line main "$clean" "$base")"$'\n'; dpass "clean push unaffected by ${v%%=*} ($(basename "${v#*=}" | head -n 1 | cut -c1-12))"
    unset "${v%%=*}"
  done
  leak k.txt; bad=$LAST
  for v in "${sets[@]}"; do
    export "$v"
    direct "$W" "$(line main "$bad" "$base")"$'\n'
    if [[ $RC == 1 ]] && said k.txt:3; then ok_ "still finds the token under ${v%%=*} ($(basename "${v#*=}" | head -n 1 | cut -c1-12))"
    else bad_ "still finds the token under ${v%%=*} ($(why))"; fi
    unset "${v%%=*}"
  done
  export BETTERLEAKS_CONFIG=$D/all.toml GITLEAKS_CONFIG=$D/all.toml
  push origin main; blocked "and through git push"
  at "the remote ref did not move" main "$base"
}

sc_merge() {
  repo ""
  must_install
  git -C "$W" checkout -q -b side; put side.txt ok
  git -C "$W" checkout -q main; put m.txt ok
  git -C "$W" merge -q --no-ff -m merge side
  local merged; merged=$(git -C "$W" rev-parse HEAD)
  push origin main; passed "control: a clean merge passes"
  git -C "$W" checkout -q -b side2; put side2.txt ok
  git -C "$W" checkout -q main; put m2.txt ok
  git -C "$W" merge -q --no-ff --no-commit side2 >/dev/null 2>&1
  leak resolved.txt
  yes_ "harness: the token commit is a merge commit" git -C "$W" rev-parse -q --verify "$LAST^2" >/dev/null
  push origin main; blocked "a token that exists only in a merge commit is blocked"
  finding "with the finding" resolved.txt 3 "$LAST"
  at "the remote ref did not move" main "$merged"
}

sc_mergemain() { # a token the remote already has, brought in by merging main
  repo ""
  git -C "$W" checkout -q -b feature; put f.txt ok
  git -C "$W" checkout -q main; leak old.txt
  git -C "$W" push -q --no-verify origin main
  must_install
  git -C "$W" checkout -q feature
  git -C "$W" merge -q --no-ff -m "merge main" main
  push origin feature; passed "merging main does not report main's token again"
  at "and the branch arrives" feature "$(git -C "$W" rev-parse HEAD)"
}

sc_scanner() {
  export HOME=$tmp/h-scanner MARKER=$tmp/s/marker-scanner NETLOG=$tmp/s/net-scanner
  seed_home "$HOME"
  repo ""
  must_install
  local base; base=$(ref main)
  put a.txt ok
  rm -f "$HOME/$rel"
  push origin main; blocked "scanner missing: blocked"
  at "the remote ref did not move" main "$base"
  printf '#!/bin/sh\n: >"%s"\nexit 0\n' "$MARKER" >"$HOME/$rel"; chmod 755 "$HOME/$rel"
  push origin main; blocked "scanner with the wrong SHA-256: blocked"
  no_ "and never executed" [ -e "$MARKER" ]
  at "the remote ref did not move" main "$base"
  rm -f "$HOME/$rel"; seed_home "$HOME"
  push origin main; passed "control: passes with the pinned scanner back"
}

sc_nodownload() {
  export HOME=$tmp/h-download MARKER=$tmp/s/marker-download NETLOG=$tmp/s/net-download
  mkdir -p "$HOME"
  repo ""
  hk install "$W"
  local irc=$RC
  no_ "install knows the subcommand" said 'unknown command'
  if (( irc != 0 )); then ok_ "no scanner and a bad download: install fails"
  else
    leak k.txt; push origin main; blocked "no scanner and a bad download: the push is blocked"
  fi
  no_ "a downloaded file with the wrong SHA-256 is never executed" [ -e "$MARKER" ]
  seed_home "$HOME"
  must_install "control: installs with the pinned scanner in place"
}

sc_partial() {
  repo ""
  must_install
  local base x y blob; base=$(ref main)
  put a.txt ok; x=$LAST
  direct "$W" "$(line main "$x" "$base")"$'\n'; dpass "control: a readable range passes"
  direct "$W" "$(line main 1234567890123456789012345678901234567890 "$base")"$'\n'
  dblock "a local sha that does not exist is blocked"
  direct "$W" "refs/heads/main"$'\n'; dblock "a ref line that cannot be parsed is blocked"
  put y.txt "unique $(hex 8)"; y=$LAST
  blob=$(git -C "$W" rev-parse "$y:y.txt")
  yes_ "harness: removed a loose object" rm "$W/.git/objects/${blob:0:2}/${blob:2}"
  direct "$W" "$(line main "$y" "$base")"$'\n'; dblock "a partial scan (unreadable object) is blocked"
}

sc_stub() {
  repo ""
  must_install
  local base h; base=$(ref main)
  put a.txt ok
  h=$tmp/h-none; seed_home "$h"
  HOME=$h PATH=/bin:/usr/bin push origin main
  if [[ $RC != 0 ]] && grep -q 'BLOCKED' "$D/err" && grep -q opgate "$D/err"; then ok_ "no opgate anywhere: blocked with a message"
  else bad_ "no opgate anywhere: blocked with a message ($(why))"; fi
  at "the remote ref did not move" main "$base"
  h=$tmp/h-local; seed_home "$h"; mkdir -p "$h/.local/bin"; wrapper "$h/.local/bin/opgate"
  HOME=$h PATH=/bin:/usr/bin push origin main; passed "opgate found at \$HOME/.local/bin"
  at "and the push arrives" main "$LAST"
  put b.txt ok
  h=$tmp/h-link; seed_home "$h"; mkdir -p "$h/.local/bin"
  ln -s "$(cd -- "$(dirname -- "$under_test")" && pwd)/$(basename -- "$under_test")" "$h/.local/bin/opgate"
  HOME=$h PATH=/bin:/usr/bin push origin main
  passed "\$HOME/.local/bin/opgate as a symlink (the README's install) works"
}

sc_worktree() {
  repo ""
  local main=$W base; base=$(ref main)
  git -C "$W" worktree add -q "$D/wt" -b wt
  W=$D/wt
  must_install "install from a linked worktree"
  yes_ "the stub is in the common hooks directory" [ -x "$main/.git/hooks/pre-push" ]
  hk status "$main"; yes_ "status from the main checkout sees it" [ "$RC" = 0 ]
  leak k.txt
  push origin wt; blocked "push from a linked worktree with a token is blocked"
  at "the branch was not created" wt absent
  finding "with the finding" k.txt 3 "$LAST"
  printf '%s:k.txt:github-pat:3\n' "$LAST" >"$W/.betterleaksignore"
  push origin wt; passed "the worktree's own .betterleaksignore is used"
  W=$main; put m.txt ok
  push origin main; passed "the main checkout still pushes"
}

# --- what counts as already on the remote -------------------------------------

# A commit is skipped only when the remote sha of that ref reaches it, or the
# tracking ref of the remote's default branch does (not when the push updates it).

sc_stale() { # a tracking ref the remote no longer backs
  repo ""
  git -C "$W" checkout -q -b feat; leak f.txt
  local bad=$LAST
  git -C "$W" push -q --no-verify origin feat
  git -C "$B" update-ref -d refs/heads/feat # deleted there; no fetch --prune here
  yes_ "harness: the stale tracking ref is there" [ "$(git -C "$W" rev-parse refs/remotes/origin/feat)" = "$bad" ]
  must_install
  push origin feat; blocked "[1] deleted on the remote, stale tracking ref: pushing it again is blocked"
  at "[1] the branch was not recreated" feat absent
  finding "[1] with the finding" f.txt 3 "$bad"
  git -C "$B" update-ref -d refs/heads/feat
  push origin feat:other-name; blocked "[1] the same commit under another branch name is blocked"
  at "[1] the other branch was not created" other-name absent
}

sc_staleforce() { # a stale tracking ref of the default branch itself
  repo ""
  local base; base=$(ref main)
  leak k.txt
  local bad=$LAST
  git -C "$W" push -q --no-verify origin main
  # Someone else rewrites the remote's main; this clone does not fetch.
  git clone -q "$B" "$D/other"
  git -C "$D/other" reset -q --hard "$base"
  git -C "$D/other" commit -q --allow-empty -m rewritten
  git -C "$D/other" push -q --force origin main
  local theirs; theirs=$(ref main)
  yes_ "harness: origin/main is stale and holds the token commit" \
    [ "$(git -C "$W" rev-parse refs/remotes/origin/main)" = "$bad" -a "$theirs" != "$bad" -a "$theirs" != "$base" ]
  must_install
  push --force origin main; blocked "[1] force push over a rewritten main: stale origin/main is not trusted"
  at "[1] the remote ref did not move" main "$theirs"
  finding "[1] with the finding" k.txt 3 "$bad"
  git -C "$B" update-ref refs/heads/main "$base"
  git -C "$W" update-ref refs/remotes/origin/main "$bad"
  push origin main; blocked "[1] main rolled back on the remote: the dropped commit is scanned again"
  at "[1] the remote ref did not move after the roll back" main "$base"
  git -C "$B" update-ref -d refs/heads/main
  git -C "$W" update-ref refs/remotes/origin/main "$bad"
  push origin main; blocked "[1] main deleted on the remote: recreating it is scanned"
  at "[1] main was not recreated" main absent
}

counted() { grep -q "^opgate pre-push: PASS $1 commit(s) scanned" "$D/err"; }

sc_defaultbranch() {
  repo ""
  leak old.txt
  git -C "$W" push -q --no-verify origin main
  must_install
  git -C "$W" checkout -q -b topic; put m.txt one; put n.txt two
  push origin topic; passed "[1] old finding on origin/main: a clean new branch off main passes"
  yes_ "[1] and only the two new commits are counted" counted 2

  repo -trunk # origin/HEAD names the default branch
  git -C "$W" checkout -q -b trunk; leak old.txt
  git -C "$W" push -q --no-verify origin trunk
  git -C "$W" remote set-head origin trunk
  must_install
  git -C "$W" checkout -q -b topic; put m.txt ok
  push origin topic; passed "[1] origin/HEAD -> trunk: trunk's old finding is skipped"
  yes_ "[1] and one commit is counted (trunk)" counted 1

  repo -headwins # main exists, but origin/HEAD says the default is trunk
  git -C "$W" checkout -q -b trunk; put t.txt ok
  git -C "$W" push -q origin trunk
  git -C "$W" remote set-head origin trunk
  git -C "$W" checkout -q main; leak old.txt
  git -C "$W" push -q --no-verify origin main
  must_install
  git -C "$W" checkout -q -b topic; put m.txt ok
  push origin topic; blocked "[1] origin/HEAD -> trunk: origin/main is not the default, its commits are scanned"

  repo -master # no origin/HEAD, no origin/main
  git -C "$W" branch -q -m main master
  git -C "$W" push -q origin master
  git -C "$B" update-ref -d refs/heads/main
  git -C "$W" update-ref -d refs/remotes/origin/main
  leak old.txt
  git -C "$W" push -q --no-verify origin master
  must_install
  git -C "$W" checkout -q -b topic; put m.txt ok
  push origin topic; passed "[1] only origin/master: its old finding is skipped"
  yes_ "[1] and one commit is counted (master)" counted 1
}

sc_mergeup() { # an up-to-date main merged into a branch that is already pushed
  repo ""
  git -C "$W" checkout -q -b feat; put f.txt ok
  git -C "$W" push -q origin feat
  git -C "$W" checkout -q main; leak old.txt
  git -C "$W" push -q --no-verify origin main
  must_install
  git -C "$W" checkout -q feat
  git -C "$W" merge -q --no-ff -m "merge main" main
  push origin feat; passed "[1] merging an up-to-date main into a pushed branch passes"
  yes_ "[1] and only the merge commit is counted" counted 1
}

sc_stacked() {
  repo ""
  git -C "$W" checkout -q -b feature-a; put a.txt ok
  git -C "$W" push -q origin feature-a
  must_install
  git -C "$W" checkout -q -b feature-b; put b.txt ok
  push origin feature-b; passed "[1] a stacked branch over a clean remote branch passes"
  yes_ "[1] and feature-a's commit, not on the default branch, is scanned too" counted 2
}

sc_byurl() {
  repo ""
  leak old.txt
  git -C "$W" push -q --no-verify origin main
  ln -s "$B" "$D/push-alias.git"
  ln -s "$B" "$D/unknown.git"
  git init -q --bare "$D/backup.git"; git -C "$W" remote add backup "$D/backup.git"
  git -C "$W" push -q --no-verify backup main
  git init -q --bare "$D/empty.git"; git -C "$W" remote add empty "$D/empty.git"
  must_install
  git -C "$W" checkout -q -b topic; put m.txt ok
  push "$B" topic; passed "[2] push by origin's URL behaves as a push to origin"
  yes_ "[2] and one commit is counted" counted 1
  git -C "$W" remote set-url --push origin "$D/push-alias.git"
  push "$D/push-alias.git" topic:topic-2; passed "[2] push by origin's push URL too"
  push "$B" topic:topic-3; passed "[2] and by the fetch URL when a push URL is set"
  push "$D/backup.git" topic:topic-4; passed "[2] push by another remote's URL uses that remote"
  push "$D/unknown.git" topic:topic-5; blocked "[2] control: a URL no remote has scans everything"
  at "[2] and nothing arrived" topic-5 absent
  push "$D/empty.git" topic; blocked "[2] control: a remote without the commit does not borrow origin's refs"
}

# --- the canary and a path allowlist -----------------------------------------

path_config() { # <config table> <path regex...> -> <toplevel>/.betterleaks.toml
  local table=$1 p list=''; shift
  for p in "$@"; do list="$list'''$p''', "; done
  printf "[extend]\nuseDefault = true\n\n%s\ndescription = \"t\"\npaths = [%s]\n" "$table" "${list%, }" >"$W/.betterleaks.toml"
}

sc_pathallow() {
  repo ""
  must_install
  local base; base=$(ref main)
  put a.txt ok
  path_config '[allowlist]' '.+'
  direct "$W" "$(line main "$LAST" "$base")"$'\n'; dblock "[3] an allowlist of every path blocks"
  path_config '[[allowlists]]' '.+'
  direct "$W" "$(line main "$LAST" "$base")"$'\n'; dblock "[3] the same in the [[allowlists]] form blocks"
  path_config '[allowlist]' '.+'
  leak k.txt
  push origin main; blocked "[3] and a token does not slip through it"
  at "[3] the remote ref did not move" main "$base"

  repo -narrow
  must_install
  path_config '[allowlist]' 'testdata/'
  leak testdata/fixture.txt
  push origin main; passed "[3] control: a token under the allowlisted testdata/ passes"
  leak src/k.txt
  push origin main; blocked "[3] control: and a token elsewhere is still found"
  finding "[3] with that finding" src/k.txt 3 "$LAST"

  repo -several
  must_install
  path_config '[allowlist]' 'testdata/' 'vendor/' 'node_modules/' '(^|/)fixtures/' '\.lock$'
  put a.txt ok
  push origin main; passed "[3] control: several ordinary narrow paths do not trip the canary"
}

# --- where the hook file may be ------------------------------------------------

refused() { # <label> <install|uninstall> <directory the message has to name>
  hk "$2" "$W"
  if [[ $RC != 0 ]] && said "$3" && ! said 'unknown command'; then ok_ "$1"; else bad_ "$1 ($(why))"; fi
}

sc_hookspath() {
  repo ""
  must_install "harness: a stub to copy"
  cp "$W/.git/hooks/pre-push" "$D/stub" && rm -f "$W/.git/hooks/pre-push"
  # a global core.hooksPath, in a global config of this scenario's own
  cp "$GIT_CONFIG_GLOBAL" "$D/gitconfig"; export GIT_CONFIG_GLOBAL="$D/gitconfig"
  local ext=$D/shared-hooks
  mkdir -p "$ext"; git config --global core.hooksPath "$ext"
  refused "[4] global core.hooksPath: install refuses and names it" install "$ext"
  no_ "[4] and writes nothing there" [ -e "$ext/pre-push" ]
  cp "$D/stub" "$ext/pre-push"; chmod 755 "$ext/pre-push"
  refused "[4] global core.hooksPath: uninstall refuses and names it" uninstall "$ext"
  yes_ "[4] and removes nothing there" cmp -s "$ext/pre-push" "$D/stub"
  git config --global --unset core.hooksPath

  git -C "$W" config core.hooksPath "$ext"
  refused "[4] local core.hooksPath: uninstall refuses and names it" uninstall "$ext"
  yes_ "[4] and the file there stays (local)" cmp -s "$ext/pre-push" "$D/stub"
  # status only reads, so it reports the stub git would really run there
  hk status "$W"
  if [[ $RC == 0 ]] && said "$ext/pre-push"; then ok_ "[4] status with our stub in the outside directory: exit 0, names it"
  else bad_ "[4] status with our stub in the outside directory: exit 0, names it ($(why))"; fi
  git -C "$W" config core.hooksPath "$D/not-yet/hooks"
  refused "[4] outside and not there yet: install refuses and names it" install "$D/not-yet/hooks"
  no_ "[4] and not even the directory is created" [ -e "$D/not-yet" ]
  git -C "$W" config core.hooksPath ../rel-outside
  refused "[4] relative path that leaves the repository: install refuses" install rel-outside
  no_ "[4] and nothing is created (relative)" [ -e "$D/rel-outside" ]
  git -C "$W" config core.hooksPath "$W/.git/missing/../../../escape"
  hk install "$W"; yes_ "[4] a .. escape through a missing directory is refused" [ "$RC" != 0 ]
  no_ "[4] and nothing is written outside" [ -e "$D/escape/pre-push" ]

  repo -own
  git -C "$W" config core.hooksPath "$W/.git/hooks"
  must_install "[4] control: the repository's own .git/hooks by absolute path"
  yes_ "[4] control: the stub is there" [ -x "$W/.git/hooks/pre-push" ]
  hk uninstall "$W"; yes_ "[4] control: and uninstall works there" [ "$RC" = 0 -a ! -e "$W/.git/hooks/pre-push" ]
  ln -s "$W" "$D/link"; git -C "$W" config core.hooksPath "$D/link/.git/hooks"
  must_install "[4] control: the same directory spelled through a symlink"

  repo -wt
  local main=$W
  git -C "$W" worktree add -q "$D/wt" -b wt
  git -C "$W" config core.hooksPath "$main/.git/hooks"
  W=$D/wt
  must_install "[4] control: linked worktree, hooksPath = the main .git/hooks"
  hk uninstall "$W"; yes_ "[4] control: and uninstall from the worktree" [ "$RC" = 0 -a ! -e "$main/.git/hooks/pre-push" ]
  git -C "$main" config --unset core.hooksPath
  must_install "[4] control: linked worktree without core.hooksPath"

  repo -link # regression: a tracked directory that does not exist yet, through a symlink
  ln -s "$W" "$D/link"; git -C "$W" config core.hooksPath .githooks
  W=$D/link
  hk install "$W"; yes_ "[4] regression: relative .githooks through a symlink is refused" [ "$RC" != 0 ]
  hk uninstall "$W"; yes_ "[4] regression: uninstall too" [ "$RC" != 0 ]
  no_ "[4] regression: nothing written" [ -e "$D/work/.githooks" ]
}

sc_edited() { # a hook that starts as ours and holds the user's own lines
  repo ""
  must_install
  local stub=$W/.git/hooks/pre-push v
  cp "$stub" "$D/pristine"
  awk '/^exec /{print "make test"} {print}' "$D/pristine" >"$D/inserted"
  { cat "$D/pristine"; echo 'make test'; } >"$D/appended"
  yes_ "harness: both edits add one line" \
    [ "$(grep -c '^make test$' "$D/inserted")$(grep -c '^make test$' "$D/appended")" = 11 ]
  for v in inserted appended; do
    cp "$D/$v" "$stub"; chmod 755 "$stub"
    hk install "$W"; yes_ "[5] $v line: install refuses" [ "$RC" != 0 ]
    yes_ "[5] $v line: install leaves it byte-identical" cmp -s "$stub" "$D/$v"
    cp "$D/$v" "$stub"; chmod 755 "$stub"
    hk uninstall "$W"; yes_ "[5] $v line: uninstall refuses" [ "$RC" != 0 ]
    yes_ "[5] $v line: uninstall leaves it byte-identical" cmp -s "$stub" "$D/$v"
  done
  cp "$D/pristine" "$stub"; chmod 644 "$stub"
  must_install "[5] control: an unedited stub is installed over"
  yes_ "[5] control: and is executable again" [ -x "$stub" ]
  hk uninstall "$W"; yes_ "[5] control: an unedited stub is removed" [ "$RC" = 0 -a ! -e "$stub" ]
}

# --- status and doctor tell the truth -----------------------------------------

health() { # <label> <0|1 wanted from `hook status`>
  local says=no
  hk status "$W"
  if [[ $RC == "$2" ]]; then ok_ "[6] $1: status exits $2"; else bad_ "[6] $1: status exits $2 ($(why))"; fi
  RC=0; (cd "$W" && bounded 60 "$tmp/bin/opgate" doctor) >"$D/out" 2>"$D/err" </dev/null || RC=$?
  cat "$D/out" "$D/err" >>"$D/all"
  said 'is installed in this repository' && says=yes
  if ! said 'checking the setup'; then bad_ "[6] $1: doctor did not run ($(why))"
  elif [[ "$2/$says" == 0/yes || "$2/$says" == 1/no ]]; then ok_ "[6] $1: doctor says installed = $says"
  else bad_ "[6] $1: doctor says installed = $says"; fi
}

sc_status() {
  export HOME=$tmp/h-status MARKER=$tmp/s/marker-status NETLOG=$tmp/s/net-status
  seed_home "$HOME"
  repo ""
  must_install
  health "all is well" 0
  rm -f "$HOME/$rel"
  health "scanner missing" 1
  printf '#!/bin/sh\n: >"%s"\nexit 0\n' "$MARKER" >"$HOME/$rel"; chmod 755 "$HOME/$rel"
  health "scanner with the wrong SHA-256" 1
  no_ "[6] and the wrong scanner is never executed" [ -e "$MARKER" ]
  rm -f "$HOME/$rel"; seed_home "$HOME"
  chmod 644 "$W/.git/hooks/pre-push"
  health "stub not executable" 1
  chmod 755 "$W/.git/hooks/pre-push"
  health "control: all repaired" 0
}

sc_samerange() { # two refs at one commit, pushed together
  repo ""
  must_install
  put a.txt one; put b.txt two
  git -C "$W" branch twin; git -C "$W" branch other HEAD~1
  push origin main twin other
  passed "[12] three refs over two new commits: allowed"
  yes_ "[12] and each commit is counted once" counted 2
  at "[12] all of them arrived" refs/heads/twin "$LAST"
  leak conf/app.txt
  git -C "$W" branch again
  push origin main again
  blocked "[12] a token in a commit that two refs share"
  finding "[12] is reported" conf/app.txt 3 "$LAST"
  yes_ "[12] as one finding in one commit" said "BLOCKED 1 finding(s) in 1 commit(s)"
}

sc_linked() { # a pre-push that is a link to the user's own file, which holds our stub
  repo ""
  must_install
  local stub=$W/.git/hooks/pre-push mine=$D/shared/pre-push
  mkdir -p "$D/shared"; mv "$stub" "$mine"; cp "$mine" "$D/copy"; ln -s "$mine" "$stub"
  hk status "$W"; yes_ "[16] status is 0: git runs the linked stub" [ "$RC" = 0 ]
  local action
  for action in install uninstall; do
    hk "$action" "$W"
    if [[ $RC != 0 ]] && said 'symbolic link' && said "$stub"; then ok_ "[16] $action refuses and says why"
    else bad_ "[16] $action refuses and says why ($(why))"; fi
    yes_ "[16] the link is still there after $action" [ -L "$stub" ]
    yes_ "[16] and so is the file it points to, after $action" cmp -s "$mine" "$D/copy"
  done
  rm -f "$stub"; ln -s "$D/nowhere" "$stub"
  hk install "$W"; yes_ "[16] a broken link is left alone too" [ -L "$stub" ]
  rm -f "$stub"; must_install "[16] control: installs once the link is gone"
}

sc_gitleaksconfig() { # the scanner does not load a .gitleaks.toml by itself; if it ever does, this turns red
  local kind
  for kind in allow none; do
    repo "-$kind"
    must_install
    if [[ $kind == allow ]]; then write_allow_all "$W/.gitleaks.toml"
    else printf 'title = "own"\n[[rules]]\nid = "nothing"\nregex = "zzzzNOTHINGzzzz"\n' >"$W/.gitleaks.toml"; fi
    git -C "$W" add -A && git -C "$W" commit -qm config
    leak conf/app.txt
    push origin main
    blocked "[14] a .gitleaks.toml ($kind) does not blind the scan"
  done
}

# --- run ---------------------------------------------------------------------
scenarios="install refuse clean bad removed newbranch delete tag tworefs onremote unknownsha url
ignore config canary env merge mergemain scanner nodownload partial stub worktree
stale staleforce defaultbranch mergeup stacked byurl pathallow hookspath edited status
samerange linked gitleaksconfig"

for S in $scenarios; do
  (
    R=$tmp/results/$S
    : >"$R"
    "sc_$S"
    no_values
    echo DONE >>"$R"
  ) >"$tmp/results/$S.log" 2>&1 &
done
wait

pass=0 fail=0
for S in $scenarios; do
  R=$tmp/results/$S
  grep -v '^DONE$' "$R" 2>/dev/null
  p=$(grep -c '^  ok ' "$R" 2>/dev/null); f=$(grep -c '^  FAIL ' "$R" 2>/dev/null)
  pass=$((pass + p)); fail=$((fail + f))
  if ! grep -q '^DONE$' "$R" 2>/dev/null || (( p + f == 0 )); then
    printf '  FAIL %s: did not finish: %s\n' "$S" "$(tail -n 2 "$tmp/results/$S.log" | tr '\n' ' ' | cut -c1-160)"
    fail=$((fail + 1))
  fi
done

# Every scenario except the two with their own download log had the scanner.
if [[ -s "$NETLOG" ]]; then printf '  FAIL a download was attempted although the pinned scanner was there\n'; fail=$((fail + 1))
elif (( pass > 0 )) && [[ -x "$tmp/s/install/work/.git" || -d "$tmp/s/install/work/.git" ]] && grep -q '^  ok   install: install$' "$tmp/results/install"; then
  printf '  ok   nothing was downloaded when the pinned scanner was there\n'; pass=$((pass + 1))
else printf '  FAIL nothing-downloaded not checked: install never succeeded\n'; fail=$((fail + 1))
fi

printf '\n%d passed, %d failed\n' "$pass" "$fail"
(( fail == 0 ))

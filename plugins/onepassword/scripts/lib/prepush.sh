#!/usr/bin/env bash
# `opgate hook`: scan what a push sends for secrets, before it leaves the machine.
#
# This is the layer for secrets in SOURCE CODE. The Claude Code hooks protect the
# model context and know nothing about commits; CI finds a secret only after it is
# on the server. This one runs in git's own pre-push hook, so it covers every
# client: Claude, Codex, a terminal, an editor.
#
# FAIL CLOSED. The scanner's own answer is not enough to call a push clean:
#   - an empty or allow-everything config makes it say "no leaks found", exit 0, so
#     every run first makes it find a random fake token, committed to a file in a
#     throwaway repository, with the same config and the same kind of scan;
#   - a range it cannot read ends in "no leaks found in partial scan", exit 1;
#   - BETTERLEAKS_* and GITLEAKS_* variables replace its config, so it runs with
#     an environment that holds none of the caller's variables.
# `git push --no-verify` is git's own way past a hook, and stays yours to use.

OPGATE_BL_VERSION=1.10.0
OPGATE_BL_LEAK_RC=3
OPGATE_STUB_MARK='# opgate-pre-push v1'

# <platform> -> "<release name> <archive sha256> <binary sha256>". The same pins as
# the knowledge plugin's; a new version is a change of this table, never a lookup.
_bl_pin() {
  case "$1" in
    darwin-arm64) echo "darwin_arm64 91eaea97709d3308c7712574a56260539c65fbd0672711537aa68d566ea630b3 2b65a96778271c636ec161d0afd6cf270c41fbfdc37854ffbad774f02fd20834" ;;
    darwin-x64)   echo "darwin_x64 71b3f30602856e622008c248b1b47b2ba15b227f4a033e8bfdfa05a21ec7d531 9c58dfb6b8a2e2bdbf30c92a2a83bf843360b5f8eadc9b970e5509cf42aa58a2" ;;
    linux-arm64)  echo "linux_arm64 3d7585cbe4f947aef6e31662f65beb5b43b104381a691b6b81b157ebfbb0c02d 6ea841c67fc0681410d2bf2eabbc9f83a80738bbbdcb45eb1c2c62ec303782aa" ;;
    linux-x64)    echo "linux_x64 9d9ad503cd5d80d18a939352266c3fcca52f10da9b83cd5cfe646989b13940fe d9deb306c80b489512bbca87c39bf4b5f529ce1ab43cd8e0aa444c603085db7e" ;;
    *) return 1 ;;
  esac
}

_bl_platform() {
  case "$(uname -s)-$(uname -m)" in
    Darwin-arm64)              echo darwin-arm64 ;;
    Darwin-x86_64)             echo darwin-x64 ;;
    Linux-aarch64|Linux-arm64) echo linux-arm64 ;;
    Linux-x86_64)              echo linux-x64 ;;
    *) return 1 ;;
  esac
}

_sha256() { # <file>
  if command -v shasum >/dev/null 2>&1; then shasum -a 256 -- "$1"; else sha256sum -- "$1"; fi 2>/dev/null | cut -d' ' -f1
}

# Prints the scanner's path. 1 = not there, 2 = there but not the pinned file.
_bl_path() {
  local platform pin path
  platform=$(_bl_platform) && pin=$(_bl_pin "$platform") || return 1
  path="$OPGATE_HOME/betterleaks/$OPGATE_BL_VERSION/$platform/betterleaks"
  [[ -f "$path" && -x "$path" ]] || return 1
  [[ "$(_sha256 "$path")" == "${pin##* }" ]] || return 2
  printf '%s' "$path"
}

_bl_install() {
  _bl_path >/dev/null && return 0
  local platform pin name archive_sha binary_sha dest tmp rc=0
  platform=$(_bl_platform) && pin=$(_bl_pin "$platform") \
    || die "no pinned betterleaks for this platform ($(uname -s)-$(uname -m))"
  read -r name archive_sha binary_sha <<<"$pin"
  dest="$OPGATE_HOME/betterleaks/$OPGATE_BL_VERSION/$platform"
  mkdir -p -- "$dest" && tmp=$(mktemp -d "$dest/.new.XXXXXX") || die "cannot write to $dest"
  info "downloading betterleaks $OPGATE_BL_VERSION ($platform)"
  # Both hashes are checked before anything can run: the archive as downloaded,
  # and the one file taken out of it.
  { curl -fsSL --retry 3 --proto '=https' -o "$tmp/a.tgz" \
      "https://github.com/betterleaks/betterleaks/releases/download/v$OPGATE_BL_VERSION/betterleaks_${OPGATE_BL_VERSION}_$name.tar.gz" \
      && [[ "$(_sha256 "$tmp/a.tgz")" == "$archive_sha" ]] \
      && tar -xzf "$tmp/a.tgz" -C "$tmp" betterleaks \
      && [[ -f "$tmp/betterleaks" && ! -L "$tmp/betterleaks" ]] \
      && [[ "$(_sha256 "$tmp/betterleaks")" == "$binary_sha" ]] \
      && chmod 755 "$tmp/betterleaks" && mv -f -- "$tmp/betterleaks" "$dest/betterleaks"; } || rc=1
  rm -rf -- "$tmp"
  (( rc == 0 )) || die "could not install betterleaks $OPGATE_BL_VERSION: the download failed or its SHA-256 is not the pinned one"
}

# --- the hook file ------------------------------------------------------------

_hook_stub() {
  cat <<STUB
#!/bin/sh
$OPGATE_STUB_MARK: scans what a push sends for secrets. Managed by \`opgate hook install|uninstall\`.
opgate=\$(command -v opgate 2>/dev/null) || opgate=\$HOME/.local/bin/opgate
if [ ! -x "\$opgate" ]; then
  echo "opgate pre-push: BLOCKED opgate is not on PATH and not in ~/.local/bin, so nothing scanned this push" >&2
  exit 1
fi
exec "\$opgate" hook pre-push "\$@"
STUB
}

_hook_is_ours() { # <file>: our mark opens its second line
  local second
  [[ -f "$1" && -r "$1" ]] || return 1
  { IFS= read -r second && IFS= read -r second; } <"$1" || return 1
  [[ "$second" == "$OPGATE_STUB_MARK"* ]]
}

# Ours and unedited, so replacing or removing it loses nothing. A link is the user's own
# arrangement, whatever it points at.
_hook_is_untouched() { [[ ! -L "$1" ]] && _hook_is_ours "$1" && _hook_stub | cmp -s - "$1"; }

_hook_refuse() { # <file>
  if [[ -L "$1" ]]; then
    die "$1 is a symbolic link, so it was left alone. Delete the link if you want opgate's own file there, then run this again."
  fi
  if _hook_is_ours "$1"; then
    die "$1 is opgate's hook with changes of yours. It was left alone; move them out, delete the file, then run this again."
  fi
  die "$1 exists and is not opgate's. It was left alone; call \`opgate hook pre-push \"\$@\"\` from it instead."
}

_abs_dir() { (cd -- "$1" 2>/dev/null && pwd -P); }

# Prints the hooks directory git uses for the repository at <dir>. With "write" it dies
# unless that directory is this repository's own: a tracked one belongs to the project,
# and one outside (a global core.hooksPath) runs for other repositories too.
_hooks_dir() { # <dir> [write]
  local top common hooks real
  top=$(git -C "$1" rev-parse --show-toplevel 2>/dev/null) && [[ -n "$top" ]] || die "not a git work tree: $1"
  common=$(git -C "$top" rev-parse --path-format=absolute --git-common-dir) || die "cannot read the repository at $top"
  hooks=$(git -C "$top" rev-parse --path-format=absolute --git-path hooks) || die "cannot read the repository at $top"
  top=$(_abs_dir "$top"); common=$(_abs_dir "$common")
  real=$(_abs_dir "$hooks") || real="$hooks"
  case "${2:-}:$real/" in
    :*|write:"$common"/*) ;;
    write:"$top"/*) die "this repository keeps its own hooks in ${real#"$top"/} (core.hooksPath).
       Nothing was written there. Add this line to its pre-push instead: opgate hook pre-push \"\$@\"" ;;
    *) die "core.hooksPath points outside this repository: $real
       Other repositories may use it, so nothing was changed there. Add this line to its pre-push yourself: opgate hook pre-push \"\$@\"" ;;
  esac
  printf '%s' "$real"
}

_hook_install() { # <dir>
  local hooks file tmp
  hooks=$(_hooks_dir "$1" write) || exit 1
  file="$hooks/pre-push"
  if [[ -e "$file" || -L "$file" ]] && ! _hook_is_untouched "$file"; then _hook_refuse "$file"; fi
  _bl_install
  mkdir -p -- "$hooks" && tmp=$(mktemp "$hooks/.pre-push.XXXXXX") || die "cannot write to $hooks"
  _hook_stub >"$tmp" && chmod 755 "$tmp" && mv -f -- "$tmp" "$file" || { rm -f -- "$tmp"; die "cannot write $file"; }
  ok "pre-push secret scan installed: $file"
}

_hook_uninstall() { # <dir>
  local file; file="$(_hooks_dir "$1" write)/pre-push" || exit 1
  if [[ ! -e "$file" && ! -L "$file" ]]; then info "no pre-push hook in $(dirname -- "$file")"; return 0; fi
  _hook_is_untouched "$file" || _hook_refuse "$file"
  rm -f -- "$file" && ok "removed $file"
}

_hook_status() { # <dir>: 0 only when a push from here is really scanned
  local file rc=0; file="$(_hooks_dir "$1")/pre-push" || exit 1
  if ! _hook_is_ours "$file"; then
    if [[ -e "$file" ]]; then bad "another tool's pre-push hook: $file"; else bad "not installed: $file"; fi
    return 1
  fi
  if [[ ! -x "$file" ]]; then bad "not executable, so git ignores it: $file → opgate hook install"; return 1; fi
  ok "installed: $file"
  _bl_path >/dev/null || rc=$?
  case $rc in
    0) ok "scanner: betterleaks $OPGATE_BL_VERSION" ;;
    2) bad "the scanner is not the pinned file, so every push is blocked → opgate hook install"; return 1 ;;
    *) bad "the scanner is missing, so every push is blocked → opgate hook install"; return 1 ;;
  esac
}

# --- the scan -----------------------------------------------------------------

_pp_tmp=""
_pp_blocked() { printf 'opgate pre-push: BLOCKED %s\n' "$*" >&2; exit 1; }
_pp_say() { printf '  %s\n' "$*" >&2; }

_pp_scan() { # <scanner> <mode> <args...>; stdin passes through
  local bin="$1" rc=0; shift
  ( cd -- "$_pp_tmp/empty" && exec env -i PATH="$PATH" HOME="$_pp_tmp/empty" LC_ALL=C GIT_NO_REPLACE_OBJECTS=1 \
      GIT_CONFIG_NOSYSTEM=1 "$bin" "$@" --redact --no-banner --no-color --exit-code "$OPGATE_BL_LEAK_RC" \
      --report-format json --report-path "$_pp_tmp/report.json" ) >"$_pp_tmp/log" 2>&1 || rc=$?
  return "$rc"
}

_pp_canary() ( # <dir>: a repository with one commit that holds a random fake token
  export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null HOME="$_pp_tmp/empty"
  export GIT_AUTHOR_NAME=opgate GIT_AUTHOR_EMAIL=opgate@example.invalid
  export GIT_COMMITTER_NAME=opgate GIT_COMMITTER_EMAIL=opgate@example.invalid
  mkdir -p "$1/src" && git init -q --template= "$1" \
    && printf 'token = gh%s_%s\n' p "$(od -An -tx1 -N18 /dev/urandom | tr -d ' \n')" >"$1/src/opgate-canary.txt" \
    && git -C "$1" add -A && git -C "$1" -c commit.gpgsign=false commit -q -m canary
) >/dev/null 2>&1

# The configured remote a push goes to: git gives its name, or the bare URL for
# `git push <url>`, which can still be a remote we know.
_pp_remote() { # <top> <remote> <url>
  local name url
  while IFS= read -r name; do
    [[ -n "$name" ]] || continue
    if [[ "$name" == "$2" ]]; then printf '%s' "$name"; return 0; fi
  done <<<"$(git -C "$1" remote 2>/dev/null)"
  while IFS= read -r name; do
    [[ -n "$name" ]] || continue
    while IFS= read -r url; do
      if [[ -n "$url" && ( "$url" == "$2" || "$url" == "${3:-}" ) ]]; then printf '%s' "$name"; return 0; fi
    done <<<"$(git -C "$1" remote get-url --all "$name" 2>/dev/null; git -C "$1" remote get-url --push --all "$name" 2>/dev/null)"
  done <<<"$(git -C "$1" remote 2>/dev/null)"
}

# The tracking ref of the remote's default branch.
_pp_default_ref() { # <top> <remote name>
  local ref
  ref=$(git -C "$1" symbolic-ref -q "refs/remotes/$2/HEAD" 2>/dev/null) || ref=""
  for ref in "$ref" "refs/remotes/$2/main" "refs/remotes/$2/master"; do
    if [[ -n "$ref" ]] && git -C "$1" rev-parse -q --verify "$ref^{commit}" >/dev/null 2>&1; then printf '%s' "$ref"; return 0; fi
  done
}

_hook_pre_push() { # <remote> <url>, git's ref lines on stdin
  local remote="${1:-}" top bin rc=0
  # git exports these to a hook; from a linked worktree they would redirect every
  # git call below.
  unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_PREFIX GIT_OBJECT_DIRECTORY GIT_COMMON_DIR
  export GIT_NO_REPLACE_OBJECTS=1
  top=$(git rev-parse --show-toplevel 2>/dev/null) && [[ -n "$top" ]] || _pp_blocked "not inside a git work tree"

  # Commits the remote already has are not this push's doing, and reporting them again
  # on every merge of main is how a hook gets removed. Two things say what it has: the
  # sha git reports for the ref being updated, and our copy of its default branch. Other
  # tracking refs are not asked: they keep a branch the remote deleted, which is how a
  # commit taken off the remote for its secret would go back up unscanned.
  local name="" base=""
  name=$(_pp_remote "$top" "$remote" "${2:-}")
  [[ -z "$name" ]] || base=$(_pp_default_ref "$top" "$name")

  local lref lsha rref rsha extra n commits=0 any=0 range shas="" seen=$'\n'
  local -a ranges=() not=()
  while read -r lref lsha rref rsha extra || [[ -n "${lref:-}" ]]; do
    [[ -n "$lref" ]] || continue
    [[ "$lsha" =~ ^[0-9a-f]{40,64}$ && "$rsha" =~ ^[0-9a-f]{40,64}$ && -z "$extra" ]] \
      || _pp_blocked "cannot read a ref line git sent"
    any=1
    [[ "$lsha" =~ ^0+$ ]] && continue
    not=()
    if [[ -n "$base" && "$rref" != "refs/heads/${base#"refs/remotes/$name/"}" ]]; then not+=("$base"); fi
    if ! [[ "$rsha" =~ ^0+$ ]] && git -C "$top" cat-file -e "$rsha^{commit}" 2>/dev/null; then not+=("$rsha"); fi
    (( ${#not[@]} )) && not=(--not "${not[@]}")
    # Two refs at one commit are one range: scanned once, and its commits counted once.
    range="$lsha${not[*]+ ${not[*]}}"
    [[ "$seen" != *$'\n'"$range"$'\n'* ]] || continue
    seen+="$range"$'\n'
    n=$(git -C "$top" rev-list "$lsha" ${not[@]+"${not[@]}"} -- 2>/dev/null) \
      || _pp_blocked "cannot read the commits of $lref"
    [[ -n "$n" ]] || continue
    shas+="$n"$'\n'
    ranges+=("$range")
  done
  commits=$(printf '%s' "$shas" | sort -u | grep -c .) || commits=0
  if (( ${#ranges[@]} == 0 )); then
    if (( any )); then printf 'opgate pre-push: PASS no new commits\n' >&2
    else printf 'opgate pre-push: PASS nothing to push\n' >&2; fi
    return 0
  fi

  bin=$(_bl_path) || rc=$?
  case $rc in
    0) ;;
    2) _pp_blocked "the scanner's SHA-256 is not the pinned one; it was not run. Reinstall it: opgate hook install" ;;
    *) _pp_blocked "the scanner is not installed. Run: opgate hook install" ;;
  esac
  command -v jq >/dev/null 2>&1 || _pp_blocked "jq is not on PATH, so the scan's report cannot be read"

  _pp_tmp=$(mktemp -d "${TMPDIR:-/tmp}/opgate-push.XXXXXX") || _pp_blocked "no temporary directory"
  trap 'rm -rf -- "$_pp_tmp"' EXIT
  mkdir "$_pp_tmp/empty"
  local -a config=()
  [[ -e "$top/.betterleaks.toml" ]] && config=(--config "$top/.betterleaks.toml")

  # The canary: same binary, same config, same scan, a token nobody has seen before. In
  # a commit, because on stdin it has no path and an allowlist of every path misses it.
  _pp_canary "$_pp_tmp/canary" || _pp_blocked "cannot build the scanner's self-test"
  rc=0
  _pp_scan "$bin" git "$_pp_tmp/canary" --log-opts="--diff-merges=remerge HEAD" ${config[@]+"${config[@]}"} </dev/null || rc=$?
  (( rc == OPGATE_BL_LEAK_RC )) || _pp_blocked "the scanner did not find a planted GitHub token, so its \"clean\" means nothing. Check .betterleaks.toml ([extend] useDefault = true)"

  local found=0
  : >"$_pp_tmp/findings"
  for range in "${ranges[@]}"; do
    rc=0
    rm -f -- "$_pp_tmp/report.json"
    # remerge shows what a merge commit itself changed: plain `git log -p` shows
    # nothing for merges, so a token added while resolving a conflict was missed,
    # and first-parent would report everything the merged branch brought in.
    _pp_scan "$bin" git "$top" --log-opts="--diff-merges=remerge $range" -i "$top" ${config[@]+"${config[@]}"} </dev/null || rc=$?
    if (( rc != 0 && rc != OPGATE_BL_LEAK_RC )) || grep -qi 'partial scan' "$_pp_tmp/log"; then
      _pp_blocked "the scan did not finish (scanner exit $rc), so this push is unchecked"
    fi
    n=$(jq -r 'if type == "array" then length else "bad" end' "$_pp_tmp/report.json" 2>/dev/null) || n=bad
    [[ "$n" =~ ^[0-9]+$ ]] || _pp_blocked "the scanner's report cannot be read"
    if (( (rc == 0) != (n == 0) )); then _pp_blocked "the scanner's exit code and report disagree"; fi
    (( n )) || continue
    found=1
    jq -r '.[] | [.RuleID, "\(.File):\(.StartLine)", .Commit[0:7], .Fingerprint] | map(gsub("[[:cntrl:]]"; "?")) | join("\u001f")' \
      "$_pp_tmp/report.json" >>"$_pp_tmp/findings" || _pp_blocked "the scanner's report cannot be read"
  done

  if (( found )); then
    local rule where commit print
    printf '\nopgate found secrets in the commits of this push (values are not shown):\n' >&2
    sort -u "$_pp_tmp/findings" | while IFS=$'\x1f' read -r rule where commit print; do
      _pp_say "$rule  $where  commit $commit"
      _pp_say "    fingerprint: $print"
    done
    _pp_say ""
    _pp_say "Real secret: rotate it if it was ever shared, then take it out of the commit that added it"
    _pp_say "(amend or rebase; a later commit that deletes it does not remove it from the history)."
    _pp_say "False positive: add its fingerprint as a line of .betterleaksignore."
    _pp_blocked "$(sort -u "$_pp_tmp/findings" | grep -c .) finding(s) in $commits commit(s)"
  fi
  printf 'opgate pre-push: PASS %s commit(s) scanned\n' "$commits" >&2
}

cmd_hook() {
  local action="${1:-}"; (( $# )) && shift
  case "$action" in
    pre-push) _hook_pre_push "$@"; return ;;
    install|uninstall|status)
      (( $# <= 1 )) || die "opgate hook $action takes one directory"
      case "${1:-}" in -h|--help) usage; exit 0 ;; -*) die "opgate hook $action: unknown argument '$1'" ;; esac
      [[ -d "${1:-.}" ]] || die "no such directory: $1"
      "_hook_$action" "${1:-.}" ;;
    -h|--help) usage ;;
    *) die "usage: opgate hook install|uninstall|status [DIR]" ;;
  esac
}

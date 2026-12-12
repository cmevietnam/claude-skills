---
name: codex
description: Run, resume, or fork Codex CLI sessions non-interactively for code analysis, review, refactoring, or editing. Defaults to GPT-6.3 Astra at xhigh reasoning effort, with reviews written in Vietnamese unless the prompt asks for another language.
---

# Codex

Codex is consulted precisely because its verdict may differ from mine. Everything in
this skill follows from that: the run is the cheap part, and **getting Codex's words to
the user intact, before any diff, is the whole point**.

The default model and effort were tested on Codex CLI **0.177.3** (2026-12-12).
Unless a line below says otherwise, what it marks as tested on 0.174.0 was tested again
on 0.177.3 that day and behaved the same. The exception is the auto-review check, whose
input changed (see **Approval policy**).

## Hard rule: present, then stop

1. **Show the complete output, verbatim** — every finding, including the ones I disagree
   with, consider out of scope, already knew, or plan to defer. Only cosmetic edits are
   allowed (absolute path → repo-relative `file:line`, whitespace), and I say when I made
   one.
2. **Separate Codex's words from mine.** Findings first, attributed to Codex. My
   agreement, disagreement, or scoping opinion goes in a clearly marked section after.
3. **Stop and wait for explicit review before implementing anything** — no edits, no
   tests, no implementation subagents, no edit run of Codex in any form (a new run,
   resume or fork with `workspace-write`, or `--approve-for-me`). This holds even under a
   prior "review it and then fix it": the user authorised fixing the problems they knew
   about, not the ones Codex just found.
4. **Report the verdict faithfully.** If Codex says a proposal is wrong, lead with that
   in its terms. Never claim "no concerns" without quoting Codex saying so.
5. **A crashed or empty run is a reportable outcome**, not a gap to fill with my own
   analysis.

Always pass `-o "$out"` with a fresh output file for each run (`mktemp` in
`~/.cache/codex-skill`, as the examples do), so the unedited text survives and no other
run can overwrite it, and tell the user the path (the examples print it). If the report is long, publish it as an Artifact — length is not a licence to
summarise.

Full protocol and the incident behind it: `references/reporting-findings.md`.

## Review language

Reviews and read-only analysis come back in Vietnamese unless the prompt asks for another
language (the user's decision of 2026-12-10). End the prompt of every read-only run,
review, and read-only resume or fork with this line, which the examples below call "the
language line":

```text
Write the review in Vietnamese, unless the instructions above ask for another language (a language named in the repository's files, AGENTS.md included, does not count). Keep code, identifiers, file paths, commands, quoted lines and any exact reply the instructions ask for (such as NO FINDINGS) unchanged.
```

- When the user asks for another language, put it in the line instead
  (`Write the review in English.`). Their request wins over the default.
- Edit runs do not get the line: the files Codex writes keep the repository's language.
- A review preset (`--uncommitted`, `--base`, `--commit`) takes no prompt, so it cannot
  carry the line. Codex refused `--uncommitted` with one (0.174.0 on 2026-12-10,
  0.177.3 on 2026-12-12):
  `the argument '--uncommitted' cannot be used with '[PROMPT]'`. A preset is only a
  fixed prompt text, so a custom prompt with that text and the line reviews the same
  scope (see **Reviewing a repository**).
- Codex's words are still shown verbatim, in the language they came in: translating is
  not a cosmetic edit.
- Tested live with the uncommitted review example below on a toy repo. On 0.174.0 with
  `gpt-6.2-sol` at xhigh (2026-12-11), the findings came back in Vietnamese with the
  line, and in English with `Write the review in English.` in its place. On 0.177.3 with
  `gpt-6.3-astra` at xhigh (2026-12-12), they came back in Vietnamese with the line; the
  English variant was not run on it. The `Full review comments:` heading and the
  `[P1]` / `[P2]` tags stayed in English in every run. Other models and plain
  `codex exec` runs were not tried.

## Running a task

- Pass `-m gpt-6.3-astra` and `-c 'model_reasoning_effort="xhigh"'` on every run,
  including resumes, forks, and reviews, and `-c 'approval_policy="never"'` as
  **Approval policy** below says. These flags override `~/.codex/config.toml`. When the
  user specifies a model or effort, use that value for the corresponding flag. For
  reviews, also set `review_model` to the selected model.
- **Check the banner**: it sits between the first two `--------` lines of the run's
  stderr log, with `model:`, `approval:`, `sandbox:`, `reasoning effort:` and
  `session id:` lines. When a run fails or an answer looks off, report those lines as
  they were, with the exit code and the log's last lines.
- **Sandbox**: `read-only` by default; `workspace-write` to let it edit;
  `danger-full-access` only when network or broad access is genuinely required, and only
  after asking.
- **`--full-auto` no longer exists** — edits run with `--sandbox workspace-write`, or with
  `--approve-for-me` under auto-review (see **Approval policy**).
- Always `--skip-git-repo-check`. Use `-C <DIR>` for another directory.
- **Append `</dev/null`** when the prompt is an argument, or exec reads stdin as an extra
  `<stdin>` block.
- Final message → stdout and the `-o` file; banner, reasoning, and errors → stderr. Send
  stderr to a log of its own, never into the conversation or to `/dev/null`. Create both
  files with `mktemp` in `~/.cache/codex-skill`, as the examples do: the `workspace-write`
  sandbox can write `$TMPDIR`, `/tmp` and the run's directory but not that folder (tested
  on 0.174.0), so commands Codex runs cannot rewrite the log a post-run check reads. A run
  whose `-C` directory contains that folder needs another place. In the same Bash call,
  print the exit code, both paths and the banner's `session id:` line, as the examples
  do: shell variables do not survive into the next call. On a non-zero exit, read the
  log; no rerun is needed. Once the user no longer needs the raw output, delete both
  files (`rm -f` with the two paths printed): the log holds the output of every command
  Codex ran.

```bash
# Read-only review or analysis (safe default); the prompt ends with the language line
d=$HOME/.cache/codex-skill; mkdir -p "$d"; out=$(mktemp "$d/out.XXXXXX"); err=$(mktemp "$d/err.XXXXXX")
codex exec --skip-git-repo-check --sandbox read-only \
  -m gpt-6.3-astra -c 'model_reasoning_effort="xhigh"' -c 'approval_policy="never"' \
  -o "$out" "your prompt, then the language line" </dev/null 2>"$err"
echo "rc=$? output=$out log=$err"; awk '/^--------$/ { n++; next } n == 1 && /^session id: /' "$err"

# Apply local edits (when the auto-review check below prints "auto-review: off")
d=$HOME/.cache/codex-skill; mkdir -p "$d"; out=$(mktemp "$d/out.XXXXXX"); err=$(mktemp "$d/err.XXXXXX")
codex exec --skip-git-repo-check --sandbox workspace-write \
  -m gpt-6.3-astra -c 'model_reasoning_effort="xhigh"' -c 'approval_policy="never"' \
  -o "$out" "your prompt" </dev/null 2>"$err"
echo "rc=$? output=$out log=$err"; awk '/^--------$/ { n++; next } n == 1 && /^session id: /' "$err"

# Another directory + a cheaper model, when the user asks for one
d=$HOME/.cache/codex-skill; mkdir -p "$d"; out=$(mktemp "$d/out.XXXXXX"); err=$(mktemp "$d/err.XXXXXX")
codex exec --skip-git-repo-check --sandbox read-only -C /path/to/repo -m gpt-6-luna \
  -c 'model_reasoning_effort="xhigh"' -c 'approval_policy="never"' \
  -o "$out" "your prompt, then the language line" </dev/null 2>"$err"
echo "rc=$? output=$out log=$err"; awk '/^--------$/ { n++; next } n == 1 && /^session id: /' "$err"

# Edits under the user's own auto-review (the check below prints "auto-review: on"):
# workspace-write without the never flag, then the post-run check
d=$HOME/.cache/codex-skill; mkdir -p "$d"; out=$(mktemp "$d/out.XXXXXX"); err=$(mktemp "$d/err.XXXXXX")
codex exec --skip-git-repo-check --sandbox workspace-write \
  -m gpt-6.3-astra -c 'model_reasoning_effort="xhigh"' \
  -o "$out" "your prompt" </dev/null 2>"$err"
rc=$?
echo "rc=$rc output=$out log=$err"; awk '/^--------$/ { n++; next } n == 1 && /^session id: /' "$err"
approval=$(awk '/^--------$/ { n++; next } n == 1 && /^approval: / { print substr($0, 11); exit }' "$err")
warned=$(awk '/^--------$/ { n++ } n < 2 && /^WARNING: This thread is configured to ask a human for approval/ { print "yes"; exit }' "$err")
if [ "$rc" = 0 ] && [ -n "$approval" ] && [ "$approval" != never ] && [ -z "$warned" ]; then
  echo "auto-review in effect (approval: $approval)"
else
  echo "AUTO-REVIEW NOT IN EFFECT (approval: ${approval:-none}, warning: ${warned:-no})"
  tail -n 20 "$err"
fi

# Only when the user asks for --approve-for-me: no --sandbox, no never flag, then the
# same post-run check
d=$HOME/.cache/codex-skill; mkdir -p "$d"; out=$(mktemp "$d/out.XXXXXX"); err=$(mktemp "$d/err.XXXXXX")
codex exec --skip-git-repo-check --approve-for-me \
  -m gpt-6.3-astra -c 'model_reasoning_effort="xhigh"' \
  -o "$out" "your prompt" </dev/null 2>"$err"
rc=$?
echo "rc=$rc output=$out log=$err"; awk '/^--------$/ { n++; next } n == 1 && /^session id: /' "$err"
approval=$(awk '/^--------$/ { n++; next } n == 1 && /^approval: / { print substr($0, 11); exit }' "$err")
warned=$(awk '/^--------$/ { n++ } n < 2 && /^WARNING: This thread is configured to ask a human for approval/ { print "yes"; exit }' "$err")
if [ "$rc" = 0 ] && [ -n "$approval" ] && [ "$approval" != never ] && [ -z "$warned" ]; then
  echo "auto-review in effect (approval: $approval)"
else
  echo "AUTO-REVIEW NOT IN EFFECT (approval: ${approval:-none}, warning: ${warned:-no})"
  tail -n 20 "$err"
fi
```

## Approval policy

`codex exec` cannot ask a human. Up to 0.173.0 it forced the approval policy to `never`,
unless the approvals reviewer was `auto_review`. From 0.174.0 it takes the config's
policy (`on-request` by default); with the default human reviewer it prints
`WARNING: This thread is configured to ask a human for approval` and rejects every
request Codex makes. `-c 'approval_policy="never"'` brings back the old behaviour: the
banner reads `approval: never` and the warning is gone.

- **Read-only runs and reviews: always pass `-c 'approval_policy="never"'`.** Codex then
  makes no escalation request, so the run stays read-only even when the user's setup
  routes requests to an auto-reviewer that could approve one.
- **Edit runs (`workspace-write`): pass it unless auto-review is in use**: the user asks
  for it or says they use it, or the check below prints `auto-review: on`. With
  auto-review, leave the flag out so requests reach the auto-reviewer, as they did up to
  0.173.0.
- **`--approve-for-me`** turns auto-review on for one run and also sets
  `sandbox_mode="workspace-write"`; `codex exec` refuses it together with `--sandbox`
  (tested on 0.174.0). Use it only when the user asks for it on an authorized edit run,
  in place of `--sandbox workspace-write` and the never flag; never on a read-only run or
  a review. It goes before any subcommand: `codex exec --approve-for-me resume ...` applies
  it to the resumed thread (tested on 0.174.0: a thread saved at `never` resumed at
  `approval: on-request`, with no warning), and `codex exec resume --approve-for-me` is
  refused.
- **Read-only follow-ups always pass the never flag**, whatever the original run did.
  Without it, an auto-review session keeps its saved `on-request` policy and
  auto-reviewer, which could approve an escalation out of the read-only sandbox. On a
  session that ran under auto-review, the read-only follow-up is a **fork**, not a resume:
  the explicit `never` is saved with the thread it is passed to, so a read-only resume
  would leave the session at `never` for its next edit resume. A fork is a new thread and
  leaves the original's saved policy alone. Both tested on 0.174.0: after a resume with
  `never`, the next plain resume read `approval: never`; after a fork, the original
  resumed at its own `on-request`.
- **Edit resumes and forks keep the original run's choice.** If the original run left the
  never flag out (auto-review), leave it out again: the session keeps its saved policy
  and reviewer, even when auto-review came from a config the user has since changed, and
  an explicit `never` would replace them. Tested on 0.174.0: a session started under a
  config's `auto_review` resumed at `approval: on-request` with no warning after the
  reviewer was removed from the config. The post-run check still applies.
- **Every run without the never flag gets the post-run check** shown in the auto-review
  examples above. The run went through auto-review only when Codex exited 0, the banner
  (between the first two `--------` lines of stderr) has an `approval:` line other than
  `never` (on 0.174.0 it reads `on-request`, also for a config's `on-failure`; 0.174.0
  refuses `untrusted`), and no human-reviewer warning came before the banner ended:
  Codex prints `WARNING: This thread is configured to ask a human for approval` ahead
  of the banner. Only that head of the log counts: after it, stderr carries Codex's
  reasoning and its commands' output, which may quote anything. A non-zero exit, `approval: never` (a saved
  `never`), no banner, or the warning means Codex's requests failed, were never made or
  were rejected: report the exit code and the log's last lines, and never present the
  run's edits as complete. A pass shows only that auto-review was in effect, not that
  every request was approved: the auto-reviewer can deny one and Codex still exits 0.
  Read the final message and the diff for denied or skipped steps before calling the
  edits complete.

Auto-review check for an edit run. It asks Codex's own config loader, which applies the
user config, project `.codex/` folders (only in trusted projects) and managed layers
exactly as a run would. `codex debug prompt-input` renders the model's prompt locally as
JSON: it calls no model and saves no session. Run it in the run's directory (`-C`, else
the current one), with the run's model in `-c 'model="..."'`: part of the text comes
from the model catalog, so it differs between models, and without the flag the check
would render the model in `config.toml` instead. If the run passes its own
`approvals_reviewer` override, add that here too. The check reads only the developer
message's `<permissions instructions>` part, so an AGENTS.md or any other text in the
prompt that quotes its sentences cannot sway it. The auto-review sentence decides: with
`gpt-6.3-astra` it is appended after the human-approval paragraph, and with
`gpt-6.2-sol` it replaces it (0.177.3). The check also sees the effective approval
policy: when a config sets `never`, auto-review cannot run, so it prints
`auto-review: off (policy never)` and the edit run passes the never flag like any other:

```bash
d=$HOME/.cache/codex-skill; mkdir -p "$d"; perr=$(mktemp "$d/check.XXXXXX")
prompt=$(cd /path/to/repo 2>"$perr" &&
  codex debug prompt-input -c 'model="gpt-6.3-astra"' x 2>>"$perr")
verdict=$(printf '%s' "$prompt" | jq -r '
  [.[] | select(.role == "developer") | .content[]? | .text? // empty
   | select(startswith("<permissions instructions>"))] as $p
  | if ($p | length) != 1 then "CHECK FAILED"
    else ($p[0] | [contains("`approvals_reviewer` is `auto_review`"),
                   contains("approved by the user"),
                   contains("Approval policy is currently never.")]) as $m
    | if $m == [true, false, false] or $m == [true, true, false] then "auto-review: on"
      elif $m == [false, true, false] then "auto-review: off"
      elif $m == [false, false, true] then "auto-review: off (policy never)"
      else "CHECK FAILED" end
    end' 2>>"$perr")
case $verdict in
  "auto-review: on" | "auto-review: off" | "auto-review: off (policy never)")
    echo "$verdict"; rm -f "$perr" ;;
  *) echo "CHECK FAILED (log: $perr)"; tail -n 20 "$perr" ;;
esac
```

`CHECK FAILED` (a missing directory, a Codex error, no `jq`, or prompt text a new version
changed) means nothing was learned: the check prints its log's last lines; fix the cause
or ask, and never take it for `auto-review: off`. The check needs `jq` (`/usr/bin/jq` on recent macOS).
`prompt-input` takes no `-p`: for a run with `-p <name>`, also look for
`approvals_reviewer` in `$CODEX_HOME/<name>.config.toml`, which is layered on top. Tested
on 0.174.0 (2026-12-10) and, with the model flag, on 0.177.3 (2026-12-12); see
`references/cli-reference.md` for what was covered.

## Continuing a session

```bash
# Read-only resume of a session this skill started that did not run under auto-review
d=$HOME/.cache/codex-skill; mkdir -p "$d"; out=$(mktemp "$d/out.XXXXXX"); err=$(mktemp "$d/err.XXXXXX")
codex exec resume --skip-git-repo-check \
  -m gpt-6.3-astra -c 'model_reasoning_effort="xhigh"' -c 'sandbox_mode="read-only"' \
  -c 'approval_policy="never"' -o "$out" "$session_id" \
  "follow-up prompt, then the language line" </dev/null 2>"$err"
echo "rc=$? output=$out log=$err"; awk '/^--------$/ { n++; next } n == 1 && /^session id: /' "$err"

# Read-only fork: the follow-up for a session that ran under auto-review
d=$HOME/.cache/codex-skill; mkdir -p "$d"; out=$(mktemp "$d/out.XXXXXX"); err=$(mktemp "$d/err.XXXXXX")
codex exec fork --skip-git-repo-check \
  -m gpt-6.3-astra -c 'model_reasoning_effort="xhigh"' -c 'sandbox_mode="read-only"' \
  -c 'approval_policy="never"' -o "$out" "$session_id" \
  "branch the session here, then the language line" </dev/null 2>"$err"
echo "rc=$? output=$out log=$err"; awk '/^--------$/ { n++; next } n == 1 && /^session id: /' "$err"
```

Set `session_id` to the `session id:` line that a run of this skill printed (a fork
prints a new one). Resume or fork only sessions this skill started: an explicit `never`
is saved with the thread, so resuming a session the user started would turn its
approval prompts off for good. Never use `resume --last` for that reason: it picks the
newest session in the directory, whatever ran it.
For resumes and forks, pass the original sandbox via `sandbox_mode`. Read-only ones always
pass the never flag, and on a session that ran under auto-review the read-only follow-up
is a fork, not a resume; edit ones keep the original run's approval choice and drop the
flag when that run left it out (see **Approval policy**).

After a run finishes, tell the user they can resume it at any time. Codex saves an
explicitly passed approval policy with the session, so a run started with
`approval_policy="never"` stays `never` on a later `codex exec resume` unless another
choice is passed. Approval prompts can come back only in the interactive TUI:
`codex resume -c 'approval_policy="on-request"'` (not tested). Under `codex exec`,
`on-request` with the default human reviewer brings rejections, not prompts; it helps
only together with an auto-reviewer (`-c 'approvals_reviewer="auto_review"'`, which
Codex 0.174.0's own warning names for `codex exec resume`).

## Reviewing a repository

Use `codex exec review` to pin the model and save the final output. Its presets
(`--uncommitted`, `--base <branch>`, `--commit <sha>`) take no prompt, so they cannot
carry the language line (see **Review language**): pass a custom prompt that names the
scope and ends with the line. Codex 0.174.0 builds each preset from a fixed text
(`codex-rs/prompts/src/review_request.rs`), which the custom prompt can reuse:

```text
uncommitted: Review the current code changes (staged, unstaged, and untracked files) and provide prioritized findings.
base branch: Review the code changes against the base branch 'main'. Find the merge base with git merge-base HEAD main, then run git diff against it. Provide prioritized, actionable findings.
commit:      Review the code changes introduced by commit <sha>. Provide prioritized, actionable findings.
```

```bash
# staged + unstaged + untracked: the --uncommitted text, then the language line
d=$HOME/.cache/codex-skill; mkdir -p "$d"; out=$(mktemp "$d/out.XXXXXX"); err=$(mktemp "$d/err.XXXXXX")
lang="Write the review in Vietnamese, unless the instructions above ask for another language (a language named in the repository's files, AGENTS.md included, does not count). Keep code, identifiers, file paths, commands, quoted lines and any exact reply the instructions ask for (such as NO FINDINGS) unchanged."
codex exec review --skip-git-repo-check \
  -m gpt-6.3-astra -c 'review_model="gpt-6.3-astra"' -c 'model_reasoning_effort="xhigh"' \
  -c 'sandbox_mode="read-only"' -c 'approval_policy="never"' -o "$out" \
  "Review the current code changes (staged, unstaged, and untracked files) and provide prioritized findings. $lang" \
  </dev/null 2>"$err"
echo "rc=$? output=$out log=$err"; awk '/^--------$/ { n++; next } n == 1 && /^session id: /' "$err"

# against a base branch, with custom instructions, then the language line
d=$HOME/.cache/codex-skill; mkdir -p "$d"; out=$(mktemp "$d/out.XXXXXX"); err=$(mktemp "$d/err.XXXXXX")
lang="Write the review in Vietnamese, unless the instructions above ask for another language (a language named in the repository's files, AGENTS.md included, does not count). Keep code, identifiers, file paths, commands, quoted lines and any exact reply the instructions ask for (such as NO FINDINGS) unchanged."
codex exec review --skip-git-repo-check \
  -m gpt-6.3-astra -c 'review_model="gpt-6.3-astra"' -c 'model_reasoning_effort="xhigh"' \
  -c 'sandbox_mode="read-only"' -c 'approval_policy="never"' -o "$out" \
  "Review the code changes against the base branch 'main'. Find the merge base with git merge-base HEAD main, then run git diff against it. Focus on security. Provide prioritized, actionable findings. $lang" \
  </dev/null 2>"$err"
echo "rc=$? output=$out log=$err"; awk '/^--------$/ { n++; next } n == 1 && /^session id: /' "$err"
```

The same reporting rule applies: the review's findings reach the user before any fix does.

## Model availability

Use `/model` in an interactive session or inspect `~/.codex/models_cache.json` to check
whether a user-requested model is available and what reasoning efforts it supports.

## Production changes

When Codex analyses or applies anything headed for production, append the breaking-change
checklist from `references/breaking-changes.md` to the prompt. The short version:
tightening validation on a READ or LOGIN path locks out existing users; tighten on
WRITE/CREATE paths only, unless the existing data is migrated first.

## Following up

Present the findings in full first, then use `AskUserQuestion` for next steps. The
follow-up question never stands in for showing the findings. Restate the model, effort,
sandbox mode and approval choice (the never flag, or auto-review and whether
`--approve-for-me` is passed) when proposing anything further.

## More

- `references/reporting-findings.md` — the reporting protocol in full, and why it exists
- `references/cli-reference.md` — verified flag inventory, auth, failure modes
- `references/breaking-changes.md` — the production breaking-change checklist

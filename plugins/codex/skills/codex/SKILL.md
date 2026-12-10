---
name: codex
description: Run, resume, or fork Codex CLI sessions non-interactively for code analysis, review, refactoring, or editing. Defaults to GPT-6.2 Sol at xhigh reasoning effort.
---

# Codex

Codex is consulted precisely because its verdict may differ from mine. Everything in
this skill follows from that: the run is the cheap part, and **getting Codex's words to
the user intact, before any diff, is the whole point**.

The default model and effort were tested on Codex CLI **0.174.0** (2026-12-08).

## Hard rule: present, then stop

1. **Show the complete output, verbatim** — every finding, including the ones I disagree
   with, consider out of scope, already knew, or plan to defer. Only cosmetic edits are
   allowed (absolute path → repo-relative `file:line`, whitespace), and I say when I made
   one.
2. **Separate Codex's words from mine.** Findings first, attributed to Codex. My
   agreement, disagreement, or scoping opinion goes in a clearly marked section after.
3. **Stop and wait for explicit review before implementing anything** — no edits, no
   tests, no implementation subagents, no edit run of Codex (`--sandbox workspace-write`
   or `--approve-for-me`). This holds even under a prior "review it and then fix it": the
   user authorised fixing the problems they knew about, not the ones Codex just found.
4. **Report the verdict faithfully.** If Codex says a proposal is wrong, lead with that
   in its terms. Never claim "no concerns" without quoting Codex saying so.
5. **A crashed or empty run is a reportable outcome**, not a gap to fill with my own
   analysis.

Always pass `-o <file>` so the unedited text survives, and tell the user the path. If the
report is long, publish it as an Artifact — length is not a licence to summarise.

Full protocol and the incident behind it: `references/reporting-findings.md`.

## Running a task

- Pass `-m gpt-6.2-sol` and `-c 'model_reasoning_effort="xhigh"'` on every run,
  including resumes, forks, and reviews, and `-c 'approval_policy="never"'` as
  **Approval policy** below says. These flags override `~/.codex/config.toml`. When the
  user specifies a model or effort, use that value for the corresponding flag. For
  reviews, also set `review_model` to the selected model.
- **Check the banner**: stderr opens with `model:`, `approval:`, `sandbox:` and
  `reasoning effort:` lines. When a run fails or an answer looks off, rerun with `2>&1`
  and report those four lines as they were.
- **Sandbox**: `read-only` by default; `workspace-write` to let it edit;
  `danger-full-access` only when network or broad access is genuinely required, and only
  after asking.
- **`--full-auto` no longer exists** — edits run with `--sandbox workspace-write`, or with
  `--approve-for-me` under auto-review (see **Approval policy**).
- Always `--skip-git-repo-check`. Use `-C <DIR>` for another directory.
- **Append `</dev/null`** when the prompt is an argument, or exec reads stdin as an extra
  `<stdin>` block.
- Final message → stdout; banner, reasoning, and errors → stderr. Default to
  `2>/dev/null`; on a non-zero exit, rerun with `2>&1` to see the error. A run without
  the never flag keeps its stderr instead (see **Approval policy**).

```bash
# Read-only review or analysis (safe default)
codex exec --skip-git-repo-check --sandbox read-only \
  -m gpt-6.2-sol -c 'model_reasoning_effort="xhigh"' -c 'approval_policy="never"' \
  -o /tmp/codex-out.md "your prompt" </dev/null 2>/dev/null

# Apply local edits
codex exec --skip-git-repo-check --sandbox workspace-write \
  -m gpt-6.2-sol -c 'model_reasoning_effort="xhigh"' -c 'approval_policy="never"' \
  -o /tmp/codex-out.md "your prompt" </dev/null 2>/dev/null

# Another directory + a cheaper model, when the user asks for one
codex exec --skip-git-repo-check --sandbox read-only -C /path/to/repo -m gpt-6-luna \
  -c 'model_reasoning_effort="xhigh"' -c 'approval_policy="never"' \
  -o /tmp/codex-out.md "your prompt" </dev/null 2>/dev/null

# Authorized edits under auto-review (see Approval policy): no --sandbox, no never flag,
# and stderr kept, then read
codex exec --skip-git-repo-check --approve-for-me \
  -m gpt-6.2-sol -c 'model_reasoning_effort="xhigh"' \
  -o /tmp/codex-out.md "your prompt" </dev/null 2>/tmp/codex-err.log
grep -nE 'approval:|ask a human for approval' /tmp/codex-err.log
```

## Approval policy

`codex exec` cannot ask a human. Up to 0.171.0 it forced the approval policy to `never`,
unless the approvals reviewer was `auto_review`. From 0.174.0 it takes the config's
policy (`on-request` by default); with the default human reviewer it prints
`WARNING: This thread is configured to ask a human for approval` and rejects every
request Codex makes. `-c 'approval_policy="never"'` brings back the old behaviour: the
banner reads `approval: never` and the warning is gone.

- **Read-only runs and reviews: always pass `-c 'approval_policy="never"'`.** Codex then
  makes no escalation request, so the run stays read-only even when the user's setup
  routes requests to an auto-reviewer that could approve one.
- **Edit runs (`workspace-write`): pass it unless auto-review is in use**: the user asks
  for it or says they use it, or the check below prints a line. With auto-review, leave
  the flag out so requests reach the auto-reviewer, as they did on 0.171.0.
- **`--approve-for-me`** turns auto-review on for one run and also sets
  `sandbox_mode="workspace-write"`; `codex exec` refuses it together with `--sandbox`
  (tested on 0.174.0). Use it only when the user asks for it on an authorized edit run,
  in place of `--sandbox workspace-write` and the never flag; never on a read-only run or
  a review. It goes before any subcommand (`codex exec --approve-for-me resume ...`);
  after `resume` it is refused.
- **Resumes and forks: read-only ones always pass the never flag**, whatever the original
  run did. Without it, an auto-review session keeps its saved `on-request` policy and
  auto-reviewer, which could approve an escalation out of the read-only sandbox. The
  explicit `never` is then saved with the thread, so a later edit resume under auto-review
  passes `--approve-for-me` again (`codex exec --approve-for-me resume ...`).
- **Edit resumes and forks keep the original run's choice.** If the original run left the
  never flag out (auto-review), leave it out again: the session keeps its saved policy
  and reviewer, and an explicit `never` would replace them.
- **Every run without the never flag keeps its stderr** (`2>/tmp/codex-err.log`, not
  `2>/dev/null`) and reads it, as in the auto-review example above. A line with
  `ask a human for approval` (the 0.174.0 warning) means auto-review did not take effect
  and Codex's requests were rejected: report it with the `approval:` banner line, and
  never present the run's edits as complete.

Auto-review check for an edit run. Codex reads the user config, `<profile>.config.toml`
files in `$CODEX_HOME`, and `.codex/config.toml` in every directory from the run's
working directory (`-C`, else the current one) up to the project root (the folder with
`.git`), the last only for a project Codex trusts. The check reads the same files, in bash
or zsh:

```bash
run_dir=/path/to/repo   # the -C target, else the current directory
home=${CODEX_HOME:-$HOME/.codex}
pat='^[^#]*approvals_reviewer[^#]*(auto_review|guardian_subagent)'
if dir=$(cd "$run_dir" 2>/dev/null && pwd -P) && [ -n "$dir" ]; then
  root=$(git -C "$dir" rev-parse --show-toplevel 2>/dev/null || echo "$dir")
  d=$dir
  while :; do
    grep -HnE "$pat" "$d/.codex/config.toml" 2>/dev/null
    grep -HnF -A2 "[projects.\"$d\"]" "$home/config.toml" 2>/dev/null
    { [ "$d" = "$root" ] || [ "$d" = / ]; } && break
    d=$(dirname "$d")
  done
  common=$(git -C "$dir" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)
  main=${common%/.git}   # a linked worktree's main checkout
  if [ -n "$common" ] && [ "$main" != "$root" ]; then
    grep -HnF -A2 "[projects.\"$main\"]" "$home/config.toml" 2>/dev/null
  fi
  find -H "$home" -maxdepth 1 -name '*config.toml' -exec grep -HnE "$pat" {} + 2>/dev/null
else
  echo "CHECK FAILED: cannot enter $run_dir" >&2
fi
```

`CHECK FAILED` means nothing was read: fix the directory or ask, and never take it for
"no auto-review". Otherwise no `approvals_reviewer` line means none of these files turns
auto-review on. A match in a project's `.codex/config.toml` counts only when Codex trusts
that project: the check also prints the `[projects."<dir>"]` entries of the user config
for the folders it walks and, in a linked worktree, for the main checkout, and one of them
must read `trust_level = "trusted"`. Without one, Codex ignores the folder's
config, so the match does not mean auto-review; when unsure, ask. A match inside a profile
the run does not select is a false alarm; when unsure, ask. Managed configs (system, MDM,
enterprise) can set the reviewer or a project's trust too and are not read here, so ask
when the user mentions auto-review.

## Continuing a session

```bash
codex exec resume --skip-git-repo-check \
  -m gpt-6.2-sol -c 'model_reasoning_effort="xhigh"' -c 'sandbox_mode="read-only"' \
  -c 'approval_policy="never"' -o /tmp/codex-resume.md "$session_id" \
  "follow-up prompt" </dev/null 2>/dev/null
codex exec resume --skip-git-repo-check --last \
  -m gpt-6.2-sol -c 'model_reasoning_effort="xhigh"' -c 'sandbox_mode="read-only"' \
  -c 'approval_policy="never"' -o /tmp/codex-resume.md \
  "follow-up prompt" </dev/null 2>/dev/null
codex exec fork --skip-git-repo-check \
  -m gpt-6.2-sol -c 'model_reasoning_effort="xhigh"' -c 'sandbox_mode="read-only"' \
  -c 'approval_policy="never"' -o /tmp/codex-fork.md "$session_id" \
  "branch the session here" </dev/null 2>/dev/null
```

Set `session_id` to the ID from a saved run's banner. `resume --last` selects the
latest saved session in the current directory. Add `--all` to search across directories.
For resumes and forks, pass the original sandbox via `sandbox_mode`. Read-only ones always
pass the never flag; edit ones keep the original run's approval choice and drop the flag
when that run left it out (see **Approval policy**).

After a run finishes, tell the user they can resume it at any time. Codex saves an
explicitly passed approval policy with the session, so a run started with
`approval_policy="never"` may stay `never` when they resume it. To get approval prompts
back, they pass `-c 'approval_policy="on-request"'` (or their usual policy) when resuming:
Codex 0.174.0's own warning names `codex exec resume --config 'approval_policy="..."'` for
this. Whether `codex resume` (the TUI) applies the same override is not tested.

## Reviewing a repository

Use `codex exec review` to pin the model and save the final output. Choose
`--uncommitted`, `--base <branch>`, `--commit <sha>`, or a custom prompt that names the
review scope.

```bash
# staged + unstaged + untracked
codex exec review --skip-git-repo-check --uncommitted \
  -m gpt-6.2-sol -c 'review_model="gpt-6.2-sol"' -c 'model_reasoning_effort="xhigh"' \
  -c 'sandbox_mode="read-only"' -c 'approval_policy="never"' \
  -o /tmp/codex-review.md </dev/null 2>/dev/null

# against a base branch, with custom instructions
codex exec review --skip-git-repo-check \
  -m gpt-6.2-sol -c 'review_model="gpt-6.2-sol"' -c 'model_reasoning_effort="xhigh"' \
  -c 'sandbox_mode="read-only"' -c 'approval_policy="never"' -o /tmp/codex-review.md \
  "Review the diff against main and focus on security." </dev/null 2>/dev/null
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

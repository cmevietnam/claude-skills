# codex

Runs OpenAI's Codex CLI non-interactively as a second opinion — and, more importantly,
governs what happens to what it says.

## The point of the plugin

Codex is worth consulting only because its verdict may differ from mine. So the rule that
matters is not how to build the command line; it is:

**Present every finding verbatim, attributed to Codex, before touching any code — then
stop and wait.**

That holds even when the user already said "review it and then fix it". A review that
surfaces new concerns invalidates the earlier go-ahead: the user authorised fixing the
problems they knew about, not the ones Codex just found.

The skill came out of a real failure. On 2026-08-16 a Codex review returned NEEDS CHANGE
on all five proposals plus a token leak and a CSP blocker that made the planned fix
unworkable. All of it was compressed into a summary and implementation started right away.
The user never got to read the findings.

## Relationship to `review`

The [`review`](../review) plugin runs adversarial review with multiple **Claude** models
and depends on no external CLI. This plugin is the other half: one external reviewer, with
a different training run and different blind spots. Using both on security-sensitive code
is the intended shape — each reviewer's blind spot tends to be another's headline finding.

## Requires

Codex CLI on `PATH` (`brew install --cask codex`), authenticated via `codex login`.
The skill defaults to **`gpt-6.3-astra` at effort `xhigh`**. It passes both settings
explicitly for new runs, resumes, forks, and reviews. Reviews also set `review_model`
to the selected model. An explicit user choice overrides the corresponding default.
Runs also pass `-c 'approval_policy="never"'`: from 0.174.0, `codex exec` no longer
forces it (0.173.0 and earlier did), and with the default human reviewer it rejects
every approval request with a warning. Read-only runs, read-only resumes and forks, and
reviews always pass it, so they stay read-only. Edit runs follow the skill's auto-review
check, which asks Codex's own config loader: they leave the flag out when it prints
`auto-review: on` or the user asks for `--approve-for-me`, so requests still reach the
auto-reviewer. A config that sets `approval_policy = "never"` makes the check print
`auto-review: off (policy never)`, and the run passes the flag.
The default was tested on Codex CLI **0.177.3** (2026-12-12). The auto-review check
also passes the run's model to `prompt-input`, since the approval text it reads depends
on the model (seen on 0.177.3).

Reviews and read-only analysis come back in **Vietnamese** by default (since 2026-12-10):
the skill ends each such prompt with a language line, and a language the user asks for
takes its place. The review presets (`--uncommitted`, `--base`, `--commit`) take no
prompt, so reviews pass a custom prompt that reuses the preset's text and ends with the
line. Edit runs do not get it: files keep the repository's language.

```bash
codex --version
codex doctor
```

## Read

- `skills/codex/SKILL.md` — the loop: model, effort, sandbox, and the hard reporting rule
- `skills/codex/references/reporting-findings.md` — the reporting protocol in full
- `skills/codex/references/cli-reference.md` — verified flags, auth, failure modes
- `skills/codex/references/breaking-changes.md` — production breaking-change checklist

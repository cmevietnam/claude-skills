# Codex CLI reference

The default `gpt-6.3-astra` at `xhigh` was tested on **codex-cli 0.177.3** on 2026-12-12.
Unless a passage says otherwise, what it marks as tested on 0.174.0 was tested again on
0.177.3 that day and behaved the same. The auto-review check's input changed (see
"Approval policy"). Use `--help` on the exact subcommand to check its flags after an
upgrade.

## Subcommands worth knowing

| Command                              | Purpose                                                 |
| ------------------------------------ | ------------------------------------------------------- |
| `codex exec [PROMPT]`                | Non-interactive run (alias `codex e`)                   |
| `codex exec resume`                  | Continue a session by id, or `--last`                   |
| `codex exec fork`                    | Branch a previous session into a new one                |
| `codex exec review` / `codex review` | Code review against the repository                      |
| `codex apply`                        | `git apply` the agent's latest diff to the working tree |
| `codex queue`                        | Queue a message for an existing session                 |
| `codex login status` / `codex login` | Check or perform auth                                   |
| `codex doctor`                       | Diagnose install, config, auth, and runtime health      |
| `codex update`                       | Upgrade in place (or `brew upgrade --cask codex`)       |
| `codex sandbox`                      | Run a command inside Codex's own sandbox                |
| `codex features`                     | Inspect feature flags                                   |

## `codex exec` flags

| Flag                               | Purpose                                                                  |
| ---------------------------------- | ------------------------------------------------------------------------ |
| `-m, --model <MODEL>`              | Override the configured model. The skill defaults to `gpt-6.3-astra`     |
| `-c, --config <key=value>`         | TOML override; dotted paths for nested values                            |
| `-s, --sandbox <MODE>`             | `read-only`, `workspace-write`, `danger-full-access`                     |
| `-C, --cd <DIR>`                   | Working root for the agent                                               |
| `--add-dir <DIR>`                  | Extra writable directories alongside the workspace                       |
| `--skip-git-repo-check`            | Allow running outside a git repo — always pass this                      |
| `-o, --output-last-message <F>`    | Write the final message to a file (clean capture)                        |
| `--json`                           | Emit events as JSONL on stdout                                           |
| `--output-schema <FILE>`           | JSON Schema constraining the final response shape                        |
| `-i, --image <FILE>...`            | Attach images to the prompt                                              |
| `--oss` + `--local-provider <P>`   | Run a local model through lmstudio or ollama                             |
| `--thread-source <SOURCE>`         | Source classification for new or forked threads                          |
| `-p, --profile <NAME>`             | Layer `$CODEX_HOME/<name>.config.toml` over the base config              |
| `--ephemeral`                      | Don't persist the session — this disables `resume --last`                |
| `--enable` / `--disable <FEATURE>` | Shorthand for `-c features.<name>=true\|false`                           |
| `--strict-config`                  | Error out on config keys this build doesn't recognise                    |
| `--ignore-user-config`             | Skip `$CODEX_HOME/config.toml` (auth still uses `CODEX_HOME`)            |
| `--ignore-rules`                   | Skip user and project execpolicy `.rules` files                          |
| `--approve-for-me`                 | Route approval requests through automatic review under `workspace-write` |
| `--color <always\|never\|auto>`    | Output colour                                                            |

Removed: **`--full-auto` no longer exists.** Edits run with `--sandbox workspace-write`,
or with `--approve-for-me` under auto-review.

0.177.3's help calls `-c` "Deprecated. Override a legacy configuration key." and says to
prefer a dedicated flag. It has none for the keys the skill sets this way
(`model_reasoning_effort`, `approval_policy`, `sandbox_mode`, `review_model`), and `-c`
still works: on 2026-12-12 the banner showed the effort, approval policy and sandbox
passed with it, and stderr carried no deprecation warning. Check `--help` for a dedicated
flag after each upgrade.

With `--approve-for-me`, leave out `-c 'approval_policy="never"'` (under `never` Codex
makes no approval request, so the auto-reviewer never runs) and `--sandbox`: exec
refuses the pair with `the argument '--approve-for-me' cannot be used with '--sandbox
<SANDBOX_MODE>'` (0.174.0). See "Approval policy" below.

Ask the user before `--sandbox danger-full-access` or
`--dangerously-bypass-approvals-and-sandbox`. Never use the latter outside an externally
sandboxed environment, and treat `--dangerously-bypass-hook-trust` the same way.
Never pass `--trust` (in the 0.177.3 help): it saves trust for the project and future
chats, including MCP commands outside the sandbox, and a trusted project's `.codex/`
config then applies to every later run there.

## Approval policy (changed in 0.174.0)

`codex exec` has no human to ask. Up to 0.173.0 it forced `approval_policy` to `never`
([0.171.0 exec/src/lib.rs](https://github.com/openai/codex/blob/rust-v0.171.0/codex-rs/exec/src/lib.rs#L642);
the same line is at L645 in
[0.172.0](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/exec/src/lib.rs#L645)
and [0.173.0](https://github.com/openai/codex/blob/rust-v0.173.0/codex-rs/exec/src/lib.rs#L645)),
except when the resolved approvals reviewer was `auto_review`: then `build_exec_config`
rebuilt the config without that override, so requests went to the auto-reviewer
([exec/src/lib.rs](https://github.com/openai/codex/blob/rust-v0.171.0/codex-rs/exec/src/lib.rs#L854-L886);
present in all three). 0.174.0 is the first release without the forced `never`: it forces
`never` only under `--dangerously-bypass-approvals-and-sandbox`
([exec/src/lib.rs](https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/exec/src/lib.rs#L651))
and otherwise takes the config's policy, `on-request` by default. With a human reviewer
(the default) the banner reads `approval: on-request`, stderr carries `WARNING: This
thread is configured to ask a human for approval` (printed before the banner, seen on
2026-12-10), and exec rejects every approval request Codex makes. With `auto_review`
there is no warning and requests go to the auto-reviewer
([exec/src/approval_warning.rs](https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/exec/src/approval_warning.rs#L13)).
A config's `on-failure` behaves the same way and shows in the banner as
`approval: on-request`: on 2026-12-10 an exec run with `approval_policy = "on-failure"`
printed the warning with the human reviewer and none with `auto_review`. 0.174.0 refuses
`untrusted` with `approval_policy = "untrusted" is no longer supported; remove this
setting`.

The skill always passes `-c 'approval_policy="never"'` on read-only runs and reviews:
under `never` Codex makes no escalation request, so an auto-reviewer cannot approve one
and the run stays read-only. On edit runs it passes the flag unless auto-review is in use,
and then leaves it out, as 0.173.0 and earlier did: under `never` the auto-reviewer would
never run.
The reviewer value is `auto_review`, with the alias `guardian_subagent`
([protocol/src/config_types.rs](https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/protocol/src/config_types.rs)).

`--approve-for-me` adds `approvals_reviewer="auto_review"`,
`approval_policy="on-request"` and `sandbox_mode="workspace-write"`
([cli/src/main.rs](https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/cli/src/main.rs#L3330-L3340)).
It is an option of `codex exec` itself: `codex exec resume --approve-for-me` is refused
(0.174.0), and `codex exec --approve-for-me resume ...` applies it to the resumed thread:
on 2026-12-10 a thread saved at `never` resumed that way at `approval: on-request` with no
warning, and a later plain resume kept `on-request`. On 2026-12-08,
`codex exec --approve-for-me` without `--sandbox` ran with `approval: on-request`,
`sandbox: workspace-write [workdir, /tmp, $TMPDIR]` and no warning.

A config can set `approvals_reviewer` from the user file, a `-p` profile, a project's
`.codex/` folder, or a managed layer (system, MDM, enterprise)
([config_layer_source.rs](https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/config/src/config_layer_source.rs#L10-L29)).
Project folders are read from the working directory up to the project root, whose
default marker is `.git`, and only when the folder is trusted
([config/src/loader/mod.rs](https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/config/src/loader/mod.rs#L1903-L1940)):
an untrusted folder's config is "loaded but disabled". Trust is a `[projects."<path>"]`
entry with `trust_level = "trusted"`, looked up for the folder, the project root, and in
a linked worktree the main checkout's root
([loader/mod.rs](https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/config/src/loader/mod.rs#L1137-L1175)).
The keys can take any TOML form (a `[projects."<path>"]` header, a literal-string key, an
inline table under `[projects]`), so the skill does not parse them itself.

SKILL.md's auto-review check asks Codex instead: `codex debug prompt-input` renders the
model's prompt as a JSON array of items with the same config loader as a run, locally,
without a model call or a saved session. The developer message part that opens with
`<permissions instructions>` carries the approval text for the effective policy and
reviewer. Three sentences tell the cases apart: `` `approvals_reviewer` is `auto_review`:
Sandbox escalations with require_escalated will be reviewed ... `` (auto-review, under
`on-request` or `on-failure`), `Commands are run outside the sandbox if they are approved
by the user ...` (the human reviewer, under the same two), and `Approval policy is
currently never.` (under `never`, whatever the reviewer).

Part of that text comes from the model catalog, so it depends on the model. Under
auto-review, the bundled text keeps the human-reviewer paragraph and appends the
auto-review sentence, while a model whose catalog supplies its own text gets that text in
place of the paragraph (`approval_text` in
[prompts/src/permissions_instructions.rs](https://github.com/openai/codex/blob/rust-v0.177.3/codex-rs/prompts/src/permissions_instructions.rs#L357-L431)).
On 0.177.3 (2026-12-12), an auto-review prompt rendered with `gpt-6.3-astra` or
`gpt-6.2-astra` held both sentences, and one rendered with `gpt-6.2-sol` or `gpt-6-luna`
held the auto-review sentence alone. So the check passes the run's model
(`-c 'model="..."'`; otherwise `prompt-input` renders the model in `config.toml`), and maps:
the auto-review sentence, with or without the human-reviewer one, to `on`; the
human-reviewer sentence alone to `off`; the never sentence alone to `off (policy never)`;
anything else, or other than exactly one such part, to `CHECK FAILED`. The rest of the
prompt can quote any of them (AGENTS.md files arrive as a `user` message), so the check
reads only that part. Tested on 0.174.0 (2026-12-10) with separate
`CODEX_HOME` fixtures: auto-review on for the user config, a symlinked `CODEX_HOME`, the
`guardian_subagent` alias, a config with `approval_policy = "on-failure"`, and a project
`.codex/config.toml` trusted through a header, a literal-string key or an inline table;
off for no reviewer, the same project folder
untrusted, a trusted linked worktree without a reviewer, and an AGENTS.md that quotes the
auto-review sentence; off (policy never) for a config that sets both
`approvals_reviewer = "auto_review"` and `approval_policy = "never"`, whose runs show
`approval: never` in the banner.

On 0.177.3 the earlier check, which required the auto-review sentence alone, printed
`CHECK FAILED` for every auto-review fixture rendered with an Astra model: it failed
closed, and the table above replaced it. Re-tested on 0.177.3 (2026-12-12), in bash and
zsh, as shipped (with `-c 'model="gpt-6.3-astra"'`): the same fixtures gave the same
verdicts, and so did these new ones: a linked worktree of the trusted project that carries
its `.codex/` folder (on); an AGENTS.md quoting all three sentences under the auto-review,
no-reviewer and never configs (each config's own verdict); a missing directory and no
`jq` on `PATH` (`CHECK FAILED`); and the auto-review, no-reviewer and never configs
rendered with `gpt-6.2-sol`, `gpt-6.2-astra` and `gpt-6-luna` (on, off, off (policy
never)). With the old table, the auto-review config gave `CHECK FAILED` again under
`gpt-6.3-astra` and `on` under `gpt-6.2-sol`. Managed layers, granular policies and `-p`
profiles (`prompt-input` has no `-p`) were not tested. If an upgrade changes a sentence
or the tag, the check prints `CHECK FAILED`.

Codex saves an explicitly passed approval policy with the thread ("Only explicit approval
choices should override the source thread",
[exec/src/lib.rs](https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/exec/src/lib.rs#L1642-L1700)).
0.171.0 sent the forced `never` the same way: fork and resume both inherit the source
thread's approvals unless a choice is passed. A skill session resumed later with
`codex exec resume` therefore keeps `never`. The 0.174.0 warning names
`codex exec resume --config 'approvals_reviewer="auto_review"'` and
`--config 'approval_policy="never"'` as the ways to change a thread's saved choice, and
the TUI as the place to review requests yourself
([exec/src/approval_warning.rs](https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/exec/src/approval_warning.rs)).
Under exec, `on-request` with the human reviewer only brings rejections; whether
`codex resume` (the TUI) applies a `-c 'approval_policy="on-request"'` override is not
tested. For the same reason, resuming or forking an auto-review session for more edits
with an explicit `never` would replace its saved policy: leave the flag out there. A
read-only follow-up passes `never` anyway, since the saved `on-request` policy would let
the auto-reviewer approve an escalation out of the read-only sandbox, and on an
auto-review session it is a fork: the fork's thread saves the `never`, and the original
keeps auto-review for its next edit resume.

Tested on 0.174.0 (2026-12-08) with `codex exec` and
`codex exec resume`: each banner read `approval: never` and the warning was gone. On
2026-12-10, with a provider pointed at a closed local port (so the banner printed and no
model was called), `codex exec review` and `codex exec fork` with the never flag each read
`approval: never` with no warning, and the fork printed a new session id. On the same
`--approve-for-me` thread: a plain resume read `approval: on-request` with no warning (the
reviewer was kept too); a resume with the never flag read `never`, and so did the next
plain resume (the `never` was saved); after the fork, the original still resumed at
`on-request`. A session started under a config's `approvals_reviewer = "auto_review"`,
with no flag passed, resumed at `on-request` with no warning after the reviewer was
removed from the config: the reviewer is kept with the thread even when it came from a
config. Standalone `codex review` runs
through the same `codex_exec::run_main`
([cli/src/main.rs](https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/cli/src/main.rs#L1246-L1267)),
and `exec resume`, `exec fork` and `exec review` all accept `-c`.

## `codex review` flags

Choose a single review target (`--uncommitted`, `--base <BRANCH>`, `--commit <SHA>`,
or a positional custom prompt). Include the scope in the custom prompt if you also
need to give specific instructions. Use `-` to read the prompt from stdin.

The presets and a prompt exclude each other: on 0.174.0 (2026-12-10),
`codex exec review --uncommitted "x"` exited 2 with `the argument '--uncommitted' cannot
be used with '[PROMPT]'` before any model call. A preset is only a fixed prompt text,
rendered by `review_prompt` in
[prompts/src/review_request.rs](https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/prompts/src/review_request.rs);
a custom prompt is passed on trimmed, in its place. Both go to the review thread as its
user message, under the same review rubric
([core/src/tasks/review.rs](https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/core/src/tasks/review.rs)
sets `base_instructions` to `REVIEW_PROMPT`). So the skill reviews with a custom prompt
that reuses the preset's text and ends with the language line (SKILL.md, "Review
language").

`codex exec review` accepts `-m` and `-o`. Pin the skill defaults with `-m gpt-6.3-astra`,
`-c 'review_model="gpt-6.3-astra"'`, `-c 'model_reasoning_effort="xhigh"'` and
`-c 'approval_policy="never"'`. Set the sandbox with `-c 'sandbox_mode="read-only"'`.
The review thread reads `review_model` before falling back to the parent model. [Codex CLI source](https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/core/src/session/review.rs)

For standalone `codex review`, use `-c 'model="gpt-6.3-astra"'` in place of `-m`, and pass
the same `-c` overrides.
Use `codex exec review` when you need `-o` to capture the final message.

## `codex exec resume` and `fork`

Both subcommands take `-m`, `-c`, `-o`, and `--skip-git-repo-check`. Pass
`-c 'sandbox_mode="..."'` to set the sandbox. `resume` accepts `--last` and `--all`, but
the skill resumes and forks only by the session ID its own run printed: `--last` picks the
newest session in the directory, which may be the user's own, and an explicit `never`
would be saved into it. `fork` requires the saved session ID.

Pass the model, reasoning effort and sandbox explicitly on every resume. Pass
`approval_policy="never"` on every read-only resume or fork, and on an edit resume or fork
when the original run passed it (leave it out for an auto-review edit session). A
read-only follow-up on an auto-review session is a fork, so the original thread keeps its
saved policy. The 0.174.0 warning names `codex exec resume --config ...` as the place to
change a thread's saved approval policy or reviewer. Earlier
CLI versions applied current config defaults to resumed sessions when flags were
omitted. Check the banner for the settings used.

Without `--skip-git-repo-check`, a resume outside a trusted directory exits 1 with
`Not inside a trusted directory and --skip-git-repo-check was not specified.`

## Streams and stdin

- Final agent message → **stdout**. Banner, reasoning, and errors → **stderr**.
- The banner sits between the first two `--------` lines of stderr, one `key: value` per
  line (`workdir:`, `model:`, `provider:`, `approval:`, `sandbox:`, `reasoning effort:`,
  `session id:`). Everything after it is the run's event stream, including the output of
  the commands Codex runs, so read settings from the banner block only. Seen on 0.174.0
  (2026-12-10) with a provider pointed at a closed local port: the banner printed, the
  run then retried `Reconnecting... waiting for network` until it was killed, and the
  `-o` file was left empty.
- The `WARNING: This thread is configured to ask a human for approval` lines come before
  the banner, after `Reading additional input from stdin...`.
- Send stderr to a log of its own, never to `/dev/null` or into the conversation, and
  print the exit code, the `-o` and log paths and the banner's `session id:` line in the
  same Bash call. On a non-zero exit, read the log's last lines instead of rerunning.
- Keep both files out of the sandbox's reach: `mktemp` in `~/.cache/codex-skill`, not in
  `$TMPDIR`. On 2026-12-10, `codex sandbox -c 'sandbox_mode="workspace-write"'` let a
  command write `$TMPDIR`, `/tmp` and the working directory, and refused
  `~/.cache/codex-skill` with `Operation not permitted`; under `read-only` it refused
  `$TMPDIR` as well. A log in `$TMPDIR` could be rewritten by a command an edit run
  executes, and the post-run check would then read forged evidence.
- If stdin is piped _and_ a prompt argument is given, stdin is appended as an extra
  `<stdin>` block — hence `</dev/null` on every argument-form invocation. 0.174.0 still
  prints `Reading additional input from stdin...` to stderr even with `</dev/null` (first
  seen on 0.153.4); that line is noise, not a sign the redirect failed.

## Auth and failure modes

- **Quota exceeded** → the API key has no credit. The user adds billing at
  platform.openai.com, or switches to ChatGPT-plan auth with `codex login` (an interactive
  browser flow they must run themselves — suggest they type `! codex login`).
- **Exit 137 plus a macOS "will damage your computer" popup** → the installed build's
  signing certificate was revoked (seen on cask 0.107.0). Fix:
  `brew upgrade --cask codex`, then
  `xattr -d com.apple.quarantine "$(readlink -f /opt/homebrew/bin/codex)"`.
- **400 "requires a newer version of Codex"** → update with `codex update` or
  `brew upgrade --cask codex`.
- **A model the release notes announced is missing from the list** → the cache is stale.
  It refreshes on a real `codex exec` run or with `codex debug models` (0.177.3), not
  from `codex doctor`. After an upgrade, run `codex debug models` and re-read the file.
- Any non-zero exit: stop, report it with the last lines of the run's stderr log, then ask
  for direction rather than retrying blind.
- Warnings or partial results get summarised to the user with an `AskUserQuestion` about
  how to adjust — they are not silently dropped.

## Model cache

`~/.codex/models_cache.json` carries the live list: slug, default reasoning level, and
supported efforts per model. Read it rather than trusting a table that has gone stale.
On 0.177.3, `codex debug models` refreshes it without running a model and prints the
catalog as JSON (`--bundled` prints the copy shipped in the binary instead). On
2026-12-12, after the upgrade from 0.174.0, it added `gpt-6.3-astra` and set the file's
`client_version` to `0.177.3`. That entry lists the efforts `low` to `ultra` plus
`persistent`, and a 272,000-token `context_window` (500,000 for `gpt-6.2-sol`).

```bash
python3 -c "
import json,os
d=json.load(open(os.path.expanduser('~/.codex/models_cache.json')))
for m in d['models']:
    if m.get('visibility')=='list':
        print(m['slug'], '| default:', m['default_reasoning_level'],
              '|', ','.join(x['effort'] for x in m['supported_reasoning_levels']))
"
```

The CLI flags override the corresponding defaults in `~/.codex/config.toml`.
The skill passes `-m gpt-6.3-astra -c 'model_reasoning_effort="xhigh"'` each time, with
`review_model` set explicitly for reviews, and `-c 'approval_policy="never"'` as
"Approval policy" above says.

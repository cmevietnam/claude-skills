# onepassword

Reach a project's secrets in 1Password. Every time `opgate` reads from or writes to
the **vault**, macOS shows a Touch ID sheet naming which project is asking for which
variables to run which command. No approval, no command.

Stated precisely: the gate protects **reading or writing a secret value in the
vault**. What deliberately does not go through it:

- `scan` and `import --dry-run` read plaintext `.env` files on disk. The file is
  already sitting there and `cat` can read it; blocking here would add nothing.
  Neither **prints** a value.
- `scan`, `items`, `doctor`, and the checks `import`/`put` run before asking for a
  fingerprint, read vault **metadata** (item titles, category, tags) via
  `op item list` — no field values are in that. `import` additionally reads the
  `opgate_source` field (a path) to detect two files deriving the same item name. An
  item's secret values are only read **after** you approve.

Separately, `op run` resolves any `op://` variable already present in the environment
(for example `export GITHUB_TOKEN=op://…` in `.zshrc`). `opgate run` and `exec` list
those on the sheet under "from the environment", so you know they are resolved too.

**Scope, stated plainly:** this is a _cooperative control_ plus a layer of accident
prevention, not a sandbox. It binds whoever calls `opgate`. 1Password authorizes `op`
per terminal session (roughly 10 minutes, self-renewing, inherited by child
processes), so anything that can run a command as you can call `op` directly and skip
this tool. Real enforcement needs a broker in an environment where the agent cannot
see `op` — a different architecture, not a patch. The full list of known ways around
it is in `skills/onepassword/references/security-model.md`; read it before trusting
the tool.

## Why another layer is needed

The 1Password desktop app integration authorizes `op` **per terminal session**: after
the first Touch ID, every later `op` command in that session goes through. For a
person typing, that is sensible; for an agent running hundreds of commands, it is
not. `opgate` builds its own authentication layer at the CLI level — meaning Claude,
Codex and shell scripts all pass through it _when they use `opgate`_. Nothing forces
them to; see the scope note above.

The second problem is specific to the agent era: if an agent runs a command that
prints a secret, the value goes to stdout → into the transcript → to the model
provider. That is why `opgate` has **no `read` command**, and why `op run` — which
masks values in its output — is the primary primitive.

## Install

```bash
claude plugin marketplace add cmevietnam/claude-skills
claude plugin install onepassword@hieuvo-skills
```

One-time setup:

```bash
op vault create Dev     # where project secrets live
opgate build            # compile the Touch ID gate (needs Xcode CLT)
opgate doctor           # everything should be green
```

Requirements: a Mac with Touch ID, 1Password 8 with **Settings ▸ Developer ▸
Integrate with 1Password CLI** enabled, the `op` CLI, and Xcode command line tools.

## Use

```bash
opgate scan                   # find .env files and embedded secrets across the project
opgate import api/.env        # move one file into the vault, generate .env.op
opgate items -p cme           # which items this project has in the vault
opgate list                   # which secrets the project has (no values)
opgate run -- npm run dev     # run the app with the secrets in its env
opgate copy op://Dev/x/API_KEY
opgate put myapp DB_URL       # put a secret INTO the vault (--multiline for PEM/JSON)
opgate audit -n 20            # what was reached for recently
opgate hook install           # scan every `git push` of this repository for secrets
```

Also needed: `python3` for the hooks (the Xcode command line tools bring one), and
`jq` (`brew install jq`) for `opgate put`, `import` and the pre-push scan.
`opgate doctor` checks for both.

Eight test suites, no fingerprint required. Seven of them need no vault;
`test-parser.sh` has an extra section that **measures directly against `op run`** —
it runs when 1Password is unlocked and skips itself when it is not:

```bash
bash plugins/onepassword/scripts/test-guards.sh    # the PreToolUse hooks
bash plugins/onepassword/scripts/test-grants.sh    # approval windows
python3 -I plugins/onepassword/scripts/test-redact.py  # the output redactor
bash plugins/onepassword/scripts/test-prepush.sh   # the pre-push scan (needs the pinned scanner)
bash plugins/onepassword/scripts/test-classify.sh  # secret / config classification
bash plugins/onepassword/scripts/test-scan.sh      # scanning + item naming
bash plugins/onepassword/scripts/test-parser.sh    # the dotenv parser vs op run
bash plugins/onepassword/scripts/test-put.sh       # opgate put, with a fake op
```

After a change to the read guard, also run the fuzzer. It has bash and zsh run some 800
random commands on made-up files and compares what they print with what the guard said
(about a minute, macOS; a finding prints the command, and `--seed` repeats a run):

```bash
python3 -I plugins/onepassword/scripts/fuzz-guards.py
```

## Moving a project into the vault

```bash
opgate scan                    # see what there is, without reading a value out
opgate import api/.env         # one Touch ID for the whole file
opgate run -f api/.env.op -- npm run dev
```

`import` creates an item named `<project>-<directory>-<environment>` (for example
`cme-api`, `cme-web-production`) tagged `opgate` and `project:<name>`, then writes a
reference file next to the original: `.env` → `.env.op`, `.env.production` →
`.env.production.op`. It **neither deletes nor backs up** the original — the original
is still there, so a second plaintext copy would only widen the exposure without
adding safety. If you want one anyway, pass `--backup`, and remember to delete it.

`import` refuses to overwrite when the item exists but was not created by opgate (no
`opgate` tag), when two different files derive the same item name, and when the
target `.op` file is being generated from a different source. `--force` skips those
checks.

Only variables whose **name matches an exact allowlist** (`NODE_ENV`, `PORT`,
`LOG_LEVEL`, `API_URL`…) stay in the `.op` file as literals. There are no wildcards,
and no rule looks at a _value_ to demote a variable to a literal — three consecutive
review rounds broke three versions that had such a rule (`DB_PASS=hunter2` was once
classified "config"; `PUBLIC_PASSCODE` once matched `PUBLIC_*`). For every other
variable it does not recognise as a secret, `import` **asks you**, and the question
describes only the shape of the value — `30 chars · lower/UPPER/symbols` — never the
value. With no terminal it stops rather than guessing, unless you pass `--yes` (send
everything to the vault). You will be asked more often; that is the price of an `.op`
file that is genuinely safe to commit.

`opgate scan` also reports secrets sitting **inside config or source files** (an AWS
key in a `settings.local.json`, a JWT in a JSON file). It reports only `file:line` and
the credential type, prints no values, and fixes nothing automatically — fixing those
needs a code change, and if it is a real credential the first step is to rotate it.

See `skills/onepassword/references/project-setup.md` for taking a project from a
plaintext `.env` to 1Password.

## For Codex and ordinary shells

`opgate` is a plain shell script with no dependency on Claude Code:

```bash
ln -s "$(claude plugin path onepassword 2>/dev/null || echo ~/.claude/plugins/cache/hieuvo-skills/onepassword/*/)"/bin/opgate ~/.local/bin/opgate
```

Codex has no hook system, so put the rules in the project's `AGENTS.md` (there is a
template in `project-setup.md`). The Touch ID gate stops Codex **when Codex uses
`opgate`** — it sits at the CLI level and does not care who calls it. But nothing
stops Codex from calling `op` directly, exactly as with any process running under
your account. See the scope note at the top of this file and
`references/security-model.md`.

## Configuration

| Variable                | Default   | Meaning                                                           |
| ----------------------- | --------- | ----------------------------------------------------------------- |
| `OPGATE_VAULT`          | `Dev`     | The vault holding project secrets                                 |
| `OPGATE_ENV_FILE`       | `.env.op` | Default secret-reference filename                                 |
| `OPGATE_ALLOW_PASSWORD` | off       | Set to `1` to accept the device password instead of a fingerprint |

No variable disables or weakens the gate. Earlier versions had `OPGATE_GATE=none` and
`OPGATE_TTL`; both let a single environment variable skip the prompt, so both were
removed.

## Hooks

Three layers, each for a different leak. None of them prompts.

| Layer         | Runs                    | Stops                                                    |
| ------------- | ----------------------- | -------------------------------------------------------- |
| Read guard    | before Bash, Read, Grep | a plaintext secret file being read into the conversation |
| Redaction     | after Bash, Read, Grep  | a secret value in any other output                       |
| Pre-push scan | in git, on `git push`   | a secret in a commit leaving the machine                 |

- **Bash** — blocks direct calls to `op` that surface a value (`op item get`,
  `op run`, `--reveal`, `--raw`, `op item share`, `op service-account create`,
  `op connect token create`, and the plain value-printing subcommand), including
  through `bash -c`. It also blocks a command that reads an existing plaintext secret
  file: `cat .env`, `grep TOKEN .env`, `source .env`, `python3 -c 'open(".env")'`,
  `for f in .env*; do cat "$f"; done`. The command is parsed the way the shell parses
  it, so a name in a heredoc, a commit message, `jq .key`, `--exclude=.env` or
  `ls .env` does not count, and neither does a file that is not there or a read whose
  output goes nowhere (`cat .env >/dev/null`, `cat .env | wc -l`). Wildcards count when
  they match a secret file: `cat ~/.ssh/id_*`.
- **Read | Grep** — blocks the tools on `.env`, `.envrc`, `*.pem`, `id_rsa`, `.netrc`,
  `.git-credentials`… Skips `.env.example`, `.env.op`, `*.pub`, public certificates,
  a Grep that only lists or counts files, and a Grep whose glob matches no secret file.
- **PostToolUse** — replaces secret values in the output with `[REDACTED:<kind>]`
  before the model sees it: provider tokens, private keys, passwords in URLs,
  `Authorization` headers, `NAME=value` with a secret name, Kubernetes Secrets, and the
  entries of `.netrc`, `.pgpass` and `.npmrc`. This covers a directory-wide grep, a
  script that prints its config, `kubectl get -o yaml`.
- **PostToolUseFailure** — Claude Code does not let a hook change the output of a
  command that **failed**. When a secret is in one, you get a message that says so and
  to rotate it.

A block goes to the model, not to you: it reads the reason and takes the other route
(`opgate import --dry-run FILE` for the names, `opgate run` for the values). Before
0.8.0 these hooks asked you instead, on a much looser match. Two weeks of real use were
315 matches, of which 5 were certain reads. Two weeks replayed through the new rule
(47,734 commands) give 5 blocks.

The hooks are an **accident-prevention** layer, not a sandbox. The layer that actually
enforces is the Touch ID gate. Details:
`skills/onepassword/references/security-model.md`.

## Pre-push scan (`opgate hook`)

```bash
opgate hook install [DIR]      # this repository, or DIR
opgate hook status [DIR]
opgate hook uninstall [DIR]
```

Installs a `pre-push` hook that scans the commits a push sends with
[Betterleaks](https://github.com/betterleaks/betterleaks) 1.10.0 (downloaded once,
checked against a pinned SHA-256 on every run). It works for any git client. It skips
what the remote branch being pushed to already holds and what the remote's default
branch holds; commits that are only on some other remote branch are scanned again. It
uses the repository's `.betterleaks.toml` and `.betterleaksignore` when they exist.

A finding blocks the push and shows rule, `file:line`, commit and fingerprint, never
the value. It also blocks when it cannot tell: scanner missing or changed, an
unreadable range, or a configuration that does not find a planted fake token. To get
past it, `git push --no-verify` is git's own switch.

It leaves alone a `pre-push` hook it did not write, that you changed since, or that is a
symbolic link. It does
not write into a hooks directory the repository tracks, or into one outside the
repository (a global `core.hooksPath` runs for every repository); add
`opgate hook pre-push "$@"` to that hook instead. `opgate hook status` exits 1 when a
push from there would not be scanned.

## Approval windows (`unlock` / `grants` / `lock`)

```bash
opgate unlock .env                     # let Claude read this file for 60 minutes
opgate unlock --minutes 480 .env       # longer, up to 8 hours
opgate grants                          # which windows are open, and for how long
opgate lock                            # close them all now
opgate lock .env                       # close exactly one file
```

`unlock` takes one Touch ID. Inside the window the hooks do not block a read of that
file, and show it as it is when the command does nothing else: `cat .env`,
`grep PORT .env`, `cd api && cat .env | sort`. Any other command in the same line
(`cat .env; env`, `cat .env notes.txt`, `source .env`, python, awk, a long option such as
`--color`) gets the whole output redacted as usual.

These affect the hook layer only. They cannot skip a Touch ID prompt, cannot reach the
vault, and never open direct `op` calls. A window is keyed by **resolved path**, so
unlocking `.env` does not open `.env.production`, and a command reading two secret
files needs both windows.

`opgate doctor` warns when a window is still open. Why this is a different trade from
the removed `OPGATE_TTL`: see `security-model.md`.

## You may see two prompts in a row

The 1Password authorization session expires fairly quickly. When it has, one `opgate`
command shows **two** dialogs: opgate's own Touch ID sheet (naming project, variables
and command), then 1Password's own prompt to reopen the CLI session. Those are two
different layers, not a bug. If `op` reports `authorization timeout`, unlock the
1Password app again.

The Touch ID sheet appears every time and never reuses a recent unlock — verified via
`touchIDAuthenticationAllowableReuseDuration = 0`. When two sheets appear seconds
apart it is easy to tap the wrong one; read the description line before you do.

## Exit codes

| Code | Meaning                                                                                                            |
| ---- | ------------------------------------------------------------------------------------------------------------------ |
| `77` | You declined at the Touch ID sheet — the command did not run                                                       |
| `78` | The prompt could not be shown, or the gate binary does not match the hash recorded at build time → `opgate doctor` |

## The log

`~/.local/state/opgate/access.log` (chmod 600), tab-separated:
`time · status · caller · project · action · variable names`. It holds no values.

Statuses relating to approval windows: `GRANT` (opened; the action field is `unlock`,
or `auto` in records from before 0.8.0), `GRANT-USED` (one time a hook let something through because of a window),
`GRANT-REVOKED`. A grant that exists with no matching `GRANT` record is a sign
somebody wrote the file themselves — that is **evidence**, not a blocking mechanism.

# Security model — what is protected, and what is not

Read the "what is not" part first. A security mechanism you have misunderstood is
worse than none at all, because it manufactures confidence with nothing under it.

## The accurate claim about this tool

`opgate` is a **cooperative control** plus a layer of **accident prevention**. It
binds whoever calls it. It is **not** a sandbox and it **cannot** constrain a
process that deliberately goes around it.

That is inherent, not a weak implementation: 1Password authorizes `op` per
**terminal session**, for about ten minutes, renewed on each use, and that
authorization is inherited by every child process. Anything that can run a command
as you can call `/opt/homebrew/bin/op` directly and skip this tool entirely. Real
enforcement would need a broker the agent cannot reconfigure, replace or route
around, in an environment where the agent cannot see `op` at all — that is a
different architecture, not a patch.

So the accurate claim is: **every time `opgate` reads from or writes to the vault, it
asks for your Touch ID.** Not "every secret access on this machine requires Touch ID".

What deliberately does not go through the gate, and why:

- `scan` and `import --dry-run` read plaintext `.env` files on disk. The file is
  already sitting there and `cat` can read it; the gate adds nothing. Neither prints
  a value.
- `scan`, `items` and `doctor` read vault **metadata** (item titles, category, tags)
  via `op item list`. No field values are in that.
- `import` and `put` also read metadata **before** asking for a fingerprint, so they
  can refuse early (an item that is not opgate's, two files deriving one item name).
  `import` reads one extra field, `opgate_source` — a path. The reason: refusing
  _after_ you have touched the sensor wastes the one thing this design spends
  sparingly. An item's actual secret values are only read **after** approval.

A reviewer correctly pointed out that an earlier version read the **whole** item —
every concealed value — into shell variables before you had a chance to say no. Not
any more.

## The two problems being solved

Two different problems, usually conflated:

1. **Secrets sitting plaintext on disk.** Any process, any agent that can read the
   file gets them. Solved by moving them into 1Password.
2. **Secrets reaching the model's context.** This one is new; a traditional `.env`
   did not have it. When an agent runs `cat .env` or `op read`, the value enters the
   transcript and is shipped to the model provider, where it may be retained. Solved
   by never letting a secret travel through the agent's stdout.

Problem 2 is why `opgate` has no `read` command, and why `op run` — which masks its
own output — is the primary primitive rather than `op read`.

## The layers

**Layer 1 — the Touch ID gate.** `touchid-gate` uses LocalAuthentication with
`touchIDAuthenticationAllowableReuseDuration = 0`, so macOS does not reuse a recent
unlock and the sheet appears every time. No TTL, no cache, no environment variable
that turns it off. The path to the binary is pinned at
`~/.local/share/opgate/bin/` — `XDG_DATA_HOME` is deliberately not honoured, because
otherwise anyone who can set an environment variable could point it at a fake gate
that exits 0.

**Layer 2 — masking.** `op run` replaces secret values with
`<concealed by 1Password>` in the child process's stdout and stderr. `--no-masking`
is never used.

**Layer 3 — the hooks.** Block direct `op read` calls and reads of an existing
plaintext secret file, and replace secret values in what Bash, Read and Grep print.
Accident prevention, not a sandbox. `opgate unlock` opens **one file for 60 minutes** —
see "Approval windows" below.

**Layer 4 — the pre-push scan.** `opgate hook install` puts a secret scan in a
repository's own `pre-push` hook. It is the only layer about secrets in source code:
the others watch what reaches the model. See "The pre-push scan" below.

**Layer 5 — the audit log.** `~/.local/state/opgate/access.log`, chmod 600. It holds
variable names and references only, never values. It is neither signed nor
tamper-proof, and `OPGATE_CALLER` is set by the caller, so the caller field is a hint
rather than an authenticated identity.

## Known ways around it

Listed here rather than left for you to discover later.

**Not fixable at this layer:**

- **Calling `op` directly.** Once the 1Password session is authorized,
  `op read op://…` works without touching the gate. The hook covers this path in
  Claude Code; Codex has no hook system, so nothing covers it there.
- **The child command is arbitrary code.** After you approve, `opgate run -- npm run
dev` hands the secrets to a process whose `package.json` the agent may have just
  edited. The sheet says "npm run dev", not what will actually run. **Read the
  command on the sheet**, and remember that approving a command means trusting it.
- **`PATH` is trusted.** A fake `pbcopy` receives whatever `opgate copy` sends.
- **Secrets in a child's environment are visible** to other processes running as the
  same user. That is inherent to `op run`, and
  [1Password says so plainly](https://www.1password.dev/cli/secrets-environment-variables).
  Not a flaw in `opgate`, but you should know.
- **Literal values in `.env.op`** are not secrets resolved by 1Password, so `op run`
  does not mask them. `opgate list`, `run` and `doctor` all warn about them.
- **`op://` variables already in the environment** (`export X=op://…` in a shell
  profile) are resolved by `op run` on _every_ invocation. `run` and `exec` list them
  on the sheet but do not block them — they are yours.
- **`op run`'s masking is exact string matching.** `env | base64` inside the child
  command carries the secret out in an encoding the masking does not recognise. That
  is a 1Password limitation, and it is why "read the command on the sheet" is not
  empty advice.
- **A failed command's output cannot be redacted.** Claude Code runs
  PostToolUseFailure instead of PostToolUse when a command exits non-zero, and that
  event cannot replace the output (measured on 2.1.358). The hook can only tell you, so
  that you can rotate. The read guard still covers `cat .env; false`.
- **Redaction knows shapes and names, nothing else.** A bare value with no known prefix
  and no secret name beside it goes through: `echo "$DB_PASSWORD"`, a password in prose,
  a short password in JSON (`"password": "hunter2"`). It also lets values through that
  read as fixtures or resource names (`DB_PASSWORD=app_local_pass`,
  `STAGING_SECRET=acme-staging-secrets`), because redacting those made ordinary code
  unreadable. A real secret that contains the word `test` or `local` between separators
  is in that group. So is a password that has the exact form of a shell variable
  (`$tr0ngpass`), and one with spaces that starts with a short word, unless the line
  stands among other `NAME=value` lines as in the output of `env`.
- **Notebooks, images and PDFs** opened with Read, MCP tools, and output streamed by
  Monitor are not redacted.
- **The original output is still captured by telemetry** when OpenTelemetry export is
  on; Claude Code records it before the hook runs.

**The `op` rule** matches tokens without understanding context: `git commit -m
"docs: op read"` is blocked by mistake because the two tokens sit next to each other.
The window is 6 tokens after `op`, so prose mentioning `op` and `read` further apart
gets through. Accepted.

**The secret-file rule** parses the command (`scripts/lib/secret_reads.py`), and does
not follow everything: `find -exec cat`, `echo .env | xargs cat`, `git show HEAD:.env`,
a path built at run time, the positional parameters of `bash -c`, a remote shell, a
harmlessly named symlink, a search over a bare `*`, `**/` inside `node_modules` or past
the first second of walking, a Grep past the first 20,000 entries of a tree. Redaction is
what stands behind those, and it does not read encodings or tables: `xxd` and
`column -s= -t` over such a path come out as they are. A command it cannot parse is blocked when it names both a reader and an
existing secret file. When python3 is missing or the call itself is unreadable, every
command that names a secret file is blocked; one that only holds a wildcard is not, or
such a machine could run almost nothing.

It also blocks some commands that print no content, on purpose. Inside python, node,
ruby, perl or php code every quoted secret name counts as a read, so
`python3 -c 'print(".env")'` is blocked: telling a mention from a read there would open
more than it closes. `x=$(cat .env)` and `read -r x < .env` are blocked because the next
command can print `$x`, and an assignment or a `cd` that may not run is taken as one that
did. Where bash and zsh read a line differently (`$files[1]`, `**/`, `$cmd` with a space
in it), a file that either of them would print counts.

**Patched, but only a speed bump:**

- **Replacing the gate binary.** It lives in a directory you own, so anything running
  as you can overwrite it. `opgate build` records its sha256 and the gate checks it
  before running, writing a `TAMPER` record to the audit log and exiting 78 on a
  mismatch. This is **tamper evidence, not tamper proofing** — whoever can write the
  binary can write the hash file too. Its value is turning a one-environment-variable
  move into a deliberate act that leaves a trace.

**Removed outright:**

- `OPGATE_GATE=none` and the `sudo` fallback — both disabled layer 1 through an
  environment variable, which is precisely the thing being guarded against. `sudo`
  was worse: under a `NOPASSWD` configuration, `sudo -v` succeeds silently, asking
  nothing.
- `OPGATE_TTL` — the marker was a predictable file in a writable directory, so
  creating one yourself skipped the prompt. The marker key did not include the
  command or the reference either, so approving one `exec` opened every other `exec`
  in the same directory. The **layer 3** approval window reuses that idea at a very
  different layer — read "Approval windows" before concluding they are the same thing.

## Why the hooks do not ask

They used to. The guard answered "ask" when a command held a reader word and a
secret-looking name anywhere in it, and an approval opened a 60-minute window. Replaying
two weeks of real sessions (45,863 Bash calls) through that rule gave 315 matches: 202
only mentioned a name inside a heredoc, 107 named something no program was going to
open, 5 were certain reads. The window did not help either. It was only recorded in
permission modes where the code assumed a prompt is shown, and `auto` and
`bypassPermissions` were not on that list, although a hook's "ask" does prompt there.

A prompt that is wrong nine times in ten trains you to say yes, so it protected nothing.
Now the rule is precise, the answer is "deny" with the route to take instead, and the
broad part of the job moved to redaction, which looks at what actually came out.

## Approval windows — layer 3 only

A window says: the contents of this one file may reach the model until the time is up.
The read guard lets the file through (it stays silent and the normal permission flow
applies; it never answers "allow") and redaction leaves it alone.

- **`opgate unlock --minutes N <path>…` is the only way to open one**, and it is Touch ID
  gated even though it moves no secret value. That is what makes a window traceable:
  every one opened legitimately has a `GRANT` record in `opgate audit`.
- **Per file, by resolved path.** Opening `.env` does not open `.env.production`,
  and a command that touches two secret files needs both windows open.
- **Only that file's output.** Output is shown as it is only when every command in the
  line is on a short list: `cd`, literal `echo`, `printf`, `test` and assignments, and
  readers that print their input and nothing else, with options known to keep it so
  (`Reader.alone` in `secret_reads.py`). Everything not on the list gets the whole output
  redacted: `cat .env; env`, `cat .env notes.txt`, `source .env`, python, awk, a function
  definition, a Grep over a directory. An earlier version listed what was *not* allowed
  and forgot `export`, `set` and whatever writes to stderr, so every other secret in the
  environment went through beside an open file.
- **Never over the `op` rule.** A window makes a plaintext file readable. It has no
  effect on the branch that blocks direct `op` calls, which stays denied.
- **The default length is a constant, not an environment variable.** A knob that widens a
  security window is a knob the guarded thing can turn. `unlock` may ask for longer (up
  to 8h) because that number appears on the Touch ID sheet before it takes effect.
- **Unparsable is not approved.** A grant file with the wrong version, a non-numeric
  expiry, or a path that does not match the file being opened is treated as no grant.

### Why this is a different trade from `OPGATE_TTL`

`OPGATE_TTL` cached **layer 1** — the Touch ID gate on the vault itself. Forging its
marker file bought you real secret values without a fingerprint, and the key did not
include the command, so approving one `exec` opened every `exec` in the directory. It
deserved to be removed.

A layer-3 window caches the answer to "may I open a file that is already sitting
plaintext on your disk". Layer 3 is explicitly the accident-preventer, not the
sandbox: an agent that _wants_ that file can already reach it with a command the
tokenizer does not recognise, so the window does not lower the ceiling. What it does
raise is the accident surface — for one named file, for one hour, in a session you
were part of.

Forging a grant is still possible; it is a file in a directory you own. The answer is
evidence rather than prevention, the same trade as the gate binary hash: every window
opened writes `GRANT` and every window used writes `GRANT-USED`, so a grant with no
matching record in `opgate audit` is a forgery you can see. `opgate grants` lists what
is open, `opgate lock` closes it, and `opgate doctor` warns about any window it finds.

## The pre-push scan

`opgate hook install` writes a `pre-push` hook that runs a pinned Betterleaks over the
commits a push sends. What it relies on, and what it does not see:

- **What the remote already has is asked narrowly.** A commit is skipped when it is in
  the sha git reports for the branch being updated, or in your copy of the remote's
  default branch. Your copies of other remote branches are not trusted: they outlive a
  branch that was deleted on the remote, perhaps because of the secret in it. The price
  is that commits of a stacked branch are scanned again.

- **The scanner's "clean" is checked, not believed.** An empty configuration file makes
  Betterleaks report "no leaks found" with exit 0, and so does an allowlist that matches
  every path. So every run first has to find a random fake token, committed to a file in
  a throwaway repository, with the same configuration. A configuration that switches off
  other rules, or allowlists the one path your secret is in, still passes. A range it cannot read ends in "no leaks
  found in partial scan"; that blocks. The binary's SHA-256 is checked before it runs, and
  none of your `BETTERLEAKS_*` or `GITLEAKS_*` variables reach it.
- **History counts.** A secret added in one commit and deleted in the next is still sent,
  so it is still found. What a merge commit itself changed is scanned too.
- **It is a convenience against mistakes.** `git push --no-verify` skips it, a repository
  without the hook has nothing, and a `.betterleaksignore` line silences a finding. The
  scan in CI is the one nobody can skip; this one is there because CI finds the secret
  after it is on the server.
- **Not seen:** files git treats as binary (including those marked `-diff` in
  `.gitattributes`), tag messages, submodule contents, and what an octopus merge changed.

## What the prompt says, and what it does not

The Touch ID sheet names the project, the `.env.op` file, the list of variables and
the command about to run. It is **not** cryptographically bound to what happens next:
the file is re-read after you approve, so a background process could swap it while
you are deciding. For the threat model here — an agent leaking by accident, not an
active attacker — that is acceptable. Just do not mistake it for a commitment.

`opgate exec` shows the **whole reference**, not only the variable name, because
`DATABASE_URL=op://Prod/admin/root` and a dev reference look identical when you only
see the name.

## Why there is no `opgate read`

This question keeps coming back. The answer: for a command that prints a secret to
stdout, _every_ use of it pushes the value into the transcript. There is no safe way
to use it, so there is no command.

| You want to                           | Use                                                    |
| ------------------------------------- | ------------------------------------------------------ |
| Run a command that needs a secret     | `opgate run -- <cmd>`                                  |
| Paste a secret somewhere by hand      | `opgate copy <ref>`                                    |
| Satisfy a tool that insists on a file | `opgate inject -i tpl -o out` (out must be gitignored) |

If a genuine fourth need turns up, add a purpose-built command that delivers the
secret exactly where it is needed — do not add `read`.

## `inject` — the one operation that leaves plaintext behind

That is what it is for. The guard rails:

- Refuses `/dev/*` and `/proc/*` even with `--force`, because `-o /dev/stdout` turns
  a "write a file" command into writing straight into the transcript.
- Refuses symlinks, FIFOs, sockets and anything that is not a regular file.
- Resolves the path (`..` and symlinked directories) before checking it.
- Requires `git check-ignore` unless `--force`.
- `umask 077` plus `chmod 600`.

What `git check-ignore` does **not** tell you: whether the file is inside a Docker
build context, whether it gets backed up, cloud-synced or indexed, whether someone
will `git add -f` it, and whether `.gitignore` changes later. Delete the file when
you are done with it.

## If you suspect a secret leaked

Rotate it. Nothing else is worth doing first. A value that reached the transcript
cannot be taken back, and `opgate audit` tells you which secrets were touched and
when, so you know what to rotate.

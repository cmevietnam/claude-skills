# Setting up a knowledge repository

The names below are those of a project `shop` with the code in `../shop`.

## 1. Look before you move

- List where documents are: tracked folders (`docs/`, `plans/`, also inside parts of the code), untracked and ignored
  files, other worktrees, `~/.claude/plans` (Claude Code deletes files there after 30 days) and
  `~/.claude/projects/<folder>/memory`, Word and PDF files outside every repository.
- Back up what exists in one place only (`backup.md`) before anything else.
- `git worktree list` and the open pull requests: a plan that a branch still changes cannot move yet.

## 2. Make the repository

```sh
kb-init new ../shop-knowledge --project shop --title "Shop" --knowledge-url git@github.com:example/shop-knowledge.git \
  --code-url https://github.com/example/shop --branch main
cd ../shop-knowledge && git init -b main && tools/kb.py setup
tools/kb.py audit ../shop > audit.tsv        # outside git: it is only for reading
```

What the proposals mean:

| Proposal | Because | What to do |
| --- | --- | --- |
| `stay` | a tool or a reader looks for it by its name or folder | nothing |
| `mirror` | a file that is no document names it | a comment that names a report is history: it may move, `kb graph <old path>` still finds it. A document that a test reads, or that states a contract the code implements, stays |
| `move` | nothing names it | it moves, or is dropped |

`private_values` counts email addresses, phone numbers, public IP addresses and amounts of money. `kb check` refuses each
of them until `meta/values.tsv` lists it, so read those files first: sample data is listed, real data is removed or the
document stays out (`meta/restricted.tsv` then says that it exists and whom to ask).

## 3. Import into a folder, and read it

Write one rule per folder under `sources` in `knowledge.yaml`: `destination` is the new folder, `type` is doc, feature,
plan, research, note or business. `other_files` says what happens to files that are not Markdown: `archive` (text only),
`keep`, `drop` or `refuse`. Raw reports of agents go to `archive/`, which the search leaves out by default.

```sh
tools/kb.py import --to /somewhere/outside/staging
```

It stops at the first conflict it cannot decide (two files for one name, a plan folder without `plan.md`) and writes
nothing. An imported plan is `unverified` until somebody compares it with the code. The user reads the folder; then it
is copied into the repository, the gated files are approved (`tools/kb.py approve <file> --note "who, where, when"`),
and the first commit is made. `tools/kb.py check` and `tools/kb.py scan --staged` must pass.

## 4. The remote

A private repository. For the daily mirror, a read-only deploy key of the code repository goes into the secret
`CODE_READ_KEY`; the user adds both, a key is never shown or pasted in a conversation. Actions needs permission to write
contents. Run the workflow `Sync mirror` once by hand and see its commit.

A first push of many documents over HTTPS can fail with `HTTP 400` and "the remote end hung up unexpectedly": git sends
more than its 1 MB buffer in pieces. Repeat it once as `git -c http.postBuffer=157286400 push -u origin main`.

## 5. The code repository

```sh
kb-init code . --project shop --title "Shop" --knowledge-url git@github.com:example/shop-knowledge.git \
  --code-url https://github.com/example/shop
```

- `scripts/ci/moved-docs.txt`: every moved place, what is kept, and `until` lines for plans on open branches.
- CI runs `scripts/ci/check-moved-docs.sh` and its self-test on every event, not only when code changed.
- Remove exactly the files the manifest lists: `meta/manifest.tsv` rows with the action `moved` = files removed.
- Grep for readers first: a test or a script that opens a moved file breaks. Links to moved files are corrected.
- The pointer in the project's `CLAUDE.md`:

```markdown
## Knowledge repository (plans, research, decisions, notes)

They live in `example/shop-knowledge`, a clone beside the main checkout, not here.

- **Look there before reading files one by one**: `scripts/kb find <words>`, `scripts/kb graph <id or old path>`. A result
  marked `unverified` or `superseded` is history: say so when quoting it.
- **Plans, reports and research are committed there**: `scripts/kb edit <name>`, write in the folder it prints, then run
  the `save` command it prints. A draft may sit untracked here.
- **Documents code cites stay here**: edit them here, never the copy under `mirror/` there.
- No production figures, personal data or credentials there.
```

## 6. See that it works

- Write 20 or so questions with their right section into `meta/eval.yaml` before looking at results, and run
  `tools/eval.py meta/eval.yaml`. Questions in another language than the documents are missed; that is expected.
- From the main checkout, a worktree and a fresh clone: `scripts/kb find` gives the same answer.
- Break one rule on purpose and see `kb save` refuse it. Push a planted test secret from a throwaway worktree and see
  the push hook refuse it.

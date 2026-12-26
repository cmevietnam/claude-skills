# {{title}} knowledge

Plans, research, decisions, notes and documents about {{title}}: the first place to look, for people and for
agents. Code and the documents tied to code live in [`{{project}}`]({{code_url}}); a read-only copy
of those documents is under `mirror/`.

## Set up

```sh
# beside your {{project}} checkout
git clone -c core.hooksPath=.githooks {{knowledge_url}} {{knowledge}}
{{knowledge}}/tools/kb.py setup   # the secret scanner
```

Python 3.9 or later and git are enough. There is nothing else to install and nothing to keep running.

## Search

| Command | Answers |
| --- | --- |
| `tools/kb.py find rollback ledger` | the five best sections: live documents first, old plans after them. The search compares words and translates nothing: ask in the language the documents are in. Vietnamese works without accents |
| `tools/kb.py find rollback --budget 3000` | the same, with the text of the sections, up to about 3000 tokens |
| `tools/kb.py find ... --archive` | raw agent reports too |
| `tools/kb.py graph feature:some-feature` | plans, PRs, migrations and code related to a feature. `--depth 2` goes further, `--mentions` adds what is only named in the text |

A path that code or an old document still names (`plans/reports/x.md`) works too: `graph` prints where that file is
now.

Inside `{{project}}`, `scripts/kb` does the same and reads that checkout's own copy of the mirrored documents.

## Edit

The clone is only read. Every piece of work gets its own worktree:

```sh
tools/kb.py edit my-change                       # prints the folder to work in
../{{knowledge}}.worktrees/my-change/tools/kb.py save -m "docs: what changed"
tools/kb.py edit --done my-change
```

`save` checks the rules, looks for secrets, commits, merges `main` and pushes to it. It stops and says why when a
rule is broken.

- **`mirror/` is not edited here.** Change the document in its own repository; the copy follows the next day.
- **The owner approves** changes under `notes/` and `business/`, images, the settings, and plans with a restricted
  companion: after the owner said yes, `tools/kb.py approve <file> --note "who, where, when"`. This is a rule, not a
  lock.
- **No production figures, phone numbers, addresses or prices** unless `meta/values.tsv` lists that exact value.
  Documents that hold them stay outside; `meta/restricted.tsv` says they exist and whom to ask.

## What is where

| Folder | Holds |
| --- | --- |
| `docs/` | product, design and engineering documents that belong to no code |
| `features/` | one page per feature: state, decisions and why, plans, PRs, limits |
| `plans/` | one folder per plan; `plan.md` has the status for all of it |
| `research/`, `notes/`, `business/` | research; dated copies of Claude's memory notes; business documents as text |
| `mirror/<repo>/` | read-only copies, with the commit they came from in `SOURCE.json` |
| `archive/` | raw reports, left out of search by default |
| `meta/` | where every file came from, approvals, and what is kept elsewhere |

Every file in `docs/`, `features/`, `plans/`, `research/`, `notes/` and `business/` starts with front matter; `kb
check` says what is missing. Statuses: active, paused, shipped, superseded, abandoned, archived, unverified.

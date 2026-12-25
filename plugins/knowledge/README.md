# knowledge

One private repository per project for plans, research, decisions and notes, beside the code: the first place people and
agents look. Documents that code depends on stay with the code and are mirrored into it, read-only, every day.

- **Search without a server**: full text over Markdown sections and a table of relations in one SQLite file, rebuilt when a
  file changed. Python 3.9 and git, nothing to install.
- **A gate before every push**: rules for front matter, private values and the owner's approvals, and a secret scan that
  fails when it cannot prove that it ran (a pinned scanner, planted canaries, a byte count).
- **One worktree per change**: `kb edit`, then `kb save` checks, scans, merges and pushes.
- **Encrypted backups** of what exists on one machine only, tested by restoring them.

```sh
claude plugin marketplace add cmevietnam/claude-skills
claude plugin install knowledge@hieuvo-skills
```

```
bin/kb-init          make a repository, add the code side, update the tool of an existing one
template/tool/       the tool, its tests, the push hook and CI: copied as they are, replaced by `kb-init update`
template/project/    README, agent instructions, the mirror job: copied once, then the project's own
template/code/       scripts/kb and the CI guard for the code repository
tests/               tests of kb-init; the tool's own tests are in template/tool/tests
```

```sh
python3 -m unittest discover -s plugins/knowledge/tests
python3 -m unittest discover -s plugins/knowledge/template/tool/tests   # about two minutes; needs `kb.py setup` once
```

Start with the skill (`skills/knowledge/SKILL.md`); the steps are in `skills/knowledge/references/setting-up.md`.

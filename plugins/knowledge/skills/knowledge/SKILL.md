---
name: knowledge
description: Set up and keep one knowledge repository for a project's plans, research, decisions and notes, searchable by people and agents with `kb find` and `kb graph`. Use when the user wants the documents of a repository collected or moved out of the code, asks which documents should stay with the code, wants plans that exist on one machine only to be backed up, asks to update the `kb` tool of an existing knowledge repository, or wants the same set-up for another project. To search or edit a knowledge repository that exists already, its own README is enough.
---

# A knowledge repository

One private repository per project, beside the code. The documents that code depends on stay with the code and are
copied into it every day, read-only; everything else moves. The tool (`kb`) is copied into the repository, so people
and CI need Python 3.9 and git, not this plugin.

`kb-init` (on PATH while this plugin is on):

| Command | Does |
| --- | --- |
| `kb-init new DIR ...` | a new repository: tool, tests, push hook, CI, settings. Nothing is committed |
| `kb-init code DIR ...` | `scripts/kb` and the CI guard against moved documents coming back, in the code repository |
| `kb-init update DIR` | the tool of an existing repository becomes this version's; its settings stay |
| `kb-init diff DIR` | which files of the tool differ from this version |

## Set one up

Read `references/setting-up.md` and follow it. In short, with the stops where **the user decides**:

1. **Save what exists in one place only first**: `references/backup.md`.
2. `kb-init new`, then `kb audit <code checkout>`: a table that proposes move, mirror or stay for every document.
   **Stop: the user reads the table.** It is a proposal made from file names and citations; it understands nothing.
3. Write `sources` and `mirrors` in `knowledge.yaml`, `kb import --to <folder outside the repository>`.
   **Stop: the user reads that folder** (production figures, personal data, other people's secrets) before the first
   commit. History cannot be cleaned quietly afterwards.
4. Create the remote repository, private, and push. **Stop: ask for its name and owner; creating it is the user's
   decision.**
5. In the code repository: `kb-init code`, the list of moved places, the removal of the moved files, the pointer in its
   `CLAUDE.md`. **Stop: a pull request the user merges.** A plan that an open branch still changes stays until that
   branch merges (`until` in `moved-docs.txt`).

## Rules that hold afterwards

- The clone is only read. Work happens in `kb edit <name>`, and `kb save` checks, scans for secrets and pushes.
- Never edit `mirror/`: the original is in the code repository.
- `kb approve` records the user's own yes to exactly these file contents. Never run it without that yes.
- Change the tool here, in the plugin, with a test, then `kb-init update` in each repository. Never in one repository.
- The search compares words and translates nothing. Before saying "not found", ask two or three ways, in the language the
  documents are in.

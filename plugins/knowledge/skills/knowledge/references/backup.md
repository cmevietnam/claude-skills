# Backups of what exists on one machine only

`knowledge-backup.py` streams changed documents and unpushed commits into archives encrypted with `age`, in a folder that a
sync client uploads (written for Google Drive on macOS: an archive counts as stored only once Drive has given it a server
id). It never replaces or deletes an archive, and never writes anything unencrypted.

1. The user makes the key pair and keeps the private key in a password manager only: it never appears in a file, a
   command line or the conversation. The public key (`age1...`) goes into the settings.
2. `~/.claude-knowledge/backup-sources.json`, mode 600: `recipient`, `destination` (the synced folder), `repositories`
   (their unpushed commits and untracked documents) and `folders` (documents outside git). The script's own header and
   `load_config` say what each entry holds. One file serves every project on the machine.
   A folder's documents are always taken; `"all_text": true` adds its scripts, tables, HTML and SVG under 1 MB. Other
   pictures, fonts, logs, JSON and files named like a secret are never taken: keep those somewhere else.
3. `tools/kb.py setup --session-hooks` shows the change to Claude Code's user settings and asks: back up at the end of a
   session, warn at the start of one when backups do not land. The hook lives in the user settings and not in this
   plugin, because a plugin's hook gets no extra time when a session ends.
4. **A backup counts once it was restored.** The user runs
   `pbpaste | ~/.claude/hooks/knowledge-backup.py restore --into ~/.claude-knowledge/restore-test` with the private key on
   the clipboard, reads the verdict, and deletes that folder.

# Working in this repository

Read `README.md` first. In short:

- Search with `tools/kb.py find <words>` and `tools/kb.py graph <id>` before reading files one by one. Trust a result
  marked active or shipped; one marked unverified or superseded is history, say so when you quote it.
- The search only compares words: ask in the language the documents are in, and try two or three wordings before
  saying that something is not here.
- Never edit in the shared clone: `tools/kb.py edit <name>`, work in the folder it prints, then `save` from there.
- Never edit `mirror/`. Never add a file under a gated path, or an approval, without the owner's own yes in this
  conversation.
- `tools/`, `tests/`, `.githooks/` and `.github/workflows/check.yml` are copies: `tools/VERSION` says of which version of
  the `knowledge` plugin. Change them there, then run `kb-init update` here. Never edit them in this repository.

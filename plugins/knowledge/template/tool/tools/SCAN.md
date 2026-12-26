# `kb scan`: contract

`kb scan` is the control that keeps a secret out of this repository's history. `kb save` runs it before a commit
and before a push, the pre-push hook runs it for a plain `git push`, and CI runs it on `main`. It fails closed:
whatever it cannot read, run or understand is a FAIL.

## Usage

| Command | What is read |
| --- | --- |
| `kb scan --staged` | every file whose index entry differs from `HEAD` (all of the index when there is no commit yet), as it is **in the index**, not in the working tree |
| `kb scan --range A..B` | every object reachable from `B` and not from `A`. `B` alone means all of its history. An `A` made of zeros means the same as no `A` |
| `kb scan --push` | the lines git gives a pre-push hook on stdin (`<local ref> <local sha> <remote ref> <remote sha>`). A deleted ref (local sha all zeros) adds nothing. The remote name of every other ref is read too. A new ref (remote sha all zeros), or a remote sha that is not in this clone, is read as "reachable from the local sha and from no `refs/remotes/*` ref". No line at all is a pass that says so |

Exit codes: 0 pass, 1 fail, 2 wrong usage.

## What is scanned

For a range or a push, everything the push sends: the full content of every new blob, every new commit object and
annotated tag object (their messages count), and the names of the changed paths. For `--staged`: the blobs and their
paths. The objects are read as a push sends them: a `git replace` or a graft of this clone has no effect. Each item is written once, under a neutral name (`<number>.txt`), into a private temporary folder: under
its own name the scanner would skip images, lock files and archives without a word, and would relax some rules in
test folders.

A blob must be valid UTF-8 without a NUL byte, or a PNG, JPEG, GIF or WebP image by its first bytes (images are
scanned too, and counted). Anything else fails with `not-text`: the scanner reads no zip content and finds nothing
in UTF-16. So an image that holds a zip archive fails too, and UTF-16 text inside an image is also written as plain
text (its line numbers are those of that text). Compressed text inside an image is not read: images need the owner's
approval (`kb check`). A submodule or a symbolic link in the scanned change fails with `not-a-file`.

## The run

- The scanner is `<cache>/betterleaks/<version>/<platform>/betterleaks`, where `<cache>` is `$KB_CACHE` or
  `~/.cache/kb`, and `<platform>` is `darwin-arm64`, `darwin-x64`, `linux-arm64` or `linux-x64`. Its SHA-256 must
  equal `binary_sha256` in `knowledge.yaml` **before** it is run.
- It runs in `dir` mode on the temporary folder, named relative to the working directory (a rule may spare every path
  below a folder `tests`, and `TMPDIR` may be there), with `--config <scanner.config of the repository>`,
  `--ignore-gitleaks-allow`, `--redact`, `--exit-code 0`, a JSON report, an empty folder as working directory and
  as `-i`, and an environment holding only `PATH` and a temporary `HOME`: no `BETTERLEAKS_*` or `GITLEAKS_*`
  variable of the caller reaches it. An ignore or allow file inside the scanned content has no effect.
- Every canary of `knowledge.yaml` (at least one; one of them for the generic rules) is planted in its own file with fresh random values on every run, also when
  there is nothing else to scan.
- A run longer than 120 s is stopped and fails. `KB_SCAN_TIMEOUT` (seconds) can make this shorter, never longer.
- The temporary folder is mode 700 and is removed on success, failure, Ctrl-C and SIGTERM.

## Pass

All of: the scanner exited 0; the report is a JSON list whose entries have `RuleID`, `File` and `StartLine`; each
canary was reported in its own file by its own rule; no other finding; and the number in the scanner's
`scanned ~N bytes` line equals the bytes written, canaries included.

## Output

The last line of stdout is the verdict, and it is the only line that starts with `kb scan:`

```
kb scan: PASS files=12 images=1 commits=3 bytes=48213
kb scan: FAIL <reason> <detail>
```

`files` counts different blobs (images included), `commits` the commit objects, `bytes` everything written except the
canaries.
Reasons: `scanner-missing`, `scanner-checksum`, `scanner-exit`, `scanner-timeout`, `report-invalid`,
`canary-missed`, `bytes-mismatch`, `not-text`, `not-a-file`, `range-invalid`, `finding`, `internal`.
Each finding is one line above the verdict: `  <rule> <path>:<line>`, `  <rule> commit <sha> message`,
`  <rule> tag <sha> message`, `  <rule> a file name` or `  <rule> a ref name`. **No value of any scanned content, canary or matching line
is ever printed**, on stdout or stderr, and a path that is itself a finding is not printed either. When several
reasons apply, any of them may be named, but a finding is always listed.

## Limits

- "No `refs/remotes/*` ref" covers every remote of the clone: with two remotes, what one of them already has is not
  read again when it is first pushed to the other. This repository has one.
- A `knowledge.yaml` that cannot be read ends with exit code 1 and no verdict line. Callers use the exit code.
- A scanner finds what its rules describe. A password in running text, or a personal detail, is not a secret to it:
  that is what `kb check` and the owner's approval are for.

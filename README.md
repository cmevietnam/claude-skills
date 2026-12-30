# claude-skills

A personal Claude Code plugin marketplace: skills shared across every project, installed
once at user scope.

## Install

```bash
claude plugin marketplace add cmevietnam/claude-skills
claude plugin install onepassword@hieuvo-skills
```

Local development, without going through the marketplace:

```bash
claude --plugin-dir ./plugins/onepassword
# after editing: /reload-plugins
```

## Plugins

| Plugin                                                | What it does                                                                                                                                                                                                                                                                                                                                                                                                 |
| ----------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| [`onepassword`](plugins/onepassword)                  | Reach secrets in 1Password behind a Touch ID gate on every use, keep secret values out of the model's transcript without prompting, and scan every `git push` for secrets.                                                                                                                                                                                                                                   |
| [`linode`](plugins/linode)                            | Work with Linode inside the project's tag boundary: resources are created with the project tag, and writes to another project's resources are refused.                                                                                                                                                                                                                                                       |
| [`review`](plugins/review)                            | Adversarial review with two independent Claude reviewers, Opus 5.5 and Sonnet 5.5, plus a script that tells a quiet sub-agent from a hung one and confirms which model each reviewer ran on.                                                                                                                                                                                                                 |
| [`codex`](plugins/codex)                              | Run OpenAI's Codex CLI as a second opinion, and require every finding to reach the user verbatim before any code is changed.                                                                                                                                                                                                                                                                                 |
| [`antigravity`](plugins/antigravity)                  | Run Google's Antigravity CLI (`agy`) headless as a second-opinion reviewer — and refuse to trust its exit code, which reports SUCCESS on runs whose every tool was denied and whose output is empty.                                                                                                                                                                                                         |
| [`deepseek`](plugins/deepseek)                        | Run DeepSeek V4.1-Flash at effort max through a pinned DeepSeek Harness (`dsh`) inside a macOS Seatbelt read fence, with dsh's shell, web, subagent and upload defaults turned off — and refuse to call a run a review unless it proves it: a completed turn, a per-run VERDICT nonce, and real reads of the files under review.                                                                             |
| [`knowledge`](plugins/knowledge)                      | Give a project one repository for its plans, research, decisions and notes: search without a server, a check and a secret scan before every push, a daily read-only mirror of the documents that stay with the code, and encrypted backups.                                                                                                                                                                  |
| [`k8s-local`](plugins/k8s-local)                      | Run a project's whole stack on a local Kubernetes cluster: build straight into the cluster's image store, refuse any context whose name and API server address are not local, and keep the datastores throwaway.                                                                                                                                                                                             |
| [`github-project`](plugins/github-project)            | Build a roadmap board in GitHub Projects from a repo's plans: one issue per planned PR, decision and gap, with Status and MVP fields and views; re-syncs without duplicates and reports what blocks ready-to-run.                                                                                                                                                                                            |
| [`cloudflare`](plugins/cloudflare)                    | Work with Cloudflare (wrangler, the cf CLI, cloudflared, REST API) inside the project's account, zones and name prefixes: writes to another project's Workers, buckets, tunnels or zones are refused, and credentials stay out of the transcript.                                                                                                                                                            |
| [`imgview`](https://github.com/hieuvo/claude-imgview) | Preview images inside Claude Code: hover the chip under a reply that names an image file in the working directory to pop its picture up, or open one in a pane with `/img <path>`. Pixels on kitty and Ghostty, colored block characters on every other terminal. A mod (hooks module), not a skill. Lives in [its own repository](https://github.com/hieuvo/claude-imgview); this marketplace points at it. |

## Codex skill

[`claude-agent`](codex-skills/claude-agent/SKILL.md) lets Codex delegate code edits
and read-only reviews to Claude Code. From anywhere inside this repository, install it at
user scope and authenticate Claude Code if needed. The link points at the main checkout,
even when run from a worktree, so it survives the worktree's removal.

```bash
common=$(git rev-parse --path-format=absolute --git-common-dir)
src="$(dirname "$common")/codex-skills/claude-agent"
dest="${CODEX_HOME:-$HOME/.codex}/skills/claude-agent"
mkdir -p "${dest%/*}"
if [ ! -d "$src" ]; then
  echo "$src is missing: run this from a checkout of this repository" >&2
elif [ -e "$dest" ] && [ ! -L "$dest" ]; then
  echo "$dest exists and is not a link: move it away, then run this again" >&2
else
  if [ -L "$dest" ]; then echo "Replacing $dest -> $(readlink "$dest")"; fi
  ln -sfn "$src" "$dest"
fi
claude auth status
```

Run `claude auth login` if Claude reports that you are signed out. In a Codex chat,
try `$claude-agent Ask Claude to review the current changes`.

## Adding a new Claude Code skill

```
plugins/<name>/
├── .claude-plugin/plugin.json     # name, description, version
├── skills/<name>/SKILL.md         # frontmatter: name + description
│   └── references/*.md            # long details, loaded on demand
├── hooks/hooks.json               # optional
├── bin/                           # optional; on the Bash tool PATH while the plugin is on
└── scripts/                       # optional
```

Then add an entry to `.claude-plugin/marketplace.json` and validate:

```bash
claude plugin validate ./plugins/<name>
```

Keep `SKILL.md` short: it sits in the context of every session. Push details into
`references/`, which Claude reads when it needs them.

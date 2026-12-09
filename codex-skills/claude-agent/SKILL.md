---
name: claude-agent
description: Delegate coding, code analysis, or review to the installed Claude Code CLI when the user asks to use Claude as an agent or get Claude's second opinion.
---

# Claude Agent

Run [scripts/claude-agent](scripts/claude-agent) by absolute path with the target repository as the working directory. The runner uses the local Claude Code CLI in print mode and its existing authentication. Each call is a fresh session.

## Choose a mode

- **`review`** for code review, analysis, or a second opinion. Claude gets `Read`, `Glob`, and `Grep`. For a diff review, collect the scoped Git diff with Codex and append it to the prompt. Include relevant untracked files by path. Ask for actionable findings with severity, `file:line`, and impact, or an explicit no-findings verdict.
- **`code`** when the user authorizes implementation. Claude also gets `Edit` and `Write`. Name the files or directories it may change, the acceptance criteria, and any relevant repository instructions. Use an isolated worktree if Codex or another agent will edit the same paths concurrently. Inspect Claude's diff and run the relevant checks in Codex.

Pass a task brief over stdin. The runner restricts tools to workspace file operations, starts Claude without personal or project customizations, and uses an empty MCP configuration. Include the relevant repository guidance and scoped inputs in the brief.

```bash
"/absolute/path/to/claude-agent/scripts/claude-agent" review <<'PROMPT'
Review src/parser.ts and its tests for correctness and missing edge cases.
Return actionable findings with severity, file:line, and impact.
PROMPT
```

The runner lets Claude Code choose the default model and runs it at effort `high`. Set `CLAUDE_AGENT_MODEL` or `CLAUDE_AGENT_EFFORT` (`low`, `medium`, `high`, `xhigh`, `max`) for a user-requested override. An empty or whitespace-only brief, a model name with spaces, or another effort value exits 2 before Claude starts.

Request escalated sandbox permissions for the runner from the first call, with a one-line justification. Claude Code needs network access to the Anthropic API, and it may also need to read its sign-in and write its own state under `~/.claude`. Codex's sandbox can block any of these, and the resulting error does not always look like a network failure. If the session's approval policy is `never`, Codex cannot escalate: tell the user the runner needs a Codex session that allows escalation, rather than retrying.

Wait for the process to finish and check its exit status. Stdout is one JSON result object: the runner turns Claude Code's verbose output off, so the messages and file contents of the run stay out of it. Read `result`, `is_error`, and `permission_denials` from it. If stdout is ever a JSON array (an older or differently configured Claude Code), use its last element with `type: result`. Attribute findings to Claude. If authentication fails, surface the CLI error and point the user to `claude auth login`.

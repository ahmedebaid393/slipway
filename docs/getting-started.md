# Getting started

[← back to the README](../README.md)

## What you need
- **macOS** (required; `install.sh` stops on anything else): a gateway key, if you use one, comes from the Keychain; the implementer uses Claude Code's or Cursor's macOS sandbox; slipway-ui runs as a launchd service.
- **Claude Code**, the **Cursor CLI** (`agent`), or both, plus `gh` (logged in), `jq`, Node 22.12+ and npm, and `git`. Cursor is optional: see [Cursor](#cursor).
- **Access to Anthropic models** for Claude Code: your Anthropic account, or a gateway that speaks the Anthropic API.
- **Your tracker:** for Jira, the Atlassian MCP server in Claude Code (`install.sh` prints the command if it's missing); for GitHub Issues, nothing more than `gh`.
- **Your repos cloned**, wherever you keep your code, and for each one a **profile** with its check commands (see below).

## Install
```
git clone https://github.com/ahmedebaid393/slipway.git
cd slipway
./install.sh
```
Clone it anywhere; everything is linked from where it is. On the first run the installer asks:
- your repos, one per line as `name=path` (`api=~/code/api`); names are lowercase and become the worktree folders;
- where the agents' worktrees go (default: `slipway-wt` next to your first repo);
- your tracker: `jira` (site and project key) or `github` (the `owner/repo` of the issues);
- your target branches, e.g. `main` or `development main` (the last one is merged);
- whether merging needs a teammate's approval (`true` unless you work alone);
- an optional Anthropic gateway URL (empty: Anthropic directly).

Every answer can also come from the environment, which is how the tests run it: `SLIPWAY_REPOS`, `SLIPWAY_WORKTREES`, `SLIPWAY_TRACKER`, `SLIPWAY_JIRA_SITE`, `SLIPWAY_JIRA_PROJECT`, `SLIPWAY_GH_ISSUES_REPO`, `SLIPWAY_TARGETS`, `SLIPWAY_REQUIRE_APPROVAL`, `SLIPWAY_GATEWAY_URL`.

Then do what it prints as `MISSING` (the gateway key, the Jira MCP server), **restart Claude Code**, and check that `/slipway PROJ-1 status` answers "not started" and `bash ~/.claude/skills/slipway/tests/guard-test.sh` ends with `failed=0`.

**Repo profiles.** Each repo needs a profile so the agents can run its checks: copy `skills/slipway/profiles/example-node.sh`, change the commands to match the repo's CI, and set `repos[].profile` in `~/.claude/slipway.json`. A profile may also define `setup()` (run once in a fresh worktree: `npm ci`, installing git hooks, copying a local env file) and `prepare()` (run before every check).

**Gates in slipway-ui:** `"gates": "ui"` in `~/.claude/slipway.json` lets you review and approve in the browser instead of the Claude Code chat.

## Cursor
Slipway can run a ticket on Cursor instead of Claude Code, with your Cursor credits: same stages, same gates, same guard.

**Setup, once.** `./install.sh` does the files and tells you the rest:
1. You: `agent login` (the Cursor CLI).
2. With Jira, `install.sh` adds the Atlassian MCP server to `~/.cursor/mcp.json` and allows `Mcp(atlassian:*)` in `~/.cursor/cli-config.json` (the guard still enforces the Jira rules), then prints the `agent mcp login atlassian` commands for each folder the runs start in.

**Switch.** In slipway-ui: **Runs on** at the bottom of the sidebar (every ticket), or **More → Runtime and models…** on a ticket. Or `"runtime": "cursor"` in `~/.claude/slipway.json`.

**Models.** The same dialog sets the model per tier for both runtimes. Claude takes **Anthropic models only** (`opus`, `sonnet`, `haiku` or a `claude-…` id, optionally `[1m]`). Cursor takes any model your account lists; give context and effort in the id with the model's own parameter names, e.g. `model[context=1m,reasoning_effort=medium]`.

**What's different on Cursor:**
- **Permissions are cards.** A command the skills don't list is refused, and the run waits for **Allow once**, **Always allow** or **Deny** in slipway-ui.
- **The guard can't ask you there.** Anything it would ask about is denied: run that command yourself.
- **No cost in slipway-ui.** The Cursor CLI reports time and tokens, not money.
- **The bundled reviews** (`/code-review`, `/security-review`) are Claude Code's; on Cursor the same passes run from `skills/slipway/prompts/`.

### What `install.sh` changes on your machine
- **`~/.claude/slipway.json`:** your settings (above). Written once and kept; edit it, or delete it and rerun to be asked again.
- **Links into this repo:** the skills, agents, hooks, security guidance and `~/.local/bin/slipway-dashboard`. Anything in the way is moved to `~/.claude/slipway-backup/<time>/`.
- **macOS service and app:** `~/Library/LaunchAgents/io.github.ahmedebaid393.slipway-dashboard.plist` (keeps slipway-ui running from login on) and `~/Applications/Slipway.app`.
- **`~/.claude/settings.json`:** only its own entries are merged in, and yours win: the guard and notification hooks, `CLAUDE_CODE_ENABLE_TELEMETRY=0`, and, only with a gateway, `apiKeyHelper` and `ANTHROPIC_BASE_URL`.
- **The `security-guidance` plugin:** installed, off in your normal sessions, on for the headless agents.
- **slipway-ui's dependencies and page** (`npm ci` and `npm run build` in `dashboard/`, from the public npm registry).
- **`~/.cursor/hooks.json`:** the guard again, failing closed.
- **`~/.claude/slipway-installed.json`:** a record of everything added, which `--uninstall` reads.

It's safe to run again; a second run prints "Nothing changed".

## Your first ticket
1. Pick a **small bug** with clear acceptance criteria.
2. Make sure your main checkout isn't on `fix/<KEY>` (the agent works in its own worktree).
3. Start it: **New ticket** in slipway-ui, or `/slipway <KEY>` in Claude Code.
4. Review and approve the intent (gate 1) and the plan (gate 2). Be picky; that's the cheapest moment to change course.
5. Read the PR(s) and the review report, then ask a teammate to review.
6. Optional: **Watch the PRs**, so it looks after CI, conflicts with the merge target and new threads.
7. Once it's ready: merge any PRs to earlier target branches yourself, then **Merge** (the PR to the merge target), ship, and set Done.

Stopped halfway? Press **Continue** or rerun `/slipway <KEY>`: it picks up where it left off.

**Not ready for a real ticket?** `dashboard/test/make-sandbox.sh` builds `SBX-1`, a made-up story to try the gates on.

## When something goes wrong
- **"blocked":** the ticket page (or `/slipway <KEY> status`) says why. Fix the cause, then continue.
- **The guard denied something:** that's it doing its job. The agent stops and reports what it wanted to do.
- **"no profile for <repo>":** add `repos[].profile` (see above).
- **slipway-ui doesn't open:** `slipway-dashboard service status`, then `slipway-dashboard service restart`; the log is `~/.slipway/logs/dashboard.log`.
- **Merge refused:** the ❌ lines list what's missing.

## Update or remove
- **Update:** `git pull`, `./install.sh`, restart Claude Code.
- **Remove:** `./install.sh --uninstall` removes what the installer added and keeps `~/.slipway` (your tickets), `slipway.json` and the backups. `--uninstall --purge` removes those too.

# Setup & Operations Reference

[← Home](../README.md)

A complete installation, configuration, and operations manual for running Slipway locally on macOS.

---

## 1. System Requirements

| Requirement | Notes |
|---|---|
| **OS** | **macOS 14+ (Apple Silicon or Intel)** — required for `/usr/bin/sandbox-exec` (Seatbelt), Keychain, `launchd`, and native notifications. **Linux and Windows are unsupported** and fail fast without silently disabling security controls. |
| **Python Runtime** | `uv` (provisions Python 3.12+ automatically); Node.js is only needed to rebuild `dashboard/ui/` |
| **Agent Harness** | **Ollama** (free local default fallback), Claude Code, Cursor CLI (`agent`), OpenAI Codex CLI (`codex`), or Google Gemini CLI (`gemini`) |
| **Git & GitHub** | `git` and authenticated GitHub CLI (`gh auth login`) |
| **Issue Tracker** | Atlassian MCP server for Jira, or `gh` only for GitHub Issues |
| **Repositories** | Local clones plus one bash verification profile per repo |

---

## 2. Installation

```bash
git clone https://github.com/ahmedebaid393/slipway.git
cd slipway
./install.sh
```

Keep the cloned directory at a stable path—installed skills, hooks, agents, and CLI shims symlink into it.

### Interactive Prompts vs. Environment Variables

Run `./install.sh` interactively, or pass environment variables for automated setup:

| Variable | Purpose | Example |
|---|---|---|
| `SLIPWAY_REPOS` | Repos as `name=path` entries | `api=~/code/api` |
| `SLIPWAY_WORKTREES` | Root directory for isolated worktrees | `~/code/slipway-wt` |
| `SLIPWAY_TRACKER` | Tracker backend (`jira` or `github`) | `jira` |
| `SLIPWAY_JIRA_SITE` | Atlassian Cloud host (Jira mode) | `acme.atlassian.net` |
| `SLIPWAY_JIRA_PROJECT` | Jira project key | `PROJ` |
| `SLIPWAY_GH_ISSUES_REPO` | Target repo (GitHub Issues mode) | `owner/repo` |
| `SLIPWAY_TARGETS` | Space-separated PR target branches (last is merged) | `development main` |
| `SLIPWAY_REQUIRE_APPROVAL` | Require teammate GitHub approval before merge | `true` / `false` |
| `SLIPWAY_GATEWAY_URL` | Optional custom Anthropic API base URL | `https://gw.internal` |

### Post-Install Smoke Check

1. Resolve any `MISSING` items printed at the end of installation (Keychain secret or Atlassian MCP).
2. Restart Claude Code so hooks and skills reload.
3. Confirm the guard test suite and CLI work:
   ```bash
   uv run pytest tests/test_guard.py -q
   slipway --version
   ```

---

## 3. Repository Verification Profiles

Profiles teach Slipway how to lint, type-check, test, and build each repository consistently:

1. Copy [skills/slipway/profiles/example-node.sh](../skills/slipway/profiles/example-node.sh) outside the target repo (e.g., `~/code/slipway-profiles/api.sh`).
2. Mirror the repo's CI workflow in:
   - `FULL_STEPS` — complete verification suite run before PRs
   - `changed_steps()` — fast scoped checks for changed files
   - `UNSANDBOXED_STEPS` — commands requiring network or host access outside Seatbelt
3. Optionally define `setup()` (runs once on fresh worktree creation, e.g., installing dependencies) and `prepare()` (runs prior to verification).
4. Reference the script from `repos[].profile` in `~/.claude/slipway.json`.

To route approval gates through the browser console, verify `"gates": "ui"` is set in `~/.claude/slipway.json`.

---

## 4. Multi-Provider Runtime Configuration

Slipway auto-detects installed providers when no runtime is explicitly pinned: it selects the first installed CLI in order (**Claude → Cursor → Codex → Gemini**), and falls back to **Ollama** (free local model) when none of those CLIs are installed.

### Ollama (Free Local Default Fallback)

1. Install Ollama and pull a local coding model:
   ```bash
   brew install ollama && brew services start ollama
   ollama pull qwen2.5-coder:14b
   ```
2. Slipway runs Ollama tickets through a built-in **PydanticAI** agent loop talking to `http://127.0.0.1:11434/v1` (configurable via `providers.ollama.baseUrl` in `slipway.json` or `OLLAMA_HOST`), with full `slipway-guard.py` enforcement, interactive approval cards, NDJSON transcripts, automatic `/api/tags` model discovery, and `$0.00` local cost tracking.

**Recommended Ollama models by Mac memory:**

| Hardware | Reason | Code | Fast |
|---|---|---|---|
| **16 GB Mac (Default — single pull)** | `qwen2.5-coder:14b` | `qwen2.5-coder:14b` | `qwen2.5-coder:14b` |
| **32 GB+ Mac (Optional upgrade)** | `qwen3-coder:30b` | `devstral-small-2` | `qwen3:8b` |

### Claude Code (Direct or Enterprise Gateway)

- Leave `gateway.anthropicBaseUrl` as `null` for direct Anthropic API access.
- When `anthropicBaseUrl` is set, Slipway wires `ANTHROPIC_BASE_URL` and a Keychain-backed `apiKeyHelper` into `~/.claude/settings.json`.

### Cursor CLI (`agent`), Codex CLI (`codex`), and Gemini CLI (`gemini`)

- **Cursor:** Authenticate via `agent login`. For Jira, the installer registers the Atlassian MCP server in `~/.cursor/mcp.json` and grants `Mcp(atlassian:*)` in `~/.cursor/cli-config.json`.
- **OpenAI Codex:** Install `@openai/codex` and sign in via `codex login`.
- **Google Gemini:** Install `@google/gemini-cli` and authenticate via `gemini`.

### Switching Runtimes & Model Tiers

- **Global:** Click **Runs on** at the bottom of the console sidebar (or set `"runtime": "ollama" | "claude" | "cursor" | "codex" | "gemini"` in `~/.claude/slipway.json`).
- **Per Ticket:** Open **More → Runtime and models…** on any ticket page.
- **Tiers (`reason`, `code`, `fast`):**
  - **Ollama:** Any pulled local tag (e.g. `qwen2.5-coder:32b`, `qwen2.5-coder:14b`, `llama3.3:70b`, `deepseek-r1:14b`).
  - **Claude:** Anthropic aliases (`opus`, `sonnet`, `haiku`) or `claude-*` IDs (optional `[1m]`).
  - **Cursor / Codex / Gemini:** Any model supported by your account (e.g. `composer-2.5`, `gpt-5-codex`, `o3`, `gemini-2.5-pro`).

### Operational Differences: Claude Code vs. Cursor

| Behavior | Claude Code | Cursor CLI |
|---|---|---|
| Tool approvals | Live `can_use_tool` callback cards | Pause & resume on allowlist misses (`Allow once` / `Always allow` / `Deny`) |
| Guard `ask` rules | Prompts interactively outside worktrees | Escalates to fail-closed denial (run manually) |
| Cost telemetry | Exact USD + token breakdown | Elapsed time + token counts (no USD pricing) |
| Self-review passes | Built-in `/code-review` & `/security-review` | Equivalent read-only prompts under `skills/slipway/prompts/` |

---

## 5. What the Installer Manages

Every managed artifact is tracked in `~/.claude/slipway-installed.json` (re-running `./install.sh` is idempotent and backs up replaced files to `~/.claude/slipway-backup/<timestamp>/`):

| Path | Role |
|---|---|
| `~/.claude/slipway.json` | User configuration (created once, preserved on upgrade) |
| `~/.claude/settings.json` | Merges `PreToolUse` guard hook, notification hook, `CLAUDE_CODE_ENABLE_TELEMETRY=0`, and optional gateway settings |
| `~/.cursor/hooks.json` | Registers `slipway-guard.py` in fail-closed mode |
| `~/Library/LaunchAgents/dev.slipway.dashboard.plist` | Background console service |
| `~/Applications/Slipway.app` | Desktop launcher (`dev.slipway.app`) |
| Symlinks (`~/.claude/`, `~/.local/bin/`) | Skills, agents, hooks, security guidance, `slipway`, and `slipway-dashboard` |

The Claude `security-guidance` plugin is installed disabled for regular chat sessions and enabled automatically during headless implementation runs.

---

## 6. Running Tickets & Diagnostics

Start a small, well-scoped bug with **New ticket** in the console or `/slipway <KEY>` in Claude Code (make sure your primary checkout is not on `fix/<KEY>`). If a run stops or pauses, click **Continue** or rerun `/slipway <KEY>`. To test everything offline first, create a sandbox ticket with `slipway sandbox 1`.

| Symptom | Resolution |
|---|---|
| Ticket stuck in `blocked` | Read the banner on **Now** (or `/slipway <KEY> status`), resolve the root cause, click **Continue**. |
| Command blocked by guard | Expected guardrail behavior — inspect the decision inside **Activity → Policy**. |
| `no profile for <repo>` | Verify `repos[].profile` points to an executable profile script in `~/.claude/slipway.json`. |
| Console won't load | Check `slipway-dashboard service status`, inspect `~/.slipway/logs/dashboard.log`, and run `slipway-dashboard service restart`. |
| Merge precondition failed | Run `slipway merge <repo> <KEY> --dry-run` to list every failing check. |

---

## 7. Upgrade & Removal

```bash
# Upgrade
git pull && ./install.sh && slipway-dashboard service restart

# Uninstall (keep ~/.slipway history and ~/.claude/slipway.json)
slipway uninstall

# Full wipe
slipway uninstall --purge
```

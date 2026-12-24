<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/icons/slipway-wordmark-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="assets/icons/slipway-wordmark-light.svg" />
    <img alt="Slipway" src="assets/icons/slipway-wordmark-light.svg" width="340" />
  </picture>
</p>

<p align="center">
  <strong>Local-first multi-agent delivery engine with versioned human gates, OS sandboxing, and real-time telemetry.</strong>
</p>

<p align="center">
  <img alt="Python 3.12+" src="https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white" />
  <img alt="FastAPI" src="https://img.shields.io/badge/backend-FastAPI-009688?logo=fastapi&logoColor=white" />
  <img alt="Vue 3" src="https://img.shields.io/badge/console-Vue%203%20%2B%20TS-42b883?logo=vuedotjs&logoColor=white" />
  <img alt="Tests" src="https://img.shields.io/badge/pytest-1071%20passing-0ea5e9" />
  <img alt="Platform" src="https://img.shields.io/badge/platform-macOS-111827?logo=apple&logoColor=white" />
  <img alt="License" src="https://img.shields.io/badge/license-MIT-64748b" />
</p>

---

Slipway automates the engineering workflow between an issue tracker and a merged pull request on macOS. It pairs a **Python 3.12+ orchestration backend** (`FastAPI`, `WebSockets`, `Typer`, `claude-agent-sdk`, `PydanticAI`) with a **Vue 3 / TypeScript console** so engineers stay in charge of scope, design, and merge decisions while sandboxed agents handle planning drafts, test-first implementation, multi-pass reviews, PR creation, CI recovery, and review-thread replies.

## At a Glance

| Pillar | What Slipway Delivers |
|---|---|
| **Control & Governance** | Cryptographically versioned approval gates (`refined.md`, `spec.md`, `plan-*.md`) with inline comments, image attachments, and revision diffs. |
| **Observability** | Live `WS /api/ws/telemetry` stream, workspace KPIs, active duration, spend-by-phase breakdown (`Build`, `Review`, `Coord`), and per-run token accounting (`Input`, `Output`, `Cache Read`, `Cache Write`). |
| **Code Review Confidence** | Built-in Git/PR **Diff Inspector** (branch vs. uncommitted), risk-tier classification (`Automated`, `Attested`, `Reviewed`), and optional `PydanticAI` risk summaries. |
| **Hard Safety Boundaries** | Sub-25ms stdlib Python `PreToolUse` policy hook (`hooks/slipway-guard.py`) combined with macOS Seatbelt / Cursor worktree sandboxing, network allowlists, and fail-closed human-only file protection. |
| **Multi-Provider Runtimes** | Switch globally or per ticket across **Ollama** (free local fallback via built-in PydanticAI agent loop), **Claude Code**, **Cursor CLI**, **OpenAI Codex CLI**, and **Google Gemini CLI** — auto-detecting installed CLIs and falling back to Ollama when none are installed. |
| **Zero Node Runtime** | Pre-built console assets are served directly by FastAPI under `uv` / Python 3.12+. Node.js is only needed when modifying and rebuilding `dashboard/ui/`. |

## System Architecture

```mermaid
flowchart LR
  subgraph Client["Browser Console (Vue 3 + TypeScript)"]
    UI["KPIs · Review Gates · Diff Inspector\nToken Breakdown · Policy Panel · xterm.js"]
  end

  subgraph Core["Python 3.12+ Control Plane (src/slipway/)"]
    API["FastAPI + WebSockets\n(127.0.0.1 · CSP · CSRF)"]
    CLI["Typer CLI\n(slipway / slipway-dashboard)"]
    ENG["Domain Engine\n(Docs · Diff · Effort · Git · PTY)"]
    AI["Runners & PydanticAI\n(Ollama · Claude · Cursor · Codex · Gemini)"]
  end

  subgraph Enforce["Policy & Sandbox Layer"]
    GUARD["hooks/slipway-guard.py\n(PreToolUse · fail-closed)"]
    SBX["macOS Seatbelt /\nCursor Sandbox"]
  end

  UI <-->|"REST + WS Telemetry + PTY"| API
  API --> ENG
  API --> AI
  CLI --> ENG
  CLI --> AI
  AI --> GUARD
  GUARD --> SBX
```

## Delivery Stages

Each ticket progresses through explicit, resumable stages backed by atomic state in `~/.slipway/<KEY>/state.json`:

| Phase | Stage | Actor | Artifact / Output |
|---|---|---|---|
| **Discover** | Intake & Refinement | Agent | Structured requirements (`refined.md`) + optional feature spec (`spec.md`) |
| **Gate 1** | Intent Approval | **Human** | SHA-256-bound decision in `approvals.json` |
| **Design** | Implementation Plan | Agent | Step-by-step plan (`plan-<repo>.md`) committed later under `intents/<KEY>/` |
| **Gate 2** | Plan Approval | **Human** | SHA-256-bound decision unlocking worktree creation |
| **Build** | Worktree Implementation | Sandboxed Agent | Test-first commits on `fix\|feat/<KEY>` inside isolated worktree |
| **Verify** | Multi-Pass Self-Review | Read-Only Agents | Profile checks, code/security reviews, and risk-tier report |
| **Ship** | PR, Watch & Fix Loop | Agent + CI | Cross-linked PR per target branch; automated CI & thread responses |
| **Gate 3** | Code Review & Merge | **Teammate + Human** | Independent review approval, green checks, verified squash-merge |

## Install in 60 Seconds

```bash
git clone https://github.com/ahmedebaid393/slipway.git
cd slipway
./install.sh
```

`install.sh` verifies `uv`, installs the Python 3.12 package (`slipway` & `slipway-dashboard`), writes `~/.claude/slipway.json`, links skills/agents/hooks, registers the macOS LaunchAgent (`dev.slipway.dashboard`), and creates `~/Applications/Slipway.app` (`dev.slipway.app`).

Launch **Slipway** from Spotlight (or run `slipway-dashboard`), click **New ticket**, and start with a small bug—or type `/slipway PROJ-1234` inside Claude Code.

To remove cleanly:

```bash
slipway uninstall          # preserves ~/.slipway and ~/.claude/slipway.json
slipway uninstall --purge  # deletes local ticket state, logs, and config
```

## Minimal Configuration (`~/.claude/slipway.json`)

```json
{
  "ghUser": "your-github-handle",
  "repos": [
    { "name": "api", "path": "~/code/api", "profile": "~/code/slipway-profiles/api.sh" }
  ],
  "worktrees": "~/code/slipway-wt",
  "tracker": {
    "type": "jira",
    "jira": { "site": "acme.atlassian.net", "project": "PROJ", "subtaskTemplate": null }
  },
  "branches": { "targets": ["main"] },
  "merge": { "requireApproval": true },
  "gateway": { "anthropicBaseUrl": null, "keychainService": "ANTHROPIC_API_KEY", "extraAllowedHosts": [] },
  "gates": "ui"
}
```

| Field | Behavior |
|---|---|
| `repos` | Any number of local repositories, each paired with a verification profile script (template: [example-node.sh](skills/slipway/profiles/example-node.sh)). |
| `tracker` | `jira` (Atlassian MCP, keys like `PROJ-1234`) or `github` (`"github": { "repo": "owner/repo" }`, keys like `GH-42`). Primary tickets stay read-only. |
| `branches.targets` | Opens one PR per target branch from a single ticket branch; only the last entry is squash-merged by Slipway. |
| `merge.requireApproval` | Set `false` for solo repos (CI checks, mergeability, and zero open threads remain required). |
| `gateway` | Optional enterprise Anthropic proxy; configures a macOS Keychain-backed key helper automatically when set. |
| `gates` | `"ui"` routes approvals through the Slipway web console; omit for inline terminal prompts. |

## Verification & Quality

```bash
uv run ruff check src tests hooks/slipway-guard.py
uv run pytest -q
npm --prefix dashboard run typecheck && npm --prefix dashboard run build
```

All **907 automated `pytest` tests** run fully offline against isolated temporary `HOME` directories—covering policy hook invariants, adversarial red-team inputs, real macOS Seatbelt OS containment, local egress allowlist proxy enforcement, real Git/worktree E2E flows, multi-provider runners (Ollama, Claude, Cursor, Codex, Gemini), FastAPI auth/CSRF/CSP/ETag, WebSocket telemetry, POSIX PTY lifecycle, versioned document gates, unified diff parsing, PydanticAI agents, and Typer CLI commands.

## Platform Support

| Platform | Status | Notes |
|---|---|---|
| **macOS 14+ (Apple Silicon & Intel)** | **Supported** | Requires `uv`, Python 3.12+, `git`, `gh`, `/usr/bin/sandbox-exec` (Seatbelt), Keychain, and `launchd` |
| **Linux / Windows** | **Unsupported** | Installer and service commands fail fast with an explicit error; security controls are never silently downgraded |

## Documentation Map

- [docs/onboarding.md](docs/onboarding.md) — Interactive first-run walkthrough with an isolated sandbox ticket
- [docs/getting-started.md](docs/getting-started.md) — Requirements, headless install variables, profiles, runtimes, and diagnostics
- [docs/security-model.md](docs/security-model.md) — Threat model, trust boundaries, and per-provider OS sandbox enforcement
- [docs/for-reviewers.md](docs/for-reviewers.md) — Playbook for teammates reviewing Slipway pull requests
- [dashboard/README.md](dashboard/README.md) — Web console guide (telemetry, Diff Inspector, tokens, policy panel, PTY)
- [skills/slipway/README.md](skills/slipway/README.md) — Workflow stages, CLI subcommands, and state schema
- [hooks/README.md](hooks/README.md) — Guard policy rules and macOS Seatbelt sandbox boundaries
- [CONTRIBUTING.md](CONTRIBUTING.md) — Local development, test commands, and repository layout

## License

[MIT License](LICENSE) · Copyright (c) 2026 Ahmed Ebid

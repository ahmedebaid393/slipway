# Contributing to Slipway

[← Back to README](README.md)

Bug reports, design discussions, and pull requests are welcome at [github.com/ahmedebaid393/slipway](https://github.com/ahmedebaid393/slipway).

## Development Setup

Slipway uses **Python 3.12+** managed by `uv` for the core engine, CLI, FastAPI server, and tests, and **Node.js 22+** solely for building the Vue 3 + TypeScript console frontend.

```bash
# Install Python dependencies and editable package
uv sync --python 3.12

# Install console UI build dependencies
cd dashboard && npm ci && npm run build && cd ..
```

All installed links under `~/.claude/` point directly to your local checkout, so edits take effect immediately.

> **Guard notice:** Edits to `hooks/`, `settings/`, and `~/.claude/slipway.json` trigger confirmation prompts from the security guard even during interactive sessions.

## Running Verification Checks

Run the full test and lint suite before opening a pull request:

```bash
# Python linter and full automated suite (790+ deterministic tests in isolated temporary HOME dirs)
uv run ruff check src tests hooks
uv run pytest

# Guard hook & adversarial red-team checks
uv run pytest tests/test_guard.py -q

# Console TypeScript type-check and production bundle
cd dashboard && npm run typecheck && npm run build
```

Test categories:
- **Unit & contract tests** — engine modules, FastAPI routes/security, WebSockets, POSIX PTY, Typer CLI, PydanticAI agents, and mocked provider runners (`TestModel` / fake streams)
- **Guard policy tests** — `hooks/slipway-guard.py` executed via `python3 -I` against Claude Code & Cursor payloads (never touches real `~/.slipway` or external APIs)
- **Git/worktree & OS sandbox integration** — added in `tests/test_seatbelt.py` and `tests/test_e2e_workflow.py` (macOS `/usr/bin/sandbox-exec` + real temporary Git repositories/worktrees)

For live console iteration, run the server in auto-reload mode:

```bash
slipway-dashboard --dev
# or install the LaunchAgent in dev mode:
slipway-dashboard service install --dev
```

Restart Claude Code whenever you modify skill frontmatter, agent definitions, or hook registrations.

## Repository Layout

| Path | Responsibility |
|---|---|
| `src/slipway/` | Core Python domain engine: configuration, ticket keys, atomic state, locking, round limits, docs/gates, unified diff parser, transcript/effort/cost telemetry, metrics, policy inspection, and chat readers (`chats/`, `git/`) |
| `src/slipway/ai/` | Pydantic v2 schemas and PydanticAI agents for ticket triage and structured diff risk assessment |
| `src/slipway/runners/` | Async workflow conductor (`claude-agent-sdk`), Cursor CLI adapter, sandboxed headless implementer/review runners, and tracker fetchers |
| `src/slipway/server/` | FastAPI application, WebSocket telemetry broadcaster, POSIX PTY terminal manager, async state collector, PR watcher, and dev reloader |
| `src/slipway/cli/` | Typer CLI (`slipway`, `slipway-dashboard`), macOS installer, LaunchAgent manager, `.app` bundle generator, and sandbox rehearsal builder |
| `dashboard/ui/` | Vue 3 + TypeScript + PrimeVue 4 + Tailwind 4 + xterm.js console frontend (compiled by Vite into `dashboard/dist/`) |
| `skills/` | Pipeline router (`slipway`), prompts, profiles, sandbox templates, and individual stage skills (`slipway-intake`, `intent`, `spec`, `plan-intent`, `slipway-implement`, `review-intent`, `slipway-pr`, `slipway-watch`, `slipway-fix-review`, `slipway-merge`, `slipway-status`) |
| `agents/` | Read-only reviewer definitions (`slipway-reviewer`, `slipway-verifier`) |
| `hooks/` | Stdlib-only Python `PreToolUse` security guard (`slipway-guard.py`), macOS notification hook, and Keychain gateway token helper |
| `security/` | Security review guidance and pattern definitions for the `security-guidance` plugin |
| `settings/` | Claude Code / Cursor hook manifests and allowed chat-reader agent definitions |
| `assets/icons/` | Vector brand marks, dark/light wordmarks, and macOS `AppIcon.icns` |
| `tests/` | Automated `pytest` suite covering all engine, security, runner, CLI, and FastAPI modules |
| `docs/` | [Getting Started](docs/getting-started.md), [Onboarding](docs/onboarding.md), [For Reviewers](docs/for-reviewers.md), and [Security Model](docs/security-model.md) |
| `install.sh` | Lightweight macOS bootstrapper delegating to `slipway install` |

## Dependency Hygiene

- Python dependencies are declared in `pyproject.toml` and locked via `uv`.
- Frontend build dependencies are pinned in `dashboard/package-lock.json` and resolve from the public npm registry. Run `npm audit --registry https://registry.npmjs.org/` whenever updating UI packages.
- Never commit secrets, tokens, or proprietary configuration into this repository.

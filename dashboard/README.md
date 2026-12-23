# Slipway Console

[← Back to README](../README.md)

The Slipway console is a local-only web application powered by a **Python 3.12+ FastAPI + WebSockets** backend (`src/slipway/server/`) and a **Vue 3 + TypeScript** frontend (`dashboard/ui/`). It requires no Node.js runtime once built.

```bash
slipway-dashboard
```

Open the authenticated URL printed on startup (`http://127.0.0.1:4370/?t=…`) once. The session cookie persists across server restarts. Accessing the console without the launch token renders the interface in read-only mode, suitable for screen-sharing or status inspection.

## macOS Background Service & Launcher App

`slipway install` configures a `launchd` LaunchAgent (`~/Library/LaunchAgents/dev.slipway.dashboard.plist`) and builds `~/Applications/Slipway.app` (bundle ID `dev.slipway.app`). Opening **Slipway** from Spotlight or the Dock launches the service if needed and opens your authenticated session in the default browser.

```bash
slipway-dashboard service install [--dev|--stable] [--port N]  # stable is default; reinstall preserves mode
slipway-dashboard service status | restart | stop | uninstall
slipway-dashboard open                                         # invoked by Slipway.app
```

- **`--stable`:** Runs the installed server steadily; run `slipway-dashboard service restart` after pulling updates.
- **`--dev`:** Watches repository files via `watchfiles` and reloads automatically while developing.
- **Logs:** Written to `~/.slipway/logs/dashboard.log`. A single instance binds the configured loopback port.

## Core Console Views

- **Real-Time Telemetry & KPIs:** Connected over `WS /api/ws/telemetry` (with automatic exponential-backoff reconnect and HTTP polling fallback). The welcome view and ticket headers display live KPIs: `In Flight`, `Needs You`, `Running`, `Merged`, `Total Spend`, `Active Time`, and phase-level spend breakdown (`Build`, `Review`, `Coord`).
- **Action-First Ticket Workspace (`Now`):** Every ticket opens on the exact decision or action required next—pending approval gates, interactive agent permission/question cards, failing CI checks, open review threads, or merge readiness—paired with live streaming progress of the active agent.
- **Versioned Document Gates (`Review`):** Read rendered `refined.md`, `spec.md`, and `plan-<repo>.md` documents with inline diff highlighting across revisions. Attach paragraph comments and screenshots (paste, drag-and-drop, or file picker). Clicking **Request changes** dispatches targeted revisions; clicking **Approve** cryptographically pins approval to the exact reviewed document hashes and advances the pipeline automatically.
- **Interactive Git/PR Code Diff Inspector (`PRs`):** Powered by `GET /api/diff`, inspect either the full branch diff (`<merge-base>...HEAD`) or uncommitted worktree changes per repository. Features a file tree with status and `+add/-del` counts, unified line-numbered diff hunks, binary/truncation guards, risk tier badges (`Automated`, `Attested`, `Reviewed`), and optional PydanticAI risk summaries.
- **Per-Run Token & Cost Breakdown (`Agents`):** Inspect every coordinator, implementer, and reviewer execution with visual stacked breakdowns of `Input`, `Output`, `Cache Read`, and `Cache Write` tokens, model ID, execution duration, and USD cost, alongside tool call traces and verification logs.
- **Guard & macOS Sandbox Policy Visibility (`Activity`):** Backed by `GET /api/policy`, view real-time enforcement state: global emergency brake (`~/.slipway/STOP`), macOS Seatbelt sandbox active/fail-closed posture, allowlisted egress domains, protected path counts, and guard `Denied`/`Asked` audit summaries alongside chronological workflow logs.
- **Embedded POSIX PTY Terminal:** Pure-Python stdlib `pty` dock supporting up to 6 concurrent interactive shells over WebSocket (`slipway-term` subprotocol) with a 256 KB scrollback ring buffer that persists across navigation and page reloads.
- **Local Session Browser (`Chats`):** Search and inspect local Claude Code and Cursor conversations without copying transcripts (only allowlisted agents in `settings/agents.json` chosen during install; Cursor's SQLite store is opened strictly read-only via `mode=ro&immutable=1`). Resume Claude Code chats directly in the embedded terminal or jump to Cursor.
- **Lifecycle Controls & Notifications:** Start tickets via the assigned-ticket picker (GitHub Issues or PydanticAI-structured Jira triage), take over stale or terminal-owned locks, override round caps explicitly, toggle light/dark themes, and receive native macOS notifications when human input is needed (`--no-notify` disables alerts).

## Sandbox Rehearsal

Try every gate, review comment, and runtime switch safely without touching git, GitHub, or Jira:

```bash
slipway sandbox 1           # create SBX-1 waiting at Gate 1
slipway sandbox 1 --remove  # remove SBX-1
```

## Security Architecture

- **Strict Loopback Isolation:** Listens exclusively on `127.0.0.1`, validates `Host` and `Origin` headers on every HTTP and WebSocket request, and confines filesystem inspection to `$HOME` and configured worktree roots.
- **Authenticated Mutations:** Every write `POST` requires a valid `slipway_ui` HttpOnly `SameSite=Strict` cookie (bootstrapped from `~/.slipway/.ui-token`, mode `0600`), matching origin, JSON content type, and mandatory `X-Slipway-Action` header. Rotate the token anytime with `slipway-dashboard --new-link`.
- **Per-Request Nonce CSP:** Injects a cryptographic nonce into `dashboard/dist/index.html` on every request, restricting script execution to self and WebSocket connections to the local console origin.
- **Human-Only Control Boundary:** `hooks/slipway-guard.py` prohibits agents from calling console mutation APIs, opening console terminals, reading `.ui-token`, or writing `approvals.json`, `override.json`, `run.lock`, or review comment files.
- **Validated Media Uploads:** Comment attachments are verified by magic bytes (PNG, JPEG, WebP, or GIF; SVG rejected), capped at 5 MB per file and 6 images per comment.
- **Bounded Orchestration:** Runs execute `/slipway <KEY>` via the Python `claude-agent-sdk` or Cursor CLI adapter under strict concurrency and budget caps (max 2 parallel runs, 1 lock per ticket, default 200 turns / $15 USD for Claude or 60 minutes for Cursor, configurable under `limits` in `~/.claude/slipway.json`).
- **Deterministic PR Watcher:** Polls PR snapshots approximately every 10 minutes without consuming LLM tokens, invoking an agent only when actionable deltas occur.

## Frontend Stack & Development

- **Stack:** Vue 3, TypeScript, Pinia (`dashboard/ui/src/stores/`), PrimeVue 4 (MIT, Aura slate/cyan-teal theme in `dashboard/ui/src/theme.ts`), Tailwind CSS 4 (`tailwindcss-primeui`), Phosphor icons, and xterm.js, bundled by Vite into `dashboard/dist/`.
- **Commands (from `dashboard/`):**
  - `npm run typecheck` — runs `vue-tsc` without emitting assets.
  - `npm run build` — runs type-checking and compiles production assets into `dashboard/dist/`.
- **Backend & Server Tests:** Run `uv run pytest` from the repository root. Tests spin up isolated FastAPI apps via `create_app()` against temporary `$HOME` directories with fake runners and zero network calls.

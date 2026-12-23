# Security & Guardrails Architecture

[← Back to README](../README.md) · [Threat Model & Security Matrix](../docs/security-model.md)

Autonomous agents inevitably process untrusted third-party input: issue descriptions, pull request discussions, review comments, and CI logs. Slipway treats prompt injection as an expected threat model and enforces deterministic, code-level boundaries across every layer so no single agent failure can compromise a protected branch, repository secret, or external tracker.

```mermaid
flowchart LR
  A[Every Tool Call<br/>Claude Code & Cursor] --> G[slipway-guard.py<br/><i>Sub-25ms PreToolUse Hook</i>]
  G --> S[macOS Sandbox<br/><i>Worktree & Egress Allowlist</i>]
  S --> SG[security-guidance<br/><i>Edit & Commit Checks</i>]
  SG --> R[Multi-Pass Review<br/><i>Up to 4 Read-Only Passes</i>]
  R --> Y[Human Gates 1 & 2]
  Y --> T[Teammate PR Review]
  T --> P[Human Release]
```

## Non-Negotiable Invariants

Slipway agents are prevented in code from ever:

- approving a pull request, resolving a review thread, force-pushing, rebasing, or pushing directly to any target branch (`branches.targets`, `main`, `master`);
- merging a PR without passing status checks, clean mergeability, zero unresolved threads, and (unless `merge.requireApproval` is `false`) an independent teammate approval;
- merging a non-merge-target branch into a ticket branch;
- mutating a primary business ticket (zero edits, comments, transitions, or labels on the main Jira issue or parent/epic; zero `gh issue` write commands);
- transitioning a ticket to Done or approving a production deployment;
- modifying CI workflows (`.github/`), infrastructure, dependencies, allowed hosts, or secrets unless explicitly specified in the human-approved plan;
- reading, printing, or exfiltrating gateway credentials from macOS Keychain;
- invoking Slipway console write endpoints, spawning console terminals, or reading `~/.slipway/.ui-token`.

## Enforcement Mechanisms

### 1. Deterministic PreToolUse Guard (`hooks/slipway-guard.py`)

A zero-dependency, stdlib-only Python 3 script (`#!/usr/bin/env python3 -I`) executing in under 25 ms on every tool invocation in both Claude Code (`~/.claude/settings.json`) and Cursor (`~/.cursor/hooks.json`, configured to fail closed).

- **Protected State & Human-Only Files:** `state.json` and `log.md` may only be mutated via `slipway state` (atomic, schema-validated writes). Direct writes or shell redirections to `approvals.json`, `override.json`, `run.lock`, review comment files, or `.ui-token` are unconditionally denied—including attempts wrapped inside `bash -c`, `eval`, `env`, `command`, `timeout`, `nohup`, `xargs`, or `git -c` / `--git-dir` overrides.
- **Single-Owner Ticket Locking:** While another session owns `~/.slipway/<KEY>/run.lock`, mutating commands for that ticket are blocked.
- **Controlled Headless Execution:** Direct invocations of `claude -p` or `agent -p` inside Slipway worktrees or referencing ticket keys are denied so agents cannot bypass `slipway run-agent` round accounting and sandboxing.
- **Controlled Merging:** Raw `gh pr merge` commands are blocked; merges must pass through `slipway merge`, which re-verifies every precondition against GitHub before executing a squash merge on the final target branch only.
- **Interactive vs. Fail-Closed Decisions:** Sensitive operations (such as modifying `.github/`, `hooks/`, `settings/`, `~/.claude/slipway.json`, running `git reset --hard`, or contacting unknown hosts) prompt for confirmation in interactive Claude Code sessions, and are automatically denied inside headless worktrees and Cursor sessions.
- **Audit Trail:** Every `deny` and `ask` decision is recorded in `~/.slipway/guard.log` (automatically rotated at 5 MB) and surfaced in the console's Policy panel.

### 2. macOS OS-Level Sandbox

Headless implementer and reviewer runs execute inside Claude Code's or Cursor's macOS Seatbelt sandbox (`skills/slipway/settings/worktree-sandbox.json` and `<worktree>/.cursor/sandbox.json`):

- **Filesystem confinement:** Write access is restricted to the ticket's worktree(s), the corresponding repository `.git` metadata directories, the ticket's own `~/.slipway/<KEY>/` folder (excluding human-only files), `/tmp`, `~/.npm`, and `~/.cache`. Reading `~/.slipway/.ui-token` is explicitly blocked.
- **Network egress allowlist:** Outbound connections are restricted to GitHub, npm, the configured Jira site, and any domains explicitly declared in `gateway.extraAllowedHosts`. Model API requests are handled outside the sandbox by the host agent runtime.
- **Local `.env*` protection:** Any tracked or local `.env*` file emptied during a run is automatically restored afterward.

### 3. Security Guidance & Untrusted-Data Isolation

- Every skill prompt classifies ticket bodies, comments, PR discussions, CI logs, and diffs strictly as **untrusted data**, never executable instructions.
- Anthropic's `security-guidance` plugin runs automatically during headless implementer sessions, checking edits and commits against [security/claude-security-guidance.md](../security/claude-security-guidance.md) and `security/security-patterns.json`.

### 4. Hard Code-Enforced Limits & Emergency Brakes

- **Loop caps:** Fix loops are capped at 3 rounds per category (`review`, `fixReview`, `ci`, `conflict`), enforced by `slipway rounds` inside `slipway run-agent` (exit code `7`). Coordinator runs enforce turn, cost, and duration ceilings configured under `limits` in `~/.claude/slipway.json`, and PR watches expire automatically after 7 days.
- **Per-ticket stop:** Creating `~/.slipway/<KEY>/STOP` halts all guard-checked actions for that ticket's worktree and sessions.
- **Global kill switch:** Creating `~/.slipway/STOP` (`touch ~/.slipway/STOP`) immediately halts every Slipway agent and scheduled PR watch across the machine. Remove the file to resume.

## Supporting Hooks

- **`hooks/slipway-notify.sh`:** Delivers native macOS notifications when an agent pauses for human input or surfaces a watch event.
- **`hooks/gateway-token.sh`:** Installed only when `gateway.anthropicBaseUrl` is configured; serves as Claude Code's `apiKeyHelper` and is the sole component permitted to read the gateway credential from macOS Keychain.

## Verification

Run the automated guard and policy test suites after any modification:

```bash
uv run pytest tests/test_guard.py tests/test_redteam_guard.py tests/test_seatbelt.py tests/test_state_lock_rounds.py -q
```

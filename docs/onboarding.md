# First-Run Walkthrough

[← Home](../README.md)

Go from a fresh clone to your first shipped pull request in three milestones—starting with a zero-risk sandbox ticket that never touches git, GitHub, or your issue tracker.

---

## Milestone 1 — Verify Your Local Setup

Before kicking off your first ticket, make sure the toolchain is green:

1. **Runtime prerequisites:** Confirm macOS, `uv`, an authenticated GitHub CLI (`gh auth status`), and either Claude Code or Cursor CLI (`agent login`).
2. **Install Slipway:**
   ```bash
   git clone https://github.com/ahmedebaid393/slipway.git
   cd slipway
   ./install.sh
   ```
3. **Wire your repo profile:** Copy [skills/slipway/profiles/example-node.sh](../skills/slipway/profiles/example-node.sh) to a local profiles folder, match your repo's CI commands, and set `repos[].profile` in `~/.claude/slipway.json`. Ensure `"gates": "ui"` is enabled for console reviews.
4. **Check guard & console:**
   - Resolve any `MISSING` items printed by the installer (Keychain key or Atlassian MCP).
   - Run `uv run pytest tests/test_guard.py -q` and verify every rule passes.
   - Launch **Slipway** from Spotlight or `~/Applications/Slipway.app` (or run `slipway-dashboard` and open the printed `http://127.0.0.1:4370/?t=…` URL; without `?t=`, the console opens read-only).

---

## Milestone 2 — Rehearse with a Sandbox Ticket

Generate an isolated practice ticket that lands directly at Gate 1:

```bash
slipway sandbox 1
```

`SBX-<n>` tickets execute real planning and revision agents while the guard hook locks all writes strictly inside `~/.slipway/SBX-1/`. Zero tracker calls, zero git operations, and zero GitHub mutations occur.

Work through the core console loops:

- **Live KPIs & Navigation:** Inspect workspace metrics (`In Flight`, `Needs You`, `Running`, `Merged`, `Total Spend`, `Active Time`) on the home screen; sandbox tickets appear under **Sandbox** in the sidebar.
- **Gate 1 (Review & Iterate):** Open `SBX-1` → **Review**. Add an inline comment on any paragraph (hover icon or select + `c`), click **Request changes**, watch the agent produce `v2` and answer your comment, inspect the version diff, then click **Approve**.
- **Telemetry & Policy:** Follow execution live on **Now**, check per-run token and USD cost breakdowns on **Agents**, and review active sandbox boundaries in **Activity → Policy**.
- **Gate 2 & Lifecycle Controls:** Approve the implementation plan (sandbox runs stop cleanly after Gate 2). Try **More → Stop ticket** / **Resume**, and optionally switch **Runs on** under **More → Runtime and models…** between Claude and Cursor after resetting with `slipway sandbox 1`.
- **Clean Up:** Remove the rehearsal ticket when finished:
  ```bash
  slipway sandbox 1 --remove
  ```

---

## Milestone 3 — Ship a Real Ticket

1. Pick a **small bug** with clear acceptance criteria and verify your main repo checkout is **not** on `fix/<KEY>`.
2. Click **New ticket** in Slipway, select the ticket from your assigned queue, and click **Start**.
3. Review **Gate 1** (intent & spec) and **Gate 2** (plan) carefully—early feedback prevents rework downstream. On the first run, worktree setup executes your profile's `setup()` hook.
4. Once PRs open, inspect the changes in **PRs → Diff Inspector**, review the automated self-review report, and request a teammate's review.
5. Enable **Watch the PRs** (optional) to automate CI failure fixes, merge-target conflict resolution, and review-thread replies.
6. After teammate approval, green checks, and zero unresolved threads, click **Merge** (earlier target branches are merged manually). Handle deployment and tracker closure yourself.

---

## Control & Safety Cheat Sheet

| Control | How It Works |
|---|---|
| **Guard Denials** | Blocked actions are logged and explained on **Activity → Policy**. Denials are intentional guardrails, not crashes. |
| **Permission Cards** | Non-allowlisted shell commands pause for **Allow once**, **Always allow**, or **Deny** in the **Now** tab. |
| **Exclusive Lock** | One session owns a ticket at a time. Use **Take over** in the console to reclaim a lock left by a terminal session. |
| **Round Limits** | Automated fix loops stop at 3 rounds per category (`review`, `fixReview`, `ci`, `conflict`). Advancing requires explicit human override (**Allow one more round & continue**). |
| **Emergency Stop** | `touch ~/.slipway/STOP` halts every Slipway agent immediately; `rm ~/.slipway/STOP` re-enables runs. |

## Where to Go Next

- [Setup & Operations Reference](getting-started.md) — profiles, Cursor CLI, headless env vars, and troubleshooting
- [Console Guide](../dashboard/README.md) — WebSocket telemetry, Diff Inspector, token breakdowns, and PTY terminals
- [Security Architecture](../hooks/README.md) — guard hook rules and macOS sandbox boundaries
- [Reviewer Playbook](for-reviewers.md) — share with teammates reviewing Slipway PRs

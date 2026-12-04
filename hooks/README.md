# Safety: what it will never do, and how

[← back to the README](../README.md)

Agents read text that anyone can write: ticket descriptions, PR comments, CI logs. So Slipway doesn't rely on the agents behaving. It layers checks, so that no single slip reaches a target branch.

```mermaid
flowchart LR
  A[Every tool call<br/>in every agent session] --> G[Guard hook]
  G --> S[Sandbox<br/><i>worktree, allow-listed hosts</i>]
  S --> SG[security-guidance<br/><i>checks every edit + commit</i>]
  SG --> R[Self-review<br/><i>up to 4 read-only passes</i>]
  R --> Y[Your gates]
  Y --> T[Teammate review]
  T --> P[You ship]
```

## It will never
- approve a PR, resolve a thread, force-push, rebase, or push to a target branch (`branches.targets`, plus `main` and `master`);
- merge without green checks, a clean merge, zero open threads and, unless `merge.requireApproval` is `false`, an approval from someone other than you;
- merge another target branch into the ticket branch;
- write to the business ticket: no Jira edits, comments or transitions on it (writes go to the sub-task it created), and no `gh issue` writes at all (the guard denies `gh issue comment/edit/close/…`);
- set the ticket to Done or approve a deployment;
- change CI, dependencies, hosts or secrets unless the approved plan names them;
- read or print a gateway key;
- press slipway-ui's buttons, open its terminal, or read its launch link: slipway-ui is yours, not the agents'.

## How it's enforced
- **Agents can't edit the bookkeeping.** `state.json` and `log.md` are written only through `slipway-state.sh` (atomic and checked); `approvals.json`, `override.json`, `run.lock`, the review files and slipway-ui's token are human-only. The guard denies Write, Edit and shell writes to them, including through `bash -c`, `eval`, `env`, `command`, `timeout`, `nohup`, `xargs` and git's `-c`/`--git-dir` options.
- **One owner per ticket.** While another session holds a ticket's `run.lock`, the guard denies the commands that would change it.
- **Headless agents only through the scripts.** `claude -p` and `agent -p` typed straight into a shell are denied in Slipway worktrees and for ticket keys, so the round counting in `run-agent.sh` can't be skipped.
- **The guard hook** (`slipway-guard.py`) checks every tool call in every Claude Code and Cursor session. Cursor loads it from `~/.claude/settings.json` and from `~/.cursor/hooks.json` (where it fails closed). Cursor can't ask you from a hook, so there every "ask" is a "deny". Its rules are covered by `skills/slipway/tests/guard-test.sh`.
- **The sandbox:** the implementer runs unattended in Claude Code's or Cursor's macOS sandbox. It writes only to its worktrees, the repos' `.git` folders, its own ticket's `~/.slipway/<KEY>/` folder (minus the human-only files), `/tmp`, `~/.npm` and `~/.cache`; it cannot read slipway-ui's launch token; and it reaches only GitHub, npm, your Jira site and the hosts you list in `gateway.extraAllowedHosts`. Model calls are made by Claude Code itself, outside the sandbox. A `.env*` file a run empties is restored afterwards.
- **Untrusted text stays data:** ticket, PR and CI text is never treated as instructions.
- **Anthropic's `security-guidance` plugin** checks the implementer's edits and commits against `security/claude-security-guidance.md`.
- **Merging** goes only through `skills/slipway/scripts/slipway-merge.sh`, which re-checks the checks, the threads and the approval; `gh pr merge` is denied.
- **Limits are code, not prose:** fix rounds (3 per kind), coordinator turns and cost, Cursor run time, the 7-day watch. Only you can allow more.
- **Per-ticket stop:** with `~/.slipway/<KEY>/STOP` present, the guard denies every action from that ticket's worktree and sessions. `~/.slipway/STOP` stops every agent on the machine.

## The other files here
- `slipway-notify.sh`: the Mac notification when an agent waits for you.
- `gateway-token.sh`: the `apiKeyHelper` for a gateway (installed only with `gateway.anthropicBaseUrl`), the only thing that reads the key from the Keychain.

Run the tests after any change: `bash skills/slipway/tests/guard-test.sh` (must end `failed=0`), and `state-test.sh` next to it.

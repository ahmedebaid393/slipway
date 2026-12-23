# `/slipway` Pipeline & Operations Guide

Slipway coordinates specialized AI agents through intake, refinement, specification, planning, sandboxed implementation, multi-pass self-review, pull request creation, automated PR monitoring, review-thread resolution, and verified squash-merging. **Human engineers retain authority at every gate.**

- Stage skills are named `/intent`, `/spec`, `/plan-intent`, and `/review-intent` (avoiding collisions with built-in `/plan` and `/review` commands).
- Approved plans and metadata are committed alongside code in `intents/<KEY>/`; self-review reports live as a single in-place PR comment; generated artifacts include a `generated-by` provenance header.

Requires **macOS** and **Python 3.12+** (managed via `uv`). See the [README](../../README.md) for architecture overview and [Getting Started](../../docs/getting-started.md) for installation.

## End-to-End Interaction Flow

```mermaid
sequenceDiagram
  autonumber
  actor Dev as Engineer
  participant UI as Slipway Console
  participant AI as Pipeline Agents
  participant GH as GitHub & Tracker
  actor Peer as Teammate

  Dev->>UI: Start ticket PROJ-1234
  UI->>AI: /slipway PROJ-1234
  AI->>GH: Read ticket, comments, open PRs (read-only)
  AI-->>UI: Intent & spec ready
  UI-->>Dev: Gate 1 review
  Dev->>UI: Comment & request changes
  AI-->>UI: Revised v2 with replies
  Dev->>UI: Approve Gate 1
  AI-->>UI: Implementation plan ready
  Dev->>UI: Approve Gate 2
  AI->>GH: Worktree, commits, PRs, review report
  UI-->>Dev: Pull requests ready
  Dev->>Peer: Request code review
  Peer->>GH: Leave review threads
  Dev->>UI: Fix review threads
  AI->>GH: Fix, push, reply "slipway: fixed in a1b2c3d"
  Peer->>GH: Resolve threads & approve (Gate 3)
  Dev->>UI: Merge
  AI->>GH: Squash-merge merge-target PR only
  Dev->>GH: Deploy & mark Done
```

## Versioned Gate State Machine

Human approvals are bound to the exact revision hashes of the documents reviewed. Any post-approval edit automatically invalidates the gate and prompts re-verification.

```mermaid
stateDiagram-v2
  direction LR
  [*] --> Waiting: Agent submits draft
  Waiting --> Changes: Inline comments + Request changes
  Changes --> Waiting: Agent revises & replies to all comments
  Waiting --> Approved: Engineer approves
  Approved --> Waiting: Document modified after approval
  Approved --> [*]: Pipeline advances automatically
  Waiting --> Stopped: Engineer stops ticket
```

On the first worktree creation for a ticket, `slipway worktree` executes the repository profile's `setup()` function (for example, installing dependencies and git hooks). Subsequent stages reuse the prepared worktree.

## Pipeline Stages

| # | Stage | Skill & Default Model | Automated Work | Human Role |
|---|---|---|---|---|
| 1 | Start | `/slipway PROJ-1234` | Resumes from persisted state or begins at intake for the primary ticket. | Trigger start or resume |
| 2 | Intake | `slipway-intake` · Haiku | Collects ticket metadata, comments, linked issues, optional sub-task template, overlapping PRs, and code hotspots. Strictly read-only outside `~/.slipway/<KEY>/`. | — |
| 3 | Intent | `/intent --fix\|--feature` · Opus | Resolves ambiguities, confirms repository split and commit kind (`fix`/`feat`), and validates against the template structure. | **Gate 1:** approve, revise, or stop |
| 3b | Spec | `/spec` · Opus | **Features only:** documents per-AC behavior, edge cases, API/UI interfaces, non-functional constraints, and owner sign-off items. | Reviewed together at Gate 1 |
| 4 | Plan | `/plan-intent` · Opus | Produces commit-sized steps, AC-mapped tests, and risk analysis. Post-approval: provisions worktree, commits `intents/<KEY>/`, and creates Jira sub-task(s) if configured. | **Gate 2:** approve |
| 5 | Implement | `slipway-implement` · Sonnet (Opus for `Reviewed` paths) | Runs headless inside the macOS sandbox with `security-guidance` active. Writes tests first and commits one step per commit. | — |
| 6 | Review | `/review-intent` · Opus | Runs independent read-only passes: plan/AC verifier (`slipway-verifier`), repo-rules reviewer (`slipway-reviewer`), code-review pass, and security-review pass (for `Reviewed` tier). Blocking issues loop back to stage 5 (max 3 rounds). | — |
| 7 | PR | `slipway-pr` · Haiku | Pushes `fix\|feat/<KEY>`, opens cross-linked PRs (one per target branch), posts/updates the single review report comment, and updates Jira sub-tasks. | Inspect diff & request teammate review (**Gate 3**) |
| 8 | Watch | **Watch the PRs** or `/slipway <KEY> watch` · Haiku | Polls PR snapshots every ~10 min for up to 7 days without LLM tokens; spawns an agent only on failing CI, merge-target conflicts, new threads/comments, or approval/merge transitions (max 3 rounds per kind). | — |
| 8b | Fix Review | `/slipway <KEY> fix-review` · Sonnet | Addresses or declines open review threads, change requests, and unanswered top-level comments; re-reviews, pushes, and replies with `slipway:` markers. Never resolves threads. | Reviewer resolves threads |
| 9 | Earlier Targets | Manual | When multiple target branches exist, earlier-target PRs are merged manually; conflicts on non-merge targets are reported only. | Merge earlier targets |
| 10 | Merge | `/slipway <KEY> merge` · Haiku | Squash-merges **only the merge-target PR** via `slipway merge` once all checks pass, mergeability is clean, zero threads remain open, and (unless disabled) a teammate approved. | Trigger merge |
| 11 | Ship & Close | Manual | Post-merge deployments, release approvals, and moving the business ticket to Done. | Deploy & mark Done |

## Command Reference

| Task | Command |
|---|---|
| Start or resume a ticket | **New ticket** / **Continue** in the Slipway console, or `/slipway PROJ-1234` |
| Inspect current status and next step | `/slipway PROJ-1234 status` |
| Launch the local web console | Open **Slipway** (`~/Applications/Slipway.app`), or run `slipway-dashboard` |
| Configure browser approval gates | Set `"gates": "ui"` in `~/.claude/slipway.json` |
| Switch runtime (Claude Code / Cursor) | **Runs on** in the sidebar, **More → Runtime and models…**, or `"runtime": "cursor"` in `~/.claude/slipway.json` |
| Enable or stop PR watching | **Watch the PRs** / **Stop watching** in the console, or `/slipway PROJ-1234 watch [stop]` |
| Reclaim a terminal-locked ticket | **Take over** in the console (human-only; agents cannot invoke it) |
| Override a round limit | **Allow one more round & continue** on the ticket card in the console |
| Address review feedback manually | **Fix review threads** in the console, or `/slipway PROJ-1234 fix-review` |
| Squash-merge the merge-target PR | **Merge** in the console, or `/slipway PROJ-1234 merge` |
| Run an individual stage directly | `/intent PROJ-1234 --fix`, `/spec PROJ-1234`, `/plan-intent PROJ-1234`, `/review-intent PROJ-1234` |
| Pause or resume one ticket | **Stop ticket** / **Resume** in the console |
| Global emergency stop | `touch ~/.slipway/STOP` (`rm ~/.slipway/STOP` to resume) |
| Run repository profile checks locally | `slipway verify [--changed] [--offline] [--unsandboxed] [DIR]` |
| Inspect effective configuration | `slipway config` |
| Create or remove a sandbox ticket | `slipway sandbox 1` / `slipway sandbox 1 --remove` |
| Run automated verification suite | `uv run pytest` |
| Uninstall Slipway | `slipway uninstall` (add `--purge` to delete `~/.slipway` and config) |

## Committed Repository Artifacts (`intents/<KEY>/`)

- `plan.md`: Authoritative implementation plan stamped `<!-- generated-by: /plan-intent · … -->`. Modified only via `/plan-intent` and Gate 2—never by the implementer.
- `spec.md`: Feature specification (present for feature tickets only).
- `metadata.yml`: Ticket ID, type, lifecycle status, tracker URI (`jira:PROJ-1234` or `github:GH-12`), sub-tasks, related repositories, and gate approval timestamps.

## Repository Conventions

- **Branch naming:** `fix|feat/<KEY>` branched from `origin/<merge target>`, matching across all repositories touched by the ticket.
- **Commit messages:** `fix(<scope>): …` or `feat(<scope>): …` where `<scope>` is the Jira sub-task key (or `<KEY>` for GitHub Issues). The plan commit uses `docs(<scope>): add intent plan`. Repository commit hooks and commitlint rules always apply.
- **PR titles:** Share the same `<kind>(<scope>): …` format so squash commits produce clean release changelogs.
- **GitHub Issues:** PR bodies reference `Refs #<n>`—never `Closes` or `Fixes`—keeping issue lifecycle management with the ticket owner.

## Isolation Model: Worktrees & macOS Sandbox

- **Dedicated Worktrees:** Agents operate in `<worktrees>/<repo>/<KEY>/`, never touching your primary repository checkout, avoiding conflicts with work-in-progress edits and enabling parallel ticket execution.
- **macOS Sandbox:** Headless implementer runs execute unattended inside Seatbelt sandboxing with writes restricted to the ticket's worktree(s), repository `.git` metadata, the ticket's own `~/.slipway/<KEY>/` folder (excluding protected human-only files), `/tmp`, `~/.npm`, and `~/.cache`. Network egress is limited to GitHub, npm, your Jira domain, and `gateway.extraAllowedHosts`.

## Directory & File Map

| Path | Contents |
|---|---|
| Repository checkout | Authoritative source: `src/slipway/`, `dashboard/ui/`, `skills/`, `agents/`, `hooks/`, `security/`, `settings/`, `tests/` |
| `~/.claude/slipway.json` | User configuration written by `slipway install` |
| `~/.claude/{skills,agents,hooks}/` | Symlinks pointing into this repository checkout |
| `~/.slipway/guard.log` | Audit log of every guard `deny` and `ask` event (rotated at 5 MB) |
| `~/.claude/slipway-installed.json` | Installation manifest read by `slipway uninstall` |
| `~/.slipway/<KEY>/` | Per-ticket local state: `state.json`, `log.md` (managed exclusively via `slipway state`), `run.lock`, `override.json`, `metrics.json`, stage drafts, watch snapshots, and CI logs |
| `<worktrees>/<repo>/<KEY>/` | Isolated git worktree for the ticket |

## Troubleshooting

- **`blocked` status:** Run `/slipway <KEY> status` or inspect the console banner to see the recorded blocker reason; fix it and continue.
- **Guard denial:** Intentional safety stop; inspect the denied tool call in `~/.slipway/guard.log` or the console's Policy panel.
- **Branch already checked out in main repo:** Switch your primary checkout to another branch and rerun.
- **`no profile for <repo>`:** Configure `repos[].profile` in `~/.claude/slipway.json`.
- **Merge rejected:** Check the `❌` precondition items reported by `slipway merge <repo> <KEY> --dry-run`.
- **Round limit or merge conflict:** Resolve manually or click **Allow one more round & continue** in the console.
- **Lock held by terminal session:** Finish the terminal session or click **Take over** in the console; locks from dead processes expire automatically.
- **Turn or spend ceiling reached:** Defaults (`200` turns / `$15` USD for coordinator runs) are configurable under `limits` in `~/.claude/slipway.json`; click **Continue** to resume.

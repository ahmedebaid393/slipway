# /slipway: usage guide

Agents refine, plan, implement, self-review, open PRs, watch them, answer review comments and merge. **You decide at the gates.**
- The stage skills are `/intent`, `/spec`, `/plan-intent` and `/review-intent` (named that way because `/plan` and `/review` are Claude Code built-ins).
- Intents live in the repo under `intents/<KEY>/`; the review report is one PR comment; every artefact carries a *generated-by* stamp.

macOS only. What it is: [the repo README](../../README.md). Installation: [docs/getting-started.md](../../docs/getting-started.md). This page is the day-to-day guide.

## Who does what, over time

```mermaid
sequenceDiagram
  autonumber
  actor You
  participant UI as slipway-ui
  participant AI as Agents
  participant GH as GitHub + tracker
  actor Mate as Teammate

  You->>UI: New ticket PROJ-1234
  UI->>AI: /slipway PROJ-1234
  AI->>GH: read ticket, comments, PRs (read-only)
  AI-->>UI: intent + spec ready
  UI-->>You: your review
  You->>UI: comment, request changes
  AI-->>UI: v2, every comment answered
  You->>UI: approve (gate 1)
  AI-->>UI: plan ready
  You->>UI: approve (gate 2)
  AI->>GH: worktree, commits, PRs, review report
  UI-->>You: PRs are up
  You->>Mate: please review
  Mate->>GH: two comments
  You->>UI: Fix review threads
  AI->>GH: fix, push, reply "🤖 slipway: fixed in a1b2c3d"
  Mate->>GH: resolve, approve (gate 3)
  You->>UI: Merge
  AI->>GH: squash-merge the merge-target PR only
  You->>GH: ship, set Done
```

## What happens at a gate

A gate is a conversation, not a rubber stamp. Your approval is bound to the exact versions you read: if a document changes afterwards, you're asked again.

```mermaid
stateDiagram-v2
  direction LR
  [*] --> Waiting: the agent asks
  Waiting --> Changes: you comment + Request changes
  Changes --> Waiting: the agent revises and answers each comment
  Waiting --> Approved: you Approve
  Approved --> Waiting: a document changed afterwards
  Approved --> [*]: the workflow continues by itself
  Waiting --> Stopped: you stop the ticket
```

**On the first run per ticket, the worktree runs the repo profile's `setup()`** (for example `npm ci`, so the repo's git hooks work). Later stages reuse it.

## The flow
| # | Stage | Skill / model | What happens | Your part |
|---|---|---|---|---|
| 1 | Start | `/slipway PROJ-1234` | Use the **main** ticket. Rerun the same command to continue. | run it |
| 2 | Intake | `slipway-intake` · Haiku | Reads the ticket, comments, links, the sub-task template, overlapping PRs and code hotspots. Writes nothing. | — |
| 3 | Intent | `/intent --fix\|--feature` · Opus | Asks only the questions that are missing for that type, plus the repo split and fix/feat. Validates against the template. | **Gate 1:** approve / change / stop |
| 3b | Spec | `/spec` · Opus | **Features only:** behaviour per AC, edge cases, interfaces, non-functional requirements, concerns for owners. | (part of gate 1) |
| 4 | Plan | `/plan-intent` · Opus | Steps (one commit each), a test per AC, risks. After approval: worktree, **commit `intents/PROJ-1234/…`**, and with Jira the sub-task(s). | **Gate 2:** approve |
| 5 | Implement | `slipway-implement` · Sonnet (Opus for risky paths) | Headless and sandboxed, in its worktree, with the `security-guidance` plugin checking every edit and commit. Test-first, one commit per step. | — |
| 6 | Review | `/review-intent` · Opus | Independent read-only passes: the **plan/AC verifier**, the **repo-rules reviewer**, Claude Code's bundled **`/code-review high`**, and **`/security-review`** for the Reviewed tier. Findings loop back to 5 (max 3 rounds, counted in code). Produces the review report: tier + verdict. | — |
| 7 | PR | `slipway-pr` · Haiku | Pushes `fix\|feat/PROJ-1234` and opens **one PR per target branch**, cross-linked. The **review report is one PR comment**, edited in place. With Jira, the sub-task gets the links. | skim, then ask a teammate (**gate 3** is theirs) |
| 8 | Watch | **Watch the PRs** in slipway-ui, or `/slipway PROJ-1234 watch` · Haiku | Checks the PRs every ~10 min for up to 7 days and starts an agent only when something changed: a **failing CI check** (the implementer fixes it from the log), a **conflict with the merge target** (merge, resolve, verify, push), **new threads** (fix-review), an **approval or merge** (notifies you). Max 3 automatic rounds per cause. Never resolves threads, rebases or force-pushes. | — |
| 8b | Fix review | `/slipway PROJ-1234 fix-review` · Sonnet | The same thread handling, by hand: fixes or declines every open thread, re-reviews, pushes, replies `🤖 slipway: fixed in <sha>`. | **you resolve the threads** |
| 9 | Merge other targets | you | With more than one target branch, the PRs to the earlier ones are yours to merge. Conflicts with them are only reported. | merge |
| 10 | Merge | `/slipway PROJ-1234 merge` · Haiku | **The merge-target PR only**, squash, and only if all checks are green, it's mergeable, it has 0 open threads, it's on the right branch and (unless `merge.requireApproval` is `false`) a teammate approved. | run it |
| 11 | Ship and Done | you | Any deployment after the merge, and setting the ticket to Done. | ship, set Done |

## Commands
| When | Command |
|---|---|
| Start or continue | **New ticket** / **Continue** in slipway-ui, or `/slipway PROJ-1234` |
| Where is it? What's next? | `/slipway PROJ-1234 status` |
| Watch every agent live, review and approve | open **Slipway** (macOS app), or run `slipway-dashboard` and open the link it prints (`…/?t=…`) |
| Gates in slipway-ui instead of the chat | `"gates": "ui"` in `~/.claude/slipway.json` |
| Run on Cursor instead of Claude Code | **Runs on** in slipway-ui's sidebar, or **More → Runtime and models…** on a ticket, or `"runtime": "cursor"` in `~/.claude/slipway.json` |
| Let it look after the PRs | **Watch the PRs** in slipway-ui, or `/slipway PROJ-1234 watch` · stop: **Stop watching** / `/slipway PROJ-1234 watch stop` |
| A terminal session holds the ticket | **Take over** in slipway-ui. Only you can; agents can't |
| A round limit stopped a ticket | **Allow one more round & continue** on its card in slipway-ui |
| How did a ticket go? | **How it went** on the ticket's Now tab and **Track record** on the welcome page |
| After "Request changes", by hand | **Fix review threads** in slipway-ui, or `/slipway PROJ-1234 fix-review` |
| The PR is ready | **Merge** in slipway-ui (asks first), or `/slipway PROJ-1234 merge` |
| Single stages on their own | `/intent PROJ-1234 --fix`, `/spec PROJ-1234`, `/plan-intent PROJ-1234`, `/review-intent PROJ-1234` |
| Stop one ticket | **Stop ticket** in slipway-ui (**Resume** continues it) |
| Emergency: stop every agent on the machine | `touch ~/.slipway/STOP` (`rm ~/.slipway/STOP` to resume) |
| Run a repo's checks locally | `~/.claude/skills/slipway/scripts/slipway-verify.sh [--changed] [--offline] [--unsandboxed] [DIR]` (the repo's profile) |
| Print your settings | `~/.claude/skills/slipway/scripts/slipway-config.sh` |
| Self-tests | `bash ~/.claude/skills/slipway/tests/{guard,state,verify,install,pr-snapshot}-test.sh` and `node --test dashboard/*.test.mjs` |
| Remove slipway | `./install.sh --uninstall` (`--purge` also deletes `~/.slipway`) |

## In the repo: `intents/PROJ-1234/`
- `plan.md`: the source of truth for the plan, stamped `<!-- generated-by: /plan-intent · … -->`. Only `/plan-intent` (gate 2) changes it; the implementer never does.
- `spec.md`: features only.
- `metadata.yml`: id, type, status, `intent: jira:PROJ-1234` (or `github:GH-12`), sub-tasks, related repos, and gate approvals.

## Conventions
- **Branch:** `fix|feat/<KEY>`, from `origin/<merge target>`, with the same name in every repo the ticket touches.
- **Commits:** `fix(<scope>): …`, the scope being the Jira sub-task key or, with GitHub Issues, the ticket key. The plan commit is `docs(<scope>): add intent plan`. The repo's own commit rules (e.g. commitlint) apply.
- **PR title:** the same scope. It becomes the squash commit and the changelog line.
- **GitHub Issues:** the PR says `Refs #<n>`, never `Closes`, so the issue stays open for its owner.

## Why the sandbox and the separate worktree
- **Sandbox:** the implementer runs **unattended**, auto-accepting edits and running shell commands for up to an hour, while reading ticket, PR and CI text that anyone can write. It can only write to its worktrees, the repos' `.git` folders, **its own ticket's** `~/.slipway/<KEY>/` folder (never `state.json`, `log.md`, the approvals, the lock or the review files in it), `/tmp`, `~/.npm` and `~/.cache`, cannot read the slipway-ui launch token, and can only reach GitHub, npm, your Jira site and the hosts in `gateway.extraAllowedHosts`. A `.env*` file the run empties is put back afterwards.
- **Worktree:** your main checkout often holds your own work in progress. The agent never mixes its changes into yours, and two tickets can run in parallel.

## Where things live
| Path | Contents |
|---|---|
| this repo (wherever you cloned it) | **the real files**: `skills/`, `agents/`, `hooks/`, `security/`, `settings/`, `install.sh` |
| `~/.claude/slipway.json` | your settings, written by `install.sh` |
| `~/.claude/skills/{slipway,slipway-*,intent,spec,plan-intent,review-intent}`, `~/.claude/agents/slipway-*.md`, `~/.claude/hooks/{slipway-guard.py,slipway-notify.sh,gateway-token.sh}`, `~/.local/bin/slipway-dashboard` | links into the repo |
| `~/.slipway/guard.log` | every action the guard denied or asked about (rotated at 5 MB) |
| `~/.claude/slipway-installed.json` | what `install.sh` added, so `--uninstall` removes exactly that |
| `~/.slipway/PROJ-1234/` | local state only: `state.json` and `log.md` (written only through `slipway-state.sh`), `run.lock`, `override.json`, `metrics.json`, stage files, watch snapshots, CI logs |
| `<worktrees>/<repo>/PROJ-1234/` | the agent's worktree |

## Safety
- **The guard runs in all your sessions.** It never allows pushes to a target branch, force-push, approving, resolving threads, a raw `gh pr merge`, writes to a GitHub issue, reading Keychain secrets, or destructive Atlassian operations.
- **It asks first** before changes to `.github`, the settings, the hooks, before `git reset --hard`, and before calls to unknown hosts. Inside `/slipway` worktrees it denies them.
- **Kill switch:** `~/.slipway/STOP`. It also stops a running watch at its next tick.

## When something goes wrong
- **"blocked":** `/slipway PROJ-1234 status` shows why. Fix the cause, then rerun `/slipway PROJ-1234`.
- **The guard denied something:** that's intended. The agent stops and reports.
- **"branch is checked out in your main checkout":** switch your main checkout away, then rerun.
- **"no profile for <repo>":** set `repos[].profile` in `~/.claude/slipway.json`.
- **`merge` refused:** the ❌ lines say what's missing.
- **A round limit** (3 per kind) or a merge conflict needs you: fix it, or press **Allow one more round & continue** in slipway-ui.
- **"held by a terminal session":** finish or close that session, or press **Take over** in slipway-ui. A dead session's lock expires by itself.
- **A run ended on its turn or cost cap** (200 turns or 15 USD for the coordinator, `limits` in `slipway.json`): the reason is in the log; press **Continue**.

---
name: slipway-implement
description: Implementation coordinator for /slipway. Ensures the ticket worktree is ready and executes the sandboxed headless implementer agent for either an approved plan or a fix list.
argument-hint: "PROJ-1234 [repo] [fixes <fixlist.json>]"
model: sonnet
allowed-tools: Read, Write, Edit, Bash(slipway *), Bash(git -C *), Bash(cat *), Bash(jq *), Bash(mkdir -p *), Bash(rm -f *), mcp__atlassian__getJiraIssue, mcp__atlassian__transitionJiraIssue, mcp__atlassian__discover, mcp__atlassian__executeRead
---

# `slipway-implement` — Sandboxed Implementation Coordinator

Coordinate headless code generation via `slipway run-agent … implementer`, which runs sandboxed inside the ticket worktree using role prompt `~/.claude/skills/slipway/prompts/implementer.md`.
**Never edit repository source files directly yourself.**

Arguments: `$ARGUMENTS`
- `<MAIN>`: primary ticket key (required);
- `<repo>`: optional repository filter (defaults to all incomplete repos in `state.repos`);
- `fixes <fixlist.json>`: optional fix-mode trigger.

## Preconditions
- Read `~/.slipway/<MAIN>/state.json`.
- **Plan mode** requires `gates.plan` to be populated and `intents/<MAIN>/plan.md` committed in the worktree. **Fix mode** requires the fix-list JSON file to exist.
- Abort immediately if `~/.slipway/STOP` exists or `state.blocked` is set.

## Execution Per Repository
1. **Worktree:** Run `slipway worktree <repo> <MAIN> <state.kind>` (`fix` or `feat`) and save the printed path and branch into `state.work[repo].worktree` and `.branch`.
   - Exit `4`: branch is checked out in the user's primary checkout—stop and inform the user without switching their branch.
   - Exit `5`: repository profile `setup()` failed—report the log file path and stop.
2. **Model selection:**
   - Default to `sonnet` (code tier).
   - Escalate to `opus` (reason tier) in plan mode when planned steps touch `Reviewed`-tier paths (migrations, auth/guards/permissions/tokens, CI, or infrastructure—the paths flagged by `slipway risk-tier`).
   - Always use `sonnet` in fix mode.
3. **Jira sub-task transition (plan mode, Jira only, best effort):** Transition this repo's sub-task to *In Progress* (never touch the main business ticket; skip for GitHub Issues). Discover transition IDs via `discover` → `listJiraIssueTransitions`, then invoke `transitionJiraIssue`; log and skip if no matching transition exists.
4. **Author task brief:** Write `~/.slipway/<MAIN>/task-<role>-<repo>.md` containing:
   - line 1 verbatim: `mode: plan` or `mode: fixes` (parsed by `slipway run-agent`);
   - repository name, primary ticket key, commit scope key (Jira sub-task key(s) or `<MAIN>` for GitHub Issues), and commit kind (`fix`/`feat`);
   - absolute paths to `<worktree>/intents/<MAIN>/plan.md` (plus `spec.md` if present), `refined.md`, and the fix-list JSON (fix mode);
   - absolute result output path: `~/.slipway/<MAIN>/result-<mode>-<repo>.json`.
   Do not paste raw tracker content inline; reference files only.
5. **Launch sandboxed implementer:**
   - Clear any stale result artifact first (`rm -f ~/.slipway/<MAIN>/result-<mode>-<repo>.json`).
   - Execute `slipway run-agent <worktree> <MAIN> implementer <model> <task-file> <turns>` (`80` turns for plan mode, `40` for fix mode).
   - **Code-enforced round counting (fix mode):** Derive round kind from the fix-list filename (`fixlist-review-*` → `review`, `fixlist-threads-*` → `fixReview`, `fixlist-ci-*` → `ci`, `fixlist-conflict-*` → `conflict`) and pass `SLIPWAY_ROUND_KIND=<kind> slipway run-agent …`. Exit `7` means the round ceiling (3 plus any console override) is exhausted: record `.blocked = {stage: "implement", repo: "<repo>", reason: "round limit: <kind>"}` via `slipway state set`, inform the user, and stop without retrying.
   - **Blocking execution only:** Never use `run_in_background: true` and never end your turn while an implementer runs. Use a blocking `Bash` call with a long timeout (e.g. `timeout: 600000`). For multi-repo parallel runs, launch both inside one blocking shell invocation (`slipway run-agent … & p1=$!; slipway run-agent … & p2=$!; wait $p1; rc1=$?; wait $p2; rc2=$?`).
6. **Collect & post-verify:**
   - Parse the result JSON and run telemetry JSON (printed path from `slipway run-agent`: `num_turns`, `total_cost_usd`, `is_error`).
   - Log via `slipway state log <MAIN> implement "<mode> <repo> <model> <turns> turns $<cost> <status> <commits>"`.
   - **Unsandboxed test suites:** Suites requiring local port binding (`UNSANDBOXED_STEPS` in the repo profile) emit `SANDBOX_SKIP` inside the sandbox. If the profile declares any, run `slipway verify --unsandboxed <worktree>` synchronously after the implementer completes and log the outcome. Any `FAIL` here is a real verification failure.
   - **Single max-turns continuation:** If the result file is absent and the run telemetry reports `subtype: "error_max_turns"` (or no run JSON exists despite new commits), inspect `slipway state get <MAIN> .work.<repo>.continuations`. If `null` or `0`:
     - Set `.work.<repo>.continuations = 1` and log `"<repo> ran out of turns, continuing once"`;
     - Write `~/.slipway/<MAIN>/task-<role>-<repo>-cont.md` preserving line 1 (`mode: …`), adding `continuation: yes` on line 2, followed by the original task text plus an **Already done** section containing `git -C <worktree> log --oneline origin/<merge target>..HEAD` and `git -C <worktree> status --short`, instructing the implementer to resume without redoing existing commits;
     - Re-run step 5 (`continuation: yes` does not increment the round counter) and re-collect.
     If `continuations` is already `1`, transition to `blocked`.
   - If the result file is missing or `status == "blocked"`, set `.blocked = {stage: "implement", repo: "<repo>", reason: "<reason>"}`, display the reason and tail of `<run>.json.stderr` if available, and stop.
7. **Advance state:** In plan mode, set `slipway state set <MAIN> '.stage = "review"'`. In fix mode, return the structured `items` list to the calling skill (`review-intent` or `slipway-fix-review`).

Present only a concise summary per repository: commits (one line each), verification summary lines, and any `noticed` items.

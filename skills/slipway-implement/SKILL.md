---
name: slipway-implement
description: Stage 4 of /slipway. Creates the ticket worktree and runs the headless implementer agent (sandboxed) for the approved plan, or for a fix list from review / PR threads.
argument-hint: "PROJ-1234 [repo] [fixes <fixlist.json>]"
model: sonnet
allowed-tools: Read, Write, Edit, Bash(~/.claude/skills/slipway/scripts/*), Bash(git -C *), Bash(cat *), Bash(jq *), Bash(mkdir -p *), mcp__atlassian__getJiraIssue, mcp__atlassian__transitionJiraIssue, mcp__atlassian__discover, mcp__atlassian__executeRead
---

# slipway-implement: coordinate, don't code

You are the coordinator. The code is written by the headless **implementer agent**: `run-agent.sh … implementer`. It runs inside the worktree in the bash sandbox, with the role prompt `~/.claude/skills/slipway/prompts/implementer.md`.
**Never edit code in the worktree yourself.**

Arguments: `$ARGUMENTS`
- main key, required;
- optional repo; default: every repo in `state.repos` that is not done;
- optional `fixes <file>`, for fix mode.

Scripts live in `~/.claude/skills/slipway/scripts/`.

## Preconditions
- Read `~/.slipway/<MAIN>/state.json`.
- **Plan mode** needs `gates.plan` to be set and `intents/<MAIN>/plan.md` committed in the worktree. **Fix mode** needs the fix-list file to exist.
- Stop if `~/.slipway/STOP` exists or `state.blocked` is set.

## Per repo
1. **Worktree:** `worktree.sh <repo> <MAIN> <state.kind>`, where `kind` is `fix|feat`. It prints the path. Save `state.work[repo].worktree` and `.branch`.
   - Exit 4 means the branch is checked out in the user's main checkout. Stop and tell the user. Never switch their checkout.
   - Exit 5 means the repo profile's `setup()` failed (it names its log). Stop and tell the user.
2. **Model:**
   - Default is `sonnet`.
   - Use `opus` when the plan steps for this repo touch migrations, guards/auth/permissions/tokens, or CI/infra paths. These are the paths `risk-tier.sh` calls *Reviewed*.
   - Fix mode always uses `sonnet`.
3. **Jira (plan mode only, Jira only, best effort):** move this repo's sub-task to *In Progress*. Never move the main (business) ticket. With GitHub Issues, skip this step.
   - Find the transition id with `discover` → `listJiraIssueTransitions`, then call `transitionJiraIssue` with that id.
   - If there is no such transition, skip it and note it in the log.
4. **Task file:** write `~/.slipway/<MAIN>/task-<role>-<repo>.md` with:
   - first line exactly `mode: plan` or `mode: fixes` (the launcher reads it);
   - repo; main key; the commit key (the sub-task key(s) for this repo with Jira, the main key with GitHub Issues); commit type `kind`;
   - absolute paths of `<worktree>/intents/<MAIN>/plan.md` (and `spec.md`), `refined.md` and the fix list (fix mode);
   - the **result file** path `~/.slipway/<MAIN>/result-<mode>-<repo>.json`.
   Paste nothing from the tracker into it except via those files.
5. **Run:** remove any stale result file first (`slipway-result.sh <MAIN> <mode> <repo> clear`), then run `run-agent.sh <worktree> <MAIN> implementer <model> <task-file> <turns>`.
   - Turns are 80 for plan and 40 for fixes.
   - **Fix mode counts a round, in code.** The kind comes from the fix-list file name: `fixlist-review-*` = `review`, `fixlist-threads-*` = `fixReview`, `fixlist-ci-*` = `ci`, `fixlist-conflict-*` = `conflict`. Run `SLIPWAY_ROUND_KIND=<kind> run-agent.sh ...`. The launcher refuses with **exit 7** when that kind's rounds are used up (3, plus what the user allowed in slipway-ui): then `slipway-state.sh set` `.blocked = {stage: "implement", repo: "<repo>", reason: "round limit: <kind>"}`, tell the user, and stop. Never retry or work around it.
   - **Never use `run_in_background: true` and never end your turn while an implementer is running.** In slipway-ui, ending a turn exits the coordinator and leaves the ticket stopped until the user presses Continue. Run `run-agent.sh` in a blocking Bash call (with a long timeout, e.g. `timeout: 600000` or polling `kill -0 $pid` inside one shell if longer). When running several repos in parallel, launch them in one Bash command (`run-agent.sh ... & p1=$!; run-agent.sh ... & p2=$!; wait $p1; rc1=$?; wait $p2; rc2=$?`) so the call blocks until both finish.
6. **Collect:**
   - Read the result file and the run JSON (its path is printed by `run-agent.sh`; read `num_turns`, `total_cost_usd`, `is_error`).
   - `slipway-state.sh log <MAIN> implement "<mode> <repo> <model> <turns> turns $<cost> <status> <commits>"`.
   - **Sandbox-only test failures:** the sandbox blocks binding a local port, so suites that start a server (the repo profile lists them in `UNSANDBOXED_STEPS`) can't run inside it. `slipway-verify.sh` reports them as `SANDBOX_SKIP`, never `FAIL`. After the implementer finishes, if the profile has any, run them once outside the sandbox: `slipway-verify.sh --unsandboxed <worktree>`, a blocking call. Log the outcome with `slipway-state.sh log`. A `FAIL` there is real: treat it like a failed verify.
   - **Ran out of turns** (the result file is missing and the run JSON has `subtype` `error_max_turns`, or no run JSON at all with commits already made): continue **once**. Read `slipway-state.sh get <MAIN> .work.<repo>.continuations`; if it is `null` or `0`:
     - `slipway-state.sh set <MAIN> '.work.<repo>.continuations = 1'` and `slipway-state.sh log <MAIN> implement "<repo> ran out of turns, continuing once"`;
     - write `~/.slipway/<MAIN>/task-<role>-<repo>-cont.md` with the same first line as the original task, then `continuation: yes`, then the original task text, then a section "Already done" holding `git -C <worktree> log --oneline origin/<merge target>..HEAD` and `git -C <worktree> status --short`. Tell the implementer to continue from there, not redo commits;
     - run it as in step 5 (a continuation is not a new round: the launcher skips the count for `continuation: yes`) and collect again.
     If `continuations` is already 1, fall through to blocked.
   - If the result file is missing or `status = blocked`:
     - `slipway-state.sh set` `.blocked = {stage: "implement", repo: "<repo>", reason: "<reason>"}`;
     - show the user the reason and the last lines of `<run>.json.stderr` if present;
     - stop.
7. **Plan mode:** `slipway-state.sh set <MAIN> '.stage = "review"'`. Fix mode: return the result items to the caller (review or slipway-fix-review).

Show the user only: repo, commits (one line each), the verify summary, anything in `noticed`.

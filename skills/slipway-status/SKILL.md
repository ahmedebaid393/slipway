---
name: slipway-status
description: Read-only status summary (/slipway <KEY> status). Reports pipeline stage, gate approvals, Jira sub-tasks, PR check/review status per target branch, open thread counts, merge readiness, and the single next action.
argument-hint: "PROJ-1234"
model: haiku
allowed-tools: Read, Bash(gh pr view *), Bash(gh run list *), Bash(slipway review-threads list *), Bash(slipway merge * --dry-run*), Bash(slipway config*), Bash(git -C *), Bash(tail *), mcp__atlassian__getJiraIssue
---

# `slipway-status` — Read-Only Ticket Report

Arguments: `$ARGUMENTS` (primary ticket key). Strictly read-only—never mutate git, GitHub, Jira, or state files.
Run `slipway config` to check the configured tracker and target branches (the final branch is the merge target).

1. Read `~/.slipway/<MAIN>/state.json` and the last 10 lines of `~/.slipway/<MAIN>/log.md`. If no state file exists, report `"not started; run /slipway <MAIN>"` and exit.
2. Summarize current `stage`, gate approval timestamps (`gates.ticket`, `gates.plan`), any active `blocked` reason, and PR watch state (`"watching since <started>, rounds <state.watch.rounds>"` if `state.watch.cron` is set, otherwise `"no watch (start: /slipway <MAIN> watch)"`).
3. **Jira sub-tasks (Jira tracker only):** Fetch compact issue status via `getJiraIssue` for each sub-task and display key, summary, and status.
4. **Pull requests (per repo and target branch):** Run `gh pr view <n> --json state,reviewDecision,mergeable,statusCheckRollup,url` and summarize PR state, review decision, and check counts (passed / failed / pending).
5. **Unresolved threads:** Run `slipway review-threads list <wt> <prs…>` and separate threads into **waiting for agent** vs. **waiting for reviewer** (latest comment begins with `slipway:`).
6. **Merge readiness:** While the merge-target PR is open, run `slipway merge <repo> <MAIN> --dry-run` and display only failing `❌` lines (or `"ready to merge"`).
7. **Post-merge workflow status:** Once merged, run `gh run list --branch <merge target> --limit 3 --json status,conclusion,headSha,url,name`; if a workflow for the merge commit is `waiting`, surface `"workflow run waiting for manual approval: <url>"`.
8. End with the **single recommended next action**, such as:
   - `"request teammate code review"`;
   - `"run /slipway <MAIN> fix-review"`;
   - `"run /slipway <MAIN> merge"`;
   - `"approve the waiting deployment workflow"`;
   - `"done: transition the ticket to Done"`.

Keep output concise: one compact table per repository plus 3 summary lines.

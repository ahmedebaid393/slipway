---
name: slipway-status
description: /slipway <KEY> status. Read-only report of one ticket in /slipway. Covers stage, gates, sub-tasks, the PRs per repo (one per target branch) with checks and review state, open threads and blockers. Any deployment and Done stay manual.
argument-hint: "PROJ-1234"
model: haiku
allowed-tools: Read, Bash(gh pr view *), Bash(gh run list *), Bash(~/.claude/skills/slipway/scripts/review-threads.sh list *), Bash(~/.claude/skills/slipway/scripts/slipway-merge.sh * --dry-run*), Bash(~/.claude/skills/slipway/scripts/slipway-config.sh), Bash(git -C *), Bash(tail *), mcp__atlassian__getJiraIssue
---

# slipway-status: read-only

Arguments: `$ARGUMENTS` (main key). This skill only reads. Never change the tracker, git or GitHub.
`~/.claude/skills/slipway/scripts/slipway-config.sh` prints the tracker and the target branches (the last one is the merge target).

1. Read `~/.slipway/<MAIN>/state.json` and the last 10 lines of `log.md`. If there's no state: say "not started; run `/slipway <MAIN>`".
2. Show the stage, the gates with their approval times, and `blocked` (with its reason) if set. Show the watch: "watching since <started>, rounds <state.watch.rounds>" when `state.watch.cron` is set, otherwise "no watch (start: `/slipway <MAIN> watch`)".
3. With Jira, for each sub-task: run `getJiraIssue` (compact) and show the key, summary and status.
4. For each repo, and each PR in `.work.<repo>.prs` (one per target branch): run `gh pr view <n> --json state,reviewDecision,mergeable,statusCheckRollup,url`. Show the state, the review decision and the checks (passed / failed / pending count).
5. Count the open threads: `review-threads.sh list <wt> <prs…>`. Split them into "waiting for agent" and "waiting for reviewer" (last comment starts with `🤖 slipway:`).
6. **Merge readiness:** if the merge-target PR is open, run `slipway-merge.sh <repo> <MAIN> --dry-run` and show only the ❌ lines (or "ready to merge").
7. **After the merge:** if the merge-target PR is merged, run `gh run list --branch <merge target> --limit 3 --json status,conclusion,headSha,url,name` in the repo. If a run with the merge commit is `waiting`, say "a workflow run is waiting for your approval: <url>".
8. End with the **one next action**, for example:
   - "ask a teammate to review";
   - "run `/slipway <MAIN> fix-review`";
   - "run `/slipway <MAIN> merge`";
   - "approve the waiting workflow run";
   - "done: set the ticket to Done".

Keep the output to one compact table per repo plus 3 lines.

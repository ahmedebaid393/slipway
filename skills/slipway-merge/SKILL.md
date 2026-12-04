---
name: slipway-merge
description: /slipway <KEY> merge. Squash-merges ONLY the PR of the ticket branch to the merge target (the last of branches.targets), through slipway-merge.sh, once its checks pass (a teammate's approval included, unless merge.requireApproval is false). Any deployment after it, and Done, stay with the user.
argument-hint: "PROJ-1234"
model: haiku
allowed-tools: Read, Bash(~/.claude/skills/slipway/scripts/slipway-merge.sh *), Bash(~/.claude/skills/slipway/scripts/slipway-state.sh *), Bash(~/.claude/skills/slipway/scripts/slipway-config.sh), Bash(jq *)
---

# slipway-merge: merge the merge-target PR, nothing else

Arguments: `$ARGUMENTS` (main key). Read `~/.slipway/<KEY>/state.json`. `~/.claude/skills/slipway/scripts/slipway-config.sh`
prints the merge target. For each repo with a PR number for the merge target in `.work.<repo>.prs`:

1. **Check:** run `~/.claude/skills/slipway/scripts/slipway-merge.sh <repo> <KEY> --dry-run` from the session's normal directory, never from a worktree.
   - Show the user the ✅/❌ lines and any ⚠️ warnings, e.g. a PR to another target branch not merged yet.
2. If anything is ❌: stop. Tell the user what's missing, e.g. "needs a teammate approval" or "2 open threads → `/slipway <KEY> fix-review`".
3. If all are ✅: run the same command **without** `--dry-run`. That is the merge.
4. **Record** with `slipway-state.sh set <KEY> '.work.<repo>.merged = {pr: <n>, at: $now}'`. Set `.stage = "merged"` once every repo is merged, and `slipway-state.sh log <KEY> merge "PR #<n> merged into <merge target>"`.

**Never:**
- run `gh pr merge` directly; the guard hook denies it;
- merge the PRs to the other target branches (the user merges those);
- approve anything, or touch a deployment approval.

Tell the user: "Merged PR #n into <merge target>. Any deployment after it, and moving the ticket to Done, are yours."

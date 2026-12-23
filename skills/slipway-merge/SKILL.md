---
name: slipway-merge
description: Verified merge stage (/slipway <KEY> merge). Squash-merges ONLY the merge-target PR (last branch in branches.targets) through `slipway merge` once all status checks, mergeability, open-thread, and approval preconditions pass. Post-merge deployment and closing the ticket remain manual.
argument-hint: "PROJ-1234"
model: haiku
allowed-tools: Read, Bash(slipway merge *), Bash(slipway state *), Bash(slipway config*), Bash(jq *)
---

# `slipway-merge` — Verified Merge-Target Squash Merge

Arguments: `$ARGUMENTS` (primary ticket key). Read `~/.slipway/<KEY>/state.json` and run `slipway config` to identify the merge target (final entry in `branches.targets`).

For each repository containing a merge-target PR number in `.work.<repo>.prs`:

1. **Dry-run verification:** Execute `slipway merge <repo> <KEY> --dry-run` from the normal session directory (never from inside a ticket worktree). Display every `✅`/`❌` check line and any `⚠️` warning (such as unmerged earlier-target PRs).
2. **Halt on failed checks:** If any check reports `❌`, stop immediately and list the missing requirements (for example, `"requires teammate approval"` or `"2 open review threads → run /slipway <KEY> fix-review"`).
3. **Execute squash merge:** When every precondition reports `✅`, execute `slipway merge <repo> <KEY>` without `--dry-run`.
4. **Persist state:** Run `slipway state set <KEY> '.work.<repo>.merged = {pr: <n>, at: $now}'`. Once all configured repositories for the ticket are merged, set `.stage = "merged"`, and log `slipway state log <KEY> merge "PR #<n> merged into <merge target>"`.

## Strictly Prohibited
- Calling `gh pr merge` directly (blocked by `slipway-guard.py`).
- Merging PRs targeting earlier branches in `branches.targets` (those remain manual).
- Approving PRs or approving deployment workflows.

Conclude by informing the user: `"Merged PR #<n> into <merge target>. Any post-merge deployment and moving the ticket to Done remain manual."`

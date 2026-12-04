#!/usr/bin/env bash
# slipway-merge.sh <repo> <PROJ-MAIN> [--dry-run] [--pr <n>]
# Squash-merges ONLY the PR fix|feat/PROJ-<main> -> <merge target> (the last of branches.targets, default main), and
# only when every precondition holds. merge.requireApproval (default true) decides whether a teammate's approval is one.
# Exit: 0 merged (or would merge with --dry-run), 1 a precondition failed, 2 usage error.
set -uo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/slipway-key.sh"
REPO=${1:-}; MAIN=${2:-}; shift 2 2>/dev/null || true
DRY=0; PR=""
while [ $# -gt 0 ]; do case "$1" in --dry-run) DRY=1 ;; --pr) PR=$2; shift ;; esac; shift; done
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$HERE/slipway-config.sh"
[[ "$MAIN" =~ $SLIPWAY_TICKET_RE ]] || { echo "usage: slipway-merge.sh <repo> <PROJ-MAIN> [--dry-run] [--pr n]"; exit 2; }
MT=$SLIPWAY_MERGE_TARGET
[ -f "$HOME/.slipway/STOP" ] && { echo "REFUSE: kill switch ~/.slipway/STOP present"; exit 1; }
case "$PWD" in "$SLIPWAY_WORKTREES/"*) echo "REFUSE: slipway-merge must not run from an agent worktree"; exit 1 ;; esac
# your login, live from gh (not from a file), so "approved by someone else" can't be faked
ME=$(gh api user --jq .login 2>/dev/null) && [ -n "$ME" ] || { echo "REFUSE: cannot read your GitHub login (gh auth status)"; exit 1; }
SRC=$("$HERE/repo-path.sh" "$REPO") || exit 2
cd "$SRC" || exit 2
STATE="$HOME/.slipway/$MAIN/state.json"
BRANCH=""; WT=""
if [ -f "$STATE" ]; then
  BRANCH=$(jq -r --arg r "$REPO" '.work[$r].branch // empty' "$STATE")
  WT=$(jq -r --arg r "$REPO" '.work[$r].worktree // empty' "$STATE")
  [ -z "$PR" ] && PR=$(jq -r --arg r "$REPO" --arg b "$MT" '.work[$r].prs[$b] // empty' "$STATE")
fi
[ -n "$PR" ] && [ "$PR" != 0 ] || { echo "REFUSE: no PR number to $MT (state or --pr)"; exit 1; }

J=$(gh pr view "$PR" --json number,state,isDraft,baseRefName,headRefName,reviewDecision,mergeable,latestReviews,statusCheckRollup,url) || { echo "REFUSE: cannot read PR #$PR"; exit 1; }
fail=0; check() { if [ "$1" = ok ]; then echo "  ✅ $2"; else echo "  ❌ $2"; fail=1; fi; }
echo "slipway-merge · $REPO · $MAIN · PR #$PR $(jq -r .url <<<"$J")"
[ "$(jq -r .state <<<"$J")" = OPEN ] && check ok "open" || check no "open (state $(jq -r .state <<<"$J"))"
[ "$(jq -r .isDraft <<<"$J")" = false ] && check ok "not a draft" || check no "not a draft"
[ "$(jq -r .baseRefName <<<"$J")" = "$MT" ] && check ok "base is $MT" || check no "base is $MT (is $(jq -r .baseRefName <<<"$J"))"
head=$(jq -r .headRefName <<<"$J")
if [[ "$head" =~ $SLIPWAY_BRANCH_RE ]] && [[ "$head" == */"$MAIN" ]] && { [ -z "$BRANCH" ] || [ "$head" = "$BRANCH" ]; }; then
  check ok "head branch $head"; else check no "head branch $head is fix|feat/$MAIN${BRANCH:+ and equals state ($BRANCH)}"; fi
if [ "$SLIPWAY_REQUIRE_APPROVAL" = true ]; then
  [ "$(jq -r .reviewDecision <<<"$J")" = APPROVED ] && check ok "review decision APPROVED" || check no "review decision APPROVED (is $(jq -r '.reviewDecision // "none"' <<<"$J"))"
  approvers=$(jq -r --arg me "$ME" '[.latestReviews[] | select(.state=="APPROVED" and .author.login != $me) | .author.login] | unique | join(", ")' <<<"$J")
  [ -n "$approvers" ] && check ok "approved by a teammate ($approvers)" || check no "approved by someone other than $ME"
else
  [ "$(jq -r .reviewDecision <<<"$J")" != CHANGES_REQUESTED ] && check ok "no changes requested (approval not required: merge.requireApproval is false)" \
    || check no "no changes requested (a reviewer requested changes)"
fi
bad=$(jq -r '[.statusCheckRollup[] | select(((.status // "COMPLETED") != "COMPLETED") or ((.conclusion // .state // "SUCCESS") | IN("SUCCESS","NEUTRAL","SKIPPED") | not)) | (.name // .context)] | join(", ")' <<<"$J")
total=$(jq '.statusCheckRollup | length' <<<"$J")
[ -z "$bad" ] && check ok "all $total checks green" || check no "checks green (not green: $bad)"
[ "$(jq -r .mergeable <<<"$J")" = MERGEABLE ] && check ok "mergeable" || check no "mergeable (is $(jq -r .mergeable <<<"$J"))"
open=$("$HERE/review-threads.sh" list "$SRC" "$PR" 2>/dev/null | jq 'length' 2>/dev/null || echo "?")
[ "$open" = 0 ] && check ok "no unresolved review threads" || check no "no unresolved review threads ($open open)"

for base in $SLIPWAY_TARGETS; do
  [ "$base" = "$MT" ] && continue
  n=$( [ -f "$STATE" ] && jq -r --arg r "$REPO" --arg b "$base" '.work[$r].prs[$b] // empty' "$STATE")
  [ -n "$n" ] && [ "$n" != 0 ] || continue
  s=$(gh pr view "$n" --json state --jq .state 2>/dev/null)
  [ "$s" = MERGED ] || echo "  ⚠️  PR #$n -> $base is $s (not merged yet; the other target PRs are yours to merge)"
done

[ $fail = 0 ] || { echo "REFUSE: preconditions not met, nothing merged"; exit 1; }
if [ $DRY = 1 ]; then echo "DRY-RUN: would run gh pr merge $PR --squash"; exit 0; fi
gh pr merge "$PR" --squash || { echo "FAIL: gh pr merge returned an error"; exit 1; }
echo "MERGED #$PR into $MT. Any deployment after it, and moving the ticket to Done, stay yours."

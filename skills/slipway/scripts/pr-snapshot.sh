#!/usr/bin/env bash
# pr-snapshot.sh <repo> <PROJ-MAIN> [--no-save]
# Read-only. Snapshots the ticket's PRs (one per target branch, branches.targets in ~/.claude/slipway.json) and prints
#   {"repo", "at", "prs": {...}, "events": [...]}
# where events are only what CHANGED since the last snapshot (~/.slipway/<MAIN>/watch-<repo>.json):
#   main_closed        the merge-target PR is merged or closed    -> stop the watch
#   check_failed       a check failed on the current head commit  -> {pr, base, name, runId, url}
#   threads            unresolved threads waiting for the agent   -> {pr, base, ids}
#   conflict           the PR conflicts with its base             -> {pr, base}
#   review_decision    APPROVED / CHANGES_REQUESTED changed       -> {pr, base, from, to}
#   comments           new top-level PR comments from reviewers   -> {pr, base, ids}
#                      (people only: not bots, not the user (ghUser), not a `🤖 slipway:` reply or the
#                      review report; only comments after our last `🤖 slipway:` reply on that PR)
# Saves the new snapshot unless --no-save. Exit 0 ok, 1 read error, 2 usage.
set -uo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/slipway-key.sh"
REPO=${1:-}; MAIN=${2:-}; SAVE=1; [ "${3:-}" = --no-save ] && SAVE=0
[[ "$MAIN" =~ $SLIPWAY_TICKET_RE ]] || { echo "usage: pr-snapshot.sh <repo> <PROJ-MAIN> [--no-save]" >&2; exit 2; }
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$HERE/slipway-config.sh"
STATE="$HOME/.slipway/$MAIN/state.json"; PREV="$HOME/.slipway/$MAIN/watch-$REPO.json"
[ -f "$STATE" ] || { echo "pr-snapshot: no state for $MAIN" >&2; exit 1; }
SRC=$("$HERE/repo-path.sh" "$REPO") || exit 2
cd "$SRC" || exit 1

prs='{}'; nums=()
for base in $SLIPWAY_TARGETS; do
  n=$(jq -r --arg r "$REPO" --arg b "$base" '.work[$r].prs[$b] // 0' "$STATE")
  [ "$n" = 0 ] && continue
  j=$(gh pr view "$n" --json number,state,mergeable,reviewDecision,headRefOid,statusCheckRollup) || { echo "pr-snapshot: cannot read PR #$n" >&2; exit 1; }
  # failing checks on this head: name, run id (from the Actions URL) and url
  j=$(jq --arg b "$base" '{number, base: $b, state, mergeable, reviewDecision, head: .headRefOid,
        failing: [.statusCheckRollup[]
          | select(((.status // "COMPLETED") == "COMPLETED") and ((.conclusion // .state // "SUCCESS") | IN("FAILURE","ERROR","TIMED_OUT","CANCELLED","ACTION_REQUIRED","STARTUP_FAILURE")))
          | {name: (.name // .context), url: (.detailsUrl // .targetUrl // ""),
             runId: ((.detailsUrl // "") | (capture("/actions/runs/(?<id>[0-9]+)") // {id: null}) | .id)}]}' <<<"$j")
  prs=$(jq --arg b "$base" --argjson v "$j" '. + {($b): $v}' <<<"$prs")
  [ "$(jq -r .state <<<"$j")" = OPEN ] && nums+=("$n")
done

threads='[]'
if [ ${#nums[@]} -gt 0 ]; then
  threads=$("$HERE/review-threads.sh" list "$SRC" "${nums[@]}") || { echo "pr-snapshot: cannot list threads" >&2; exit 1; }
fi
# waiting for the agent = unresolved and the last comment is not ours
waiting=$(jq '[.[] | select((.comments.nodes[-1].body // "") | startswith("🤖 slipway:") | not)
               | {id, pr, last: .comments.nodes[-1].databaseId}]' <<<"$threads")

# Top-level PR comments (reviewers often review there instead of in threads). Reviewer comments
# posted after our last `🤖 slipway:` reply on the same PR are waiting for the agent.
comments='[]'
if [ ${#nums[@]} -gt 0 ]; then
  comments=$("$HERE/pr-comments.sh" "$SRC" "${nums[@]}" | jq '[.[] | {id, pr, author}]') || { echo "pr-snapshot: cannot list comments" >&2; exit 1; }
fi

prev='{}'; [ -f "$PREV" ] && prev=$(cat "$PREV")
now=$(date -u +%Y-%m-%dT%H:%M:%SZ)
snap=$(jq -n --arg repo "$REPO" --arg at "$now" --argjson prs "$prs" --argjson waiting "$waiting" \
  --argjson comments "$comments" \
  '{repo: $repo, at: $at, prs: $prs, waiting: $waiting, comments: $comments}')

events=$(jq -n --argjson cur "$snap" --argjson old "$prev" --arg mt "$SLIPWAY_MERGE_TARGET" '
  def oldpr($b): ($old.prs[$b] // {});
  [ ($cur.prs[$mt] // null) | select(. != null and .state != "OPEN") | {type: "main_closed", pr: .number, state} ]
  + [ $cur.prs[] | . as $p | .failing[]
      | select(. as $f | (oldpr($p.base).head != $p.head) or ((oldpr($p.base).failing // []) | map(.name) | index($f.name) | not))
      | {type: "check_failed", pr: $p.number, base: $p.base, name, runId, url} ]
  + [ $cur.prs[] | select(.mergeable == "CONFLICTING" and ((oldpr(.base).mergeable != "CONFLICTING") or (oldpr(.base).head != .head)))
      | {type: "conflict", pr: .number, base} ]
  + [ $cur.prs[] | select(.reviewDecision != (oldpr(.base).reviewDecision // .reviewDecision) and (.reviewDecision | IN("APPROVED","CHANGES_REQUESTED")))
      | {type: "review_decision", pr: .number, base, from: oldpr(.base).reviewDecision, to: .reviewDecision} ]
  + ( [ $cur.waiting[] | select(. as $t | ($old.waiting // []) | map(select(.id == $t.id and .last == $t.last)) | length == 0) ]
      | group_by(.pr) | map({type: "threads", pr: .[0].pr, ids: map(.id)})
      | map(. as $e | . + {base: ([$cur.prs[] | select(.number == $e.pr) | .base][0])}) )
  + ( [ $cur.comments[] | select(. as $c | ($old.comments // []) | map(.id) | index($c.id) | not) ]
      | group_by(.pr) | map({type: "comments", pr: .[0].pr, ids: map(.id)})
      | map(. as $e | . + {base: ([$cur.prs[] | select(.number == $e.pr) | .base][0])}) )
')

[ "$SAVE" = 1 ] && printf '%s\n' "$snap" > "$PREV"
jq --argjson e "$events" '. + {events: $e} | del(.waiting, .comments)' <<<"$snap"

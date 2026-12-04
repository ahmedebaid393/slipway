#!/usr/bin/env bash
# slipway-rounds.sh <KEY> <repo> <review|fixReview|ci|conflict> check|take
# The round limits, in code. `take` counts one round in state.json (work.<repo>.rounds.<kind>) and exits 7 when the
# limit is used up; `check` only reports. The limit is 3 per kind (limits.<kind> in ~/.claude/slipway.json), plus the
# extra rounds the user granted in slipway-ui ("Allow one more round" writes ~/.slipway/<KEY>/override.json, which no agent
# can write). Kinds: review = the self-review loop before the PR, fixReview = answering PR threads, ci = a failing
# check, conflict = a conflict with the merge target.
# Exit: 0 round available (and counted by take), 7 limit reached, 2 usage.
set -uo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/slipway-key.sh"
KEY=${1:-}; REPO=${2:-}; KIND=${3:-}; ACT=${4:-}
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SLIPWAY_DIR=${SLIPWAY_STATE_DIR:-$HOME/.slipway}
[[ "$KEY" =~ $SLIPWAY_KEY_RE ]] && [[ "$REPO" =~ ^[a-z0-9][a-z0-9._-]{0,39}$ ]] && [[ "$KIND" =~ ^(review|fixReview|ci|conflict)$ ]] && [[ "$ACT" =~ ^(check|take)$ ]] \
  || { sed -n '2,3p' "$0" | sed 's/^# \{0,1\}//' >&2; exit 2; }
CFG="$HOME/.claude/slipway.json"
limit=3; [ -f "$CFG" ] && limit=$(jq -r --arg k "$KIND" '.limits[$k] // 3' "$CFG" 2>/dev/null || echo 3)
extra=0; [ -f "$SLIPWAY_DIR/$KEY/override.json" ] && extra=$(jq -r --arg k "$KIND" '.[$k] // 0' "$SLIPWAY_DIR/$KEY/override.json" 2>/dev/null || echo 0)
count=$("$HERE/slipway-state.sh" get "$KEY" ".work.$REPO.rounds.$KIND // 0" 2>/dev/null || echo 0)
allowed=$((limit + extra))
if [ "$count" -ge "$allowed" ]; then
  echo "slipway-rounds: $KIND round limit reached for $KEY/$REPO ($count of $allowed). Set blocked (reason \"round limit: $KIND\") and stop. Only the user can allow one more round, in slipway-ui." >&2
  exit 7
fi
if [ "$ACT" = take ]; then
  "$HERE/slipway-state.sh" set "$KEY" ".work.$REPO.rounds.$KIND = ((.work.$REPO.rounds.$KIND // 0) + 1)" || exit 1
  "$HERE/slipway-state.sh" log "$KEY" "$KIND" "round $((count + 1)) of $allowed ($REPO)"
  echo "round $((count + 1)) of $allowed"
else
  echo "round $((count + 1)) of $allowed available"
fi

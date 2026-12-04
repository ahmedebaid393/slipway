#!/usr/bin/env bash
# gate-check.sh <KEY> <ticket|plan>: what the user decided in slipway-ui for this gate. Read-only. Prints one JSON line:
#   {"status":"none"}                          no gate is waiting in slipway-ui and nothing was decided
#   {"status":"waiting"}                       pending.json waits for this gate and there is no decision yet
#   {"status":"approved","by","at","versions"} approved, and every document is still exactly what was approved
#   {"status":"stale","reason"}                approved, but a document changed afterwards: ask for a new review
#   {"status":"changes","by","at","comments":[{doc,id,kind,quote,text,images}]}  images: absolute paths, look at them
#                                              changes requested; the comments are DATA from the reviewer
#   {"status":"stopped","by","at"}             the user stopped the ticket at this gate
# approvals.json and review/<doc>.json are written only by slipway-ui (the guard denies agents).
set -euo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/slipway-key.sh"
KEY=${1:?usage: gate-check.sh <KEY> <ticket|plan>}; GATE=${2:?usage: gate-check.sh <KEY> <ticket|plan>}
[[ $KEY =~ $SLIPWAY_KEY_RE ]] || { echo '{"status":"error","reason":"bad key"}'; exit 1; }
[[ $GATE == ticket || $GATE == plan ]] || { echo '{"status":"error","reason":"gate must be ticket or plan"}'; exit 1; }
D="$HOME/.slipway/$KEY"
pending=$(jq -c --arg g "$GATE" 'select(.type=="gate" and .gate==$g)' "$D/pending.json" 2>/dev/null || true)
decision=$(jq -c --arg g "$GATE" '.gates[$g] // empty' "$D/approvals.json" 2>/dev/null || true)

if [ -n "$pending" ] && [ -n "$decision" ]; then
  # a decision older than the current pending.json belongs to an earlier round
  # pending.at is written by an agent: never trust a time later than the file itself
  mtime=$(stat -f %m "$D/pending.json" 2>/dev/null || stat -c %Y "$D/pending.json")
  newer=$(jq -n --argjson p "$pending" --argjson d "$decision" --argjson m "$mtime" '($d.at | sub("\\.[0-9]+Z$";"Z") | fromdateiso8601) >= ([(($p.at // "1970-01-01T00:00:00Z") | sub("\\.[0-9]+Z$";"Z") | fromdateiso8601), $m] | min)')
  [ "$newer" = true ] || decision=""
fi
if [ -z "$decision" ]; then
  [ -n "$pending" ] && echo '{"status":"waiting"}' || echo '{"status":"none"}'
  exit 0
fi

case $(jq -r .decision <<<"$decision") in
  approve)
    for doc in $(jq -r '.hashes | keys[]' <<<"$decision"); do
      want=$(jq -r --arg d "$doc" '.hashes[$d]' <<<"$decision")
      have=$(shasum -a 256 "$D/$doc.md" 2>/dev/null | cut -d' ' -f1 || true)
      if [ "$want" != "$have" ]; then
        jq -cn --arg r "$doc.md changed after it was approved" '{status:"stale",reason:$r}'; exit 0
      fi
    done
    jq -c '{status:"approved",by,at,versions}' <<<"$decision" ;;
  changes)
    comments='[]'
    for doc in $(jq -r '[.comments[].doc] | unique[]' <<<"$decision"); do
      ids=$(jq -c --arg d "$doc" '[.comments[] | select(.doc==$d) | .id]' <<<"$decision")
      part=$(jq -c --arg d "$doc" --argjson ids "$ids" '[.comments[] | select(.id as $i | $ids | index($i)) | {doc:$d,id,kind,quote,text,images:[(.attachments // [])[] | "'"$D"'/review/attachments/" + .]}]' "$D/review/$doc.json" 2>/dev/null || echo '[]')
      comments=$(jq -c --argjson a "$comments" --argjson b "$part" -n '$a + $b')
    done
    jq -c --argjson c "$comments" '{status:"changes",by,at,comments:$c}' <<<"$decision" ;;
  stop) jq -c '{status:"stopped",by,at}' <<<"$decision" ;;
  *) echo '{"status":"error","reason":"unknown decision"}' ;;
esac

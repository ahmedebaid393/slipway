#!/usr/bin/env bash
# slipway-metrics.sh <KEY>: writes ~/.slipway/<KEY>/metrics.json from what the ticket left behind (state.json, log.md and
# the headless result files). Read-only on everything else; safe to run any time, run at in-review and merged.
#   leadTime        first log line, stage→pr, stage→merged (ISO times, null when not reached) and the hours between
#   interventions   what you had to do: gate decisions, allows, answers, unblocks, round overrides, takeovers
#   cost            headless runs (implementer, reviews: their result JSONs) + slipway-ui coordinator runs (log lines)
#   rounds, blocked how many fix rounds per kind and repo; how many times the ticket went to blocked
# Both log formats are read: `<ISO> <stage>: text` and the old `- <ISO> | <stage> | text`.
set -uo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/slipway-key.sh"
KEY=${1:-}
[[ "$KEY" =~ $SLIPWAY_KEY_RE ]] || { sed -n '2,2p' "$0" >&2; exit 2; }
D="$HOME/.slipway/$KEY"; [ -f "$D/state.json" ] || { echo "slipway-metrics: no state for $KEY" >&2; exit 1; }
LOG="$D/log.md"; [ -f "$LOG" ] || LOG=/dev/null
iso='[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}Z'
first() { grep -E "$1" "$LOG" 2>/dev/null | grep -oE "$iso" | head -1; }
count() { grep -cE "$1" "$LOG" 2>/dev/null || true; }
START=$(grep -oE "$iso" "$LOG" 2>/dev/null | head -1)
PR=$(first '(stage→|stage -> )(pr|in-review)|Z pr: pushed|\| pr \|')
MERGED=$(first '(stage→|stage -> )merged|Z merge: merged')
GATES=$(count 'slipway-ui: Gate [0-9] .*(approved|changes requested|stopped)')
ALLOWS=$(count 'slipway-ui: allowed ')
ANSWERS=$(count 'slipway-ui: answered a question')
UNBLOCK=$(count 'slipway-ui: unblocked')
OVERRIDES=$(count 'slipway-ui: allowed one more')
TAKEOVER=$(count 'slipway-ui: took over')
RESUMED=$(count 'slipway-ui: ticket resumed')
BLOCKED=$(count '(stage→|stage -> )blocked')
RUNS=$(count 'slipway-ui: run (done|failed)')
UICOST=$(grep -E 'slipway-ui: run (done|failed|stopped)' "$LOG" 2>/dev/null | grep -oE '\(\$[0-9.]+\)' | tr -d '($)' | paste -sd+ - | bc -l 2>/dev/null || echo 0)
HEAD=$(for f in "$D"/*.json; do jq -c 'select(type == "object" and (.total_cost_usd | type) == "number") | {n: (input_filename), c: .total_cost_usd}' "$f" 2>/dev/null; done | jq -s '{runs: length, usd: (map(.c) | add // 0)}')
jq -n --arg key "$KEY" --arg at "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  --arg start "$START" --arg pr "$PR" --arg merged "$MERGED" \
  --argjson gates "${GATES:-0}" --argjson allows "${ALLOWS:-0}" --argjson answers "${ANSWERS:-0}" --argjson unblock "${UNBLOCK:-0}" \
  --argjson overrides "${OVERRIDES:-0}" --argjson takeovers "${TAKEOVER:-0}" --argjson resumed "${RESUMED:-0}" \
  --argjson blocked "${BLOCKED:-0}" --argjson runs "${RUNS:-0}" --argjson ui "${UICOST:-0}" --argjson head "$HEAD" \
  --slurpfile st "$D/state.json" '
  def h($a; $b): if $a == "" or $b == "" then null else (((($b | fromdateiso8601) - ($a | fromdateiso8601)) / 360 | round) / 10) end;
  def n: if . == "" then null else . end;
  ($st[0]) as $s |
  { key: $key, computedAt: $at,
    leadTime: { startedAt: ($start | n), prAt: ($pr | n), mergedAt: ($merged | n), hoursToPr: h($start; $pr), hoursToMerged: h($start; $merged) },
    interventions: { total: ($gates + $allows + $answers + $unblock + $overrides + $takeovers + $resumed),
                     gateDecisions: $gates, allows: $allows, answers: $answers, unblocks: $unblock, roundOverrides: $overrides,
                     takeovers: $takeovers, resumes: $resumed },
    cost: { totalUsd: (($head.usd + $ui) * 100 | round / 100), headlessUsd: ($head.usd * 100 | round / 100), headlessRuns: $head.runs,
            uiUsd: ($ui * 100 | round / 100), uiRuns: $runs },
    rounds: (($s.work // {}) | with_entries(.value = (.value.rounds // {}))),
    continuations: (($s.work // {}) | [.[] | (.continuations // 0)] | add // 0),
    blockedCount: $blocked, stage: $s.stage }' > "$D/metrics.json.tmp" && mv "$D/metrics.json.tmp" "$D/metrics.json" && echo "$D/metrics.json"

#!/usr/bin/env bash
# slipway-state.sh: the only way the skills read and write ~/.slipway/<KEY>/state.json and log.md.
#   slipway-state.sh get <KEY> [jq-filter]               print state.json (or a jq filter of it)
#   slipway-state.sh set <KEY> <jq-update> [jq options]  atomic read-modify-write, normalised and checked.
#                                                     `$now` (UTC ISO time) is always available in the update.
#   slipway-state.sh log <KEY> <stage> <text...>         append one line: <UTC time> <stage>: <text>
#   slipway-state.sh now                                 print the UTC time (the only time source for the skills)
# Writes take a per-ticket lock (mkdir), write a temp file and rename it over state.json, so two writers never lose
# each other's change and a reader never sees half a file. A change of `.stage` is also logged ("state: stage→x").
# Checked (a failing check writes nothing, exit 1): stage is one of the 9 stages, type is fix|feature (old "Bug" and
# "Story" are normalised, the Jira name moves to jiraType), blocked is null or {stage?, repo?, reason, at} (an old
# string is normalised), every gate is null or has approvedAt.
# Exit: 0 ok, 1 refused (message on stderr), 2 usage, 3 lock timeout.
set -uo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/slipway-key.sh"
SLIPWAY_DIR=${SLIPWAY_STATE_DIR:-$HOME/.slipway}
usage() { sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//' >&2; exit 2; }
CMD=${1:-}; KEY=${2:-}
if [ "$CMD" = now ]; then date -u +%Y-%m-%dT%H:%M:%SZ; exit 0; fi
[[ "$KEY" =~ $SLIPWAY_KEY_RE ]] || usage
D="$SLIPWAY_DIR/$KEY"; F="$D/state.json"; L="$D/log.md"; LOCKD="$D/.state.lock"
now() { date -u +%Y-%m-%dT%H:%M:%SZ; }
oneline() { tr '\n\r' '  ' <<<"$*" | sed 's/  */ /g; s/ $//'; }
write_log() { mkdir -p "$D"; printf '%s %s: %s\n' "$(now)" "$1" "$(oneline "${*:2}")" >> "$L"; }

JQ_DEFS='
def stages: ["intake","refine","plan","implement","review","pr","in-review","merged","blocked"];
def normalize:
  (if (.type|type) == "string" then
     (if (.type|ascii_downcase) == "bug" then (.jiraType //= .type) | .type = "fix"
      elif (.type|ascii_downcase) as $lt | (["story","task","improvement","epic"] | index($lt)) then (.jiraType //= .type) | .type = "feature"
      else . end)
   else . end)
  | (if (.blocked|type) == "string" then .blocked = {stage: (.stage // "unknown"), reason: .blocked, at: $now}
     elif (.blocked|type) == "object" then .blocked.at //= $now
     else . end);
def validate:
  (.stage as $s | if ($s != null) and ((stages | index($s)) == null) then error("invalid stage: \($s)") else . end)
  | (.type as $t | if ($t != null) and ((["fix","feature"] | index($t)) == null) then error("invalid type: \($t) (use fix or feature)") else . end)
  | (if (.blocked != null) and (((.blocked|type) != "object") or ((.blocked.reason|type) != "string")) then error("blocked must be null or an object with a reason") else . end)
  | (if ((.gates // {}) | to_entries | any(.value != null and (((.value|type) != "object") or ((.value.approvedAt|type) != "string")))) then error("every gate needs approvedAt") else . end);
'

with_lock() { # with_lock <command...>
  mkdir -p "$D" || return 3
  local i=0 m
  while ! mkdir "$LOCKD" 2>/dev/null; do
    # the holder released it between our mkdir and stat: just try again (never judge a lock we can't see)
    m=$(stat -f %m "$LOCKD" 2>/dev/null) || m=$(stat -c %Y "$LOCKD" 2>/dev/null) || continue
    if [ $(( $(date +%s) - m )) -gt 30 ]; then rmdir "$LOCKD" 2>/dev/null; continue; fi  # a crashed writer
    i=$((i + 1)); [ "$i" -gt 50 ] && { echo "slipway-state: lock timeout on $KEY" >&2; return 3; }
    sleep 0.1
  done
  "$@"; local rc=$?
  rmdir "$LOCKD" 2>/dev/null
  return $rc
}

do_set() {
  local update=$1; shift
  local old='{}' out tmp oldstage newstage
  [ -f "$F" ] && old=$(cat "$F")
  out=$(printf '%s' "$old" | jq "$@" --arg now "$(now)" "$JQ_DEFS ($update) | normalize | validate" 2>&1) \
    || { echo "slipway-state: refused: ${out#jq: error*: }" >&2; return 1; }
  tmp=$(mktemp "$D/.state.XXXXXX") || return 1
  printf '%s\n' "$out" > "$tmp" && mv "$tmp" "$F" || { rm -f "$tmp"; return 1; }
  oldstage=$(jq -r '.stage // ""' <<<"$old"); newstage=$(jq -r '.stage // ""' <<<"$out")
  [ -n "$newstage" ] && [ "$newstage" != "$oldstage" ] && write_log state "stage→$newstage"
  return 0
}

case "$CMD" in
  get) [ -f "$F" ] || { echo "slipway-state: no state for $KEY" >&2; exit 1; }
       jq -r "${3:-.}" "$F" ;;
  set) [ -n "${3:-}" ] || usage
       UPDATE=$3; shift 3
       with_lock do_set "$UPDATE" "$@"; exit $? ;;
  log) [ -n "${3:-}" ] && [ -n "${4:-}" ] || usage
       write_log "$3" "${@:4}" ;;
  *) usage ;;
esac

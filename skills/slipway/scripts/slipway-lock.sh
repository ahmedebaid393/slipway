#!/usr/bin/env bash
# slipway-lock.sh: one owner per ticket. ~/.slipway/<KEY>/run.lock = {owner, pid, startedAt, heartbeat, what}.
#   slipway-lock.sh acquire <KEY> [what]   take the lock (or confirm it is yours). Exit 1 when someone else holds it.
#   slipway-lock.sh check <KEY>            0 = yours, 1 = held by someone else, 3 = free
#   slipway-lock.sh heartbeat <KEY>        refresh the heartbeat when it is yours
#   slipway-lock.sh release <KEY>          remove the lock when it is yours
#   slipway-lock.sh status <KEY>           print the lock as JSON, plus "stale", or {} when free
# Owners: a slipway-ui run is `ui:<runId>` (slipway-ui sets SLIPWAY_LOCK_OWNER and SLIPWAY_LOCK_PID for its runs, so the run is
# re-entrant); a terminal session is `term:<pid of its claude or cursor process>`. A lock is stale when its pid is
# dead or its heartbeat is older than 30 minutes (SLIPWAY_LOCK_STALE_S); a stale lock may be taken over by anyone.
# Only the user can take a live lock away from its owner (Take over in slipway-ui, which deletes the file).
set -uo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/slipway-key.sh"
SLIPWAY_DIR=${SLIPWAY_STATE_DIR:-$HOME/.slipway}
STALE_S=${SLIPWAY_LOCK_STALE_S:-1800}
CMD=${1:-}; KEY=${2:-}; WHAT=${3:-/slipway $KEY}
[[ "$KEY" =~ $SLIPWAY_KEY_RE ]] || { sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//' >&2; exit 2; }
D="$SLIPWAY_DIR/$KEY"; LOCK="$D/run.lock"
now() { date -u +%Y-%m-%dT%H:%M:%SZ; }

# The caller: SLIPWAY_LOCK_OWNER, else the claude / cursor process this script runs under (its pid is stable across
# tool calls, the shell's is not).
caller() {
  if [ -n "${SLIPWAY_LOCK_OWNER:-}" ]; then echo "$SLIPWAY_LOCK_OWNER"; return; fi
  local p=$$ i=0 args
  while [ "$p" -gt 1 ] && [ "$i" -lt 25 ]; do
    args=$(ps -o args= -p "$p" 2>/dev/null) || break
    if [[ "$args" =~ (^|/)claude([[:space:]]|$)|@anthropic-ai/claude-code|(^|/)(cursor-agent|agent)([[:space:]]|$) ]]; then echo "term:$p"; return; fi
    p=$(ps -o ppid= -p "$p" 2>/dev/null | tr -d ' '); i=$((i + 1))
  done
  echo "term:$PPID"
}
descends_from() { # descends_from <pid>: is that pid an ancestor of this script? (a headless agent a run started)
  local p=$$ i=0
  while [ "$p" -gt 1 ] && [ "$i" -lt 40 ]; do
    [ "$p" = "$1" ] && return 0
    p=$(ps -o ppid= -p "$p" 2>/dev/null | tr -d ' '); [ -z "$p" ] && return 1; i=$((i + 1))
  done
  return 1
}
mine() { # the lock file belongs to the caller: same owner, or its process is an ancestor of ours
  local me=$1 owner pid
  owner=$(jq -r .owner "$LOCK" 2>/dev/null); pid=$(jq -r '.pid // 0' "$LOCK" 2>/dev/null)
  [ "$owner" = "$me" ] && return 0
  [ "$pid" != 0 ] && [ "$pid" != null ] && descends_from "$pid"
}
pid_of() { case "$1" in term:*) echo "${1#term:}" ;; *) echo "${SLIPWAY_LOCK_PID:-$PPID}" ;; esac; }

is_stale() { # is_stale: the lock file is stale (dead pid or old heartbeat)
  local pid hb age
  pid=$(jq -r '.pid // 0' "$LOCK" 2>/dev/null); hb=$(jq -r '(.heartbeat // "") | try fromdateiso8601 catch 0' "$LOCK" 2>/dev/null)
  [ -z "$pid" ] || [ "$pid" = 0 ] || [ "$pid" = null ] && return 0
  kill -0 "$pid" 2>/dev/null || return 0
  age=$(( $(date +%s) - ${hb:-0} ))
  [ "$age" -gt "$STALE_S" ]
}

new_lock() { # new_lock <owner>: create exclusively (fails when the file exists)
  local o=$1
  mkdir -p "$D"
  ( set -C; jq -n --arg o "$o" --argjson pid "$(pid_of "$o")" --arg now "$(now)" --arg what "$WHAT" \
      '{owner: $o, pid: $pid, startedAt: $now, heartbeat: $now, what: $what}' > "$LOCK" ) 2>/dev/null
}
beat() { # refresh the heartbeat (atomic)
  local tmp; tmp=$(mktemp "$D/.lock.XXXXXX") || return 1
  jq --arg now "$(now)" '.heartbeat = $now' "$LOCK" > "$tmp" 2>/dev/null && mv "$tmp" "$LOCK" || rm -f "$tmp"
}
held_msg() { jq -r '"\(.owner) since \(.startedAt) (\(.what))"' "$LOCK" 2>/dev/null; }

case "$CMD" in
  acquire)
    me=$(caller)
    if [ -f "$LOCK" ]; then
      if mine "$me"; then beat; echo "lock: $KEY is yours ($(jq -r .owner "$LOCK"))"; exit 0; fi
      if ! is_stale; then echo "lock: $KEY is held by $(held_msg). Do not touch it: tell the user. They can press Take over in slipway-ui." >&2; exit 1; fi
      rm -f "$LOCK"
    fi
    if new_lock "$me"; then echo "lock: $KEY taken by $me"; exit 0; fi
    echo "lock: $KEY was taken by someone else just now" >&2; exit 1 ;;
  check)
    [ -f "$LOCK" ] || exit 3
    is_stale && exit 3
    mine "$(caller)" && exit 0
    echo "lock: $KEY is held by $(held_msg)" >&2; exit 1 ;;
  heartbeat) [ -f "$LOCK" ] && mine "$(caller)" && beat; exit 0 ;;
  release)
    [ -f "$LOCK" ] || exit 0
    case "${SLIPWAY_LOCK_OWNER:-}" in ui:*) echo "lock: slipway-ui releases the lock of its own runs"; exit 0 ;; esac
    if mine "$(caller)" || is_stale; then rm -f "$LOCK"; echo "lock: $KEY released"; exit 0; fi
    echo "lock: $KEY is held by $(held_msg), not released" >&2; exit 1 ;;
  status)
    [ -f "$LOCK" ] || { echo '{}'; exit 0; }
    if is_stale; then jq -c '. + {stale: true}' "$LOCK"; else jq -c '. + {stale: false}' "$LOCK"; fi ;;
  *) sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//' >&2; exit 2 ;;
esac

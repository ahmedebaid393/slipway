#!/usr/bin/env bash
# slipway-result.sh <KEY> <plan|fixes> <repo> path|clear
#   path   print ~/.slipway/<KEY>/result-<mode>-<repo>.json
#   clear  remove it (a stale result from an earlier run must never be mistaken for this run's)
set -uo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/slipway-key.sh"
KEY=${1:-}; MODE=${2:-}; REPO=${3:-}; CMD=${4:-}
[[ "$KEY" =~ $SLIPWAY_KEY_RE && "$MODE" =~ ^(plan|fixes)$ && "$REPO" =~ ^[a-z0-9][a-z0-9._-]{0,39}$ ]] || { sed -n '2,4p' "$0" >&2; exit 2; }
F="$HOME/.slipway/$KEY/result-$MODE-$REPO.json"
case "$CMD" in path) echo "$F" ;; clear) rm -f "$F" ;; *) sed -n '2,4p' "$0" >&2; exit 2 ;; esac

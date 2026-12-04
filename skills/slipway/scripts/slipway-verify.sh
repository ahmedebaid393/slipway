#!/usr/bin/env bash
# slipway-verify: run the repo's checks (its profile, repos[].profile in ~/.claude/slipway.json), locally.
#   slipway-verify.sh [--changed] [--offline] [--unsandboxed] [DIR]
#   --changed     fast inner loop: the profile's changed_steps on files changed vs origin/<merge target>
#   --offline     the profile's OFFLINE_STEPS instead of FULL_STEPS, when it has them
#   --unsandboxed run only the profile's UNSANDBOXED_STEPS (suites that can't run in the sandbox); refuses inside it
# Output: one line per step (PASS/FAIL/WARN + seconds), then a short tail of each failing log.
# Exit 0 = all hard steps passed. Logs: ~/.slipway/logs/verify-<repo>-<timestamp>/
# A profile is a bash file that sets FULL_STEPS=("name|command|hard|soft" ...) and may set CHANGED_GLOB +
# changed_steps() (fills CHANGED_STEPS from $CHANGED), OFFLINE_STEPS, UNSANDBOXED_STEPS, SANDBOX_SKIP_FIND,
# NOT_CHECKED, prepare() (runs before the steps) and setup() (worktree.sh runs it in a fresh worktree).
set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

MODE=full; OFFLINE=0; DIR=.; UNSANDBOXED=0
for a in "$@"; do
  case "$a" in
    --changed) MODE=changed ;;
    --offline) OFFLINE=1 ;;
    --unsandboxed) UNSANDBOXED=1 ;;
    -h|--help) sed -n 2,9p "$0"; exit 0 ;;
    *) DIR="$a" ;;
  esac
done
cd "$DIR" || { echo "slipway-verify: no such dir $DIR"; exit 2; }
ROOT=$(git rev-parse --show-toplevel 2>/dev/null) || { echo "slipway-verify: not a git repo"; exit 2; }
cd "$ROOT"

. "$SCRIPT_DIR/slipway-config.sh"
# the repo: a worktree <worktrees>/<repo>/<KEY>, or one of your checkouts
REPO=$(slipway_repo_of_worktree "$ROOT")
if [ -z "$REPO" ]; then
  for r in $(slipway_repo_names); do [ "$(cd "$(slipway_repo_path "$r")" 2>/dev/null && pwd -P)" = "$(pwd -P)" ] && REPO=$r; done
fi
[ -n "$REPO" ] || { echo "slipway-verify: $ROOT is not a repo (or its worktree) from repos in ~/.claude/slipway.json"; exit 2; }
PROFILE=$(slipway_repo_profile "$REPO")
[ -n "$PROFILE" ] && [ -f "$PROFILE" ] || { echo "slipway-verify: no profile for $REPO: set repos[].profile in ~/.claude/slipway.json (see profiles/example-node.sh)"; exit 2; }
NOT_CHECKED="anything your profile doesn't run"
# shellcheck source=/dev/null
source "$PROFILE"
[ "${#FULL_STEPS[@]}" -gt 0 ] || { echo "slipway-verify: $PROFILE sets no FULL_STEPS"; exit 2; }
BASE=$SLIPWAY_MERGE_TARGET

export CI=true
LOG_DIR="$HOME/.slipway/logs/verify-$REPO-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$LOG_DIR"

if [ "$UNSANDBOXED" = 1 ]; then
  [ -z "${SLIPWAY_SANDBOXED:-}" ] || { echo "slipway-verify: --unsandboxed must run outside the sandbox (the coordinator, not the implementer)"; exit 2; }
  [ "${#UNSANDBOXED_STEPS[@]}" -gt 0 ] 2>/dev/null || { echo "slipway-verify: $REPO has no suites that need --unsandboxed"; exit 0; }
  STEPS=("${UNSANDBOXED_STEPS[@]}")
elif [ "$MODE" = changed ] && declare -F changed_steps >/dev/null; then
  git fetch -q origin "$BASE" 2>/dev/null || true
  CHANGED=$( { git diff --name-only --diff-filter=ACMR "origin/$BASE...HEAD"; git diff --name-only --diff-filter=ACMR HEAD; git ls-files --others --exclude-standard; } \
             | sort -u | grep -E "${CHANGED_GLOB:-.}" | while read -r f; do [ -f "$f" ] && printf '%s ' "$f"; done)
  if [ -z "${CHANGED// /}" ]; then echo "slipway-verify: no changed source files vs origin/$BASE"; exit 0; fi
  changed_steps
  STEPS=("${CHANGED_STEPS[@]}")
else
  STEPS=("${FULL_STEPS[@]}")
  if [ "$OFFLINE" = 1 ] && [ -n "${OFFLINE_STEPS+x}" ]; then STEPS=("${OFFLINE_STEPS[@]}"); fi
fi

if declare -F prepare >/dev/null; then prepare >"$LOG_DIR/prepare.log" 2>&1 || { echo "FAIL prepare (see $LOG_DIR/prepare.log)"; exit 1; }; fi

echo "slipway-verify · $REPO · $MODE · $(git rev-parse --abbrev-ref HEAD)@$(git rev-parse --short HEAD)"
hard_fail=0; failed_logs=()
for s in "${STEPS[@]}"; do
  IFS='|' read -r name cmd mode <<<"$s"
  log="$LOG_DIR/$(echo "$name" | tr ' /' '__').log"
  start=$(date +%s)
  if bash -c "$cmd" >"$log" 2>&1; then status=PASS
  elif [ "$mode" = soft ]; then status=WARN
  else status=FAIL; hard_fail=1; failed_logs+=("$name|$log")
  fi
  printf '%-4s %-24s %4ss\n' "$status" "$name" "$(( $(date +%s) - start ))"
done

for f in "${failed_logs[@]+"${failed_logs[@]}"}"; do
  IFS='|' read -r name log <<<"$f"
  echo; echo "── $name: last 25 lines ($log)"
  tail -n 25 "$log"
done
if [ -n "${SLIPWAY_SANDBOXED:-}" ] && [ -n "${SANDBOX_SKIP_FIND:-}" ]; then
  skipped=$(git ls-files "**/$SANDBOX_SKIP_FIND" | tr '\n' ' ')
  [ -n "${skipped// /}" ] && echo "SANDBOX_SKIP  not run inside the sandbox (no local port): ${skipped}. The coordinator runs them with: slipway-verify.sh --unsandboxed. Not a failure."
fi
echo; echo "Not checked: $NOT_CHECKED"
echo "Logs: $LOG_DIR"
exit $hard_fail

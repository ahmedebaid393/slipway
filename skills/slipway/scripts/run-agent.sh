#!/usr/bin/env bash
# run-agent.sh <worktree> <PROJ-MAIN> <role> <model> <task-file> [max-turns]
# Runs a headless agent INSIDE the worktree, sandboxed, with the role prompt, on the ticket's runtime (slipway_runtime):
# Claude Code (`claude -p`, bash sandbox from worktree-sandbox.json) or Cursor (`agent -p --sandbox enabled`, never
# --force, sandbox from <worktree>/.cursor/sandbox.json). <model> is a tier (reason|code|fast), an old name
# (opus|sonnet|haiku) or a model id; slipway_resolve_model maps it for the runtime.
# Result JSON: ~/.slipway/<MAIN>/<role>-<repo>-<ts>.json, the same fields on both runtimes plus runtime and model
# (Cursor reports no cost or turns: null); prints its path. On Cursor also the transcript
# ~/.slipway/<MAIN>/transcripts/<the same name>.ndjson. Exit code = the agent's.
set -uo pipefail
WT=$1; MAIN=$2; ROLE=$3; MODEL=$4; TASK=$5; TURNS=${6:-80}
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
[ -f "$HOME/.slipway/STOP" ] && { echo "run-agent: kill switch present" >&2; exit 9; }
. "$HERE/scripts/slipway-config.sh"
case "$WT" in "$SLIPWAY_WORKTREES/"*) ;; *) echo "run-agent: refusing to run outside $SLIPWAY_WORKTREES: $WT" >&2; exit 2 ;; esac
# A fix run (the task file starts with `mode: fixes`) is a round, counted here in code: SLIPWAY_ROUND_KIND names the kind
# (review | fixReview | ci | conflict). Over the limit (3 per kind, plus what the user allowed in slipway-ui) it exits 7 and
# nothing starts. The skills pass the kind; they never count rounds themselves.
# A continuation after a turn limit (`continuation: yes` in the task file) is the same round, not a new one.
if grep -qiE '^mode: *fixes' "$TASK" 2>/dev/null && ! grep -qiE '^continuation: *yes' "$TASK" 2>/dev/null; then
  KIND=${SLIPWAY_ROUND_KIND:-}
  [[ "$KIND" =~ ^(review|fixReview|ci|conflict)$ ]] || { echo "run-agent: a fixes run needs SLIPWAY_ROUND_KIND=review|fixReview|ci|conflict" >&2; exit 2; }
  ROUND_REPO=$(slipway_repo_of_worktree "$WT")
  [ -n "$ROUND_REPO" ] || { echo "run-agent: $WT is not <worktrees>/<repo>/<KEY> for a repo in slipway.json" >&2; exit 2; }
  "$HERE/scripts/slipway-rounds.sh" "$MAIN" "$ROUND_REPO" "$KIND" take || exit 7
fi
# tells slipway-verify.sh it runs in the sandbox (suites that bind a local port can't run there)
export SLIPWAY_SANDBOXED=1
RT=$(slipway_runtime "$MAIN")
RESOLVED=$(slipway_resolve_model "$MODEL" "$RT" "$MAIN")
EFFORT=$(slipway_resolve_effort "$MODEL")
OUT="$HOME/.slipway/$MAIN/$ROLE-$(basename "$(dirname "$WT")")-$(date +%Y%m%d-%H%M%S).json"
cd "$WT" || exit 2
# The sandbox must never empty or delete a worktree's .env* files (a sandboxed run can mask them to 0 bytes). Keep
# copies; afterwards put back any file that is now empty or gone. A non-empty change is a real edit (for example
# .env.dist in the plan) and stays.
ENVBAK=$(mktemp -d)
trap 'rm -rf "$ENVBAK"; rm -f "${SANDBOX:-}"' EXIT
while IFS= read -r f; do
  rel=${f#"$WT"/}
  mkdir -p "$ENVBAK/$(dirname "$rel")" && cp -p "$f" "$ENVBAK/$rel"
done < <(find "$WT" -maxdepth 3 -name '.env*' -type f -not -path '*/node_modules/*' 2>/dev/null)
if [ "$RT" = cursor ]; then
  slipway_cursor_sandbox "$WT" || { echo "run-agent: cannot write the Cursor sandbox file" >&2; exit 2; }
  PROMPT="$(cat "$HERE/prompts/$ROLE.md")

---

Runtime: Cursor ($RESOLVED). Commits get Cursor's own trailer: add no Co-Authored-By line.

$(cat "$TASK")"
  # the stream, each line stamped, is the transcript slipway-ui shows; its last result line is the result JSON
  TR="$HOME/.slipway/$MAIN/transcripts/$(basename "${OUT%.json}").ndjson"
  mkdir -p "$(dirname "$TR")"
  timeout 3600 agent -p "$PROMPT" \
    --model "$RESOLVED" --sandbox enabled --trust \
    --workspace "$WT" --add-dir "$HOME/.slipway/$MAIN" \
    --output-format stream-json < /dev/null 2>"$OUT.stderr" | jq -c --unbuffered '. + {timestamp: (now | todate)}' > "$TR"
  rc=${PIPESTATUS[0]}
  jq -c 'select(.type == "result")' "$TR" | tail -1 > "$OUT"
else
  SANDBOX=$(slipway_sandbox_settings "$MAIN") || { echo "run-agent: cannot render the sandbox settings" >&2; exit 2; }
  timeout 3600 claude -p "$(cat "$TASK")" \
    --model "$RESOLVED" ${EFFORT:+--effort "$EFFORT"} --max-turns "$TURNS" \
    --permission-mode acceptEdits \
    --settings "$SANDBOX" \
    --add-dir "$HOME/.slipway/$MAIN" \
    --append-system-prompt "$(cat "$HERE/prompts/$ROLE.md")" \
    --output-format json < /dev/null > "$OUT" 2>"$OUT.stderr"
  rc=$?
fi
slipway_normalize_result "$OUT" "$RT" "$RESOLVED"
# put back .env* files the run emptied or deleted, and say so in the result
RESTORED=""
while IFS= read -r b; do
  rel=${b#"$ENVBAK"/}
  if [ -s "$b" ] && [ ! -s "$WT/$rel" ]; then cp -p "$b" "$WT/$rel" && RESTORED="$RESTORED$rel"$'\n'; fi
done < <(find "$ENVBAK" -type f 2>/dev/null)
rm -rf "$ENVBAK"
if [ -n "$RESTORED" ]; then
  echo "run-agent: restored .env files the run had emptied: $(printf '%s' "$RESTORED" | tr '\n' ' ')" >&2
  tmp=$(mktemp) && jq --argjson l "$(printf '%s' "$RESTORED" | jq -Rn '[inputs | select(length > 0)]')" 'select(type == "object") | .envRestored = $l' "$OUT" > "$tmp" 2>/dev/null && mv "$tmp" "$OUT"
fi
echo "$OUT"
exit $rc

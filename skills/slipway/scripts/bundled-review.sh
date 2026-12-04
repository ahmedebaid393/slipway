#!/usr/bin/env bash
# bundled-review.sh <worktree> <PROJ-MAIN> <code-review|security-review> [effort]
# Runs a headless, READ-ONLY review inside the ticket worktree on the ticket's runtime (slipway_runtime), with the
# reason-tier model:
# - Claude Code: its bundled /code-review (at [effort] depth) or /security-review, in the same bash sandbox as the
#   implementer. It reads AGENTS.md through CLAUDE.md.
# - Cursor: prompts/<kind>.md over the diff file, in read-only plan mode (no bundled reviews there).
# Result JSON: ~/.slipway/<MAIN>/<kind>-<repo>-<ts>.json (its .result holds the findings text, .runtime and .model name the
# reviewer); prints its path.
set -uo pipefail
WT=$1; MAIN=$2; KIND=$3; EFFORT=${4:-high}
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
[ -f "$HOME/.slipway/STOP" ] && { echo "bundled-review: kill switch present" >&2; exit 9; }
. "$HERE/scripts/slipway-config.sh"
case "$WT" in "$SLIPWAY_WORKTREES/"*) ;; *) echo "bundled-review: refusing to run outside $SLIPWAY_WORKTREES: $WT" >&2; exit 2 ;; esac
case "$KIND" in
  code-review)     PROMPT="/code-review $EFFORT origin/$SLIPWAY_MERGE_TARGET...HEAD" ;;
  security-review) PROMPT="/security-review" ;;
  *) echo "bundled-review: kind must be code-review or security-review" >&2; exit 2 ;;
esac
case "$EFFORT" in low|medium|high|xhigh|max) ;; *) echo "bundled-review: bad effort $EFFORT" >&2; exit 2 ;; esac
RT=$(slipway_runtime "$MAIN")
MODEL=$(slipway_resolve_model reason "$RT" "$MAIN")
mkdir -p "$HOME/.slipway/$MAIN"
STAMP="$(basename "$(dirname "$WT")")-$(date +%Y%m%d-%H%M%S)"
OUT="$HOME/.slipway/$MAIN/$KIND-$STAMP.json"
cd "$WT" || exit 2
git fetch -q origin "$SLIPWAY_MERGE_TARGET" || { echo "bundled-review: git fetch failed" >&2; exit 3; }
if [ "$RT" = cursor ]; then
  slipway_cursor_sandbox "$WT" || { echo "bundled-review: cannot write the Cursor sandbox file" >&2; exit 2; }
  DIFF="$HOME/.slipway/$MAIN/$KIND-$STAMP.patch"
  git diff "origin/$SLIPWAY_MERGE_TARGET...HEAD" -- . ':(exclude)intents/' > "$DIFF" || { echo "bundled-review: git diff failed" >&2; exit 3; }
  TASK="$(cat "$HERE/prompts/$KIND.md")

---

Diff: $DIFF
Security guidance: $(cd -P "$HERE/../.." && pwd)/security/claude-security-guidance.md"
  # Read-only: plan mode has no edit tools; the prompt asks for a report only.
  # the stream, each line stamped, is the transcript slipway-ui shows; its last result line is the result JSON
  TR="$HOME/.slipway/$MAIN/transcripts/$KIND-$STAMP.ndjson"
  mkdir -p "$(dirname "$TR")"
  timeout 2400 agent -p "$TASK" \
    --model "$MODEL" --mode plan --sandbox enabled --trust \
    --workspace "$WT" --add-dir "$HOME/.slipway/$MAIN" \
    --output-format stream-json < /dev/null 2>"$OUT.stderr" | jq -c --unbuffered '. + {timestamp: (now | todate)}' > "$TR"
  rc=${PIPESTATUS[0]}
  jq -c 'select(.type == "result")' "$TR" | tail -1 > "$OUT"
else
  SANDBOX=$(slipway_sandbox_settings "$MAIN") || { echo "bundled-review: cannot render the sandbox settings" >&2; exit 2; }
  trap 'rm -f "$SANDBOX"' EXIT
  # Read-only: no edit tools; the review's instructions ask for a report only (no --fix, no --comment).
  timeout 2400 claude -p "$PROMPT" \
    --model "$MODEL" --effort "$(slipway_resolve_effort reason)" --max-turns 120 \
    --permission-mode default \
    --disallowedTools "Edit,Write,NotebookEdit" \
    --settings "$SANDBOX" \
    --output-format json < /dev/null > "$OUT" 2>"$OUT.stderr"
  rc=$?
fi
slipway_normalize_result "$OUT" "$RT" "$MODEL"
echo "$OUT"
exit $rc

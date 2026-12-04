#!/usr/bin/env bash
# slipway-typecheck.sh <type-check command...>
# Runs the command (vue-tsc / tsc) and fails only for errors in files THIS branch changed (vs origin/<merge target>,
# plus the working tree). Errors in files the branch never touched are pre-existing: they are counted and listed in
# the log, not failed (otherwise old errors elsewhere block a ticket that never touched those files).
# Output lines look like `src/a/b.vue(12,3): error TS2322: ...` (or `src/a/b.ts:12:3 - error ...`).
# Exit 0: no error in a changed file. 1: at least one. The command's own exit code is used when it fails without any
# parsable error line (a crash is never a pass).
set -uo pipefail
[ $# -gt 0 ] || { sed -n '2,3p' "$0" >&2; exit 2; }
OUT=$(mktemp); trap 'rm -f "$OUT"' EXIT
"$@" >"$OUT" 2>&1; rc=$?
cat "$OUT"
[ "$rc" -eq 0 ] && exit 0
. "$(dirname "${BASH_SOURCE[0]}")/slipway-config.sh"
{ git diff --name-only "origin/$SLIPWAY_MERGE_TARGET...HEAD"; git diff --name-only HEAD; git ls-files --others --exclude-standard; } 2>/dev/null | sort -u > "$OUT.changed"
trap 'rm -f "$OUT" "$OUT.changed"' EXIT
# file of every error line
grep -E 'error TS[0-9]+' "$OUT" | sed -E 's/^([^(: ]+)[(:].*/\1/' | sort > "$OUT.files"
trap 'rm -f "$OUT" "$OUT.changed" "$OUT.files"' EXIT
total=$(wc -l < "$OUT.files" | tr -d ' ')
if [ "$total" -eq 0 ]; then echo "slipway-typecheck: the command failed (exit $rc) without any TS error line" >&2; exit "$rc"; fi
mine=$(sort "$OUT.files" | grep -Fxf "$OUT.changed" | wc -l | tr -d ' ')
other=$((total - mine))
echo "slipway-typecheck: $total error(s): $mine in files this branch changed, $other pre-existing in $(sort -u "$OUT.files" | grep -Fxvf "$OUT.changed" | wc -l | tr -d ' ') untouched file(s) (not checked)" >&2
[ "$mine" -eq 0 ] && exit 0
exit 1

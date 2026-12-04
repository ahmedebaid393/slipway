#!/usr/bin/env bash
# slipway-verify / slipway-typecheck / slipway-metrics tests: bash ~/.claude/skills/slipway/tests/verify-test.sh  (must end failed=0)
# Everything runs in a temporary HOME with throwaway git repos; it never touches your ~/.slipway or the real repos.
set -uo pipefail
S="$(cd "$(dirname "${BASH_SOURCE[0]}")/../scripts" && pwd)"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
export HOME="$T"
unset SLIPWAY_SANDBOXED
pass=0; fail=0
is() { if [ "$1" = "$2" ]; then pass=$((pass + 1)); else fail=$((fail + 1)); echo "FAIL: $3 (want '$1', got '$2')"; fi; }
rc() { "$@" >/dev/null 2>&1; echo $?; }
mkdir -p "$T/.claude"

echo "# slipway-typecheck.sh"
R="$T/fe"; mkdir -p "$R/src"; git -C "$R" init -q -b main; git -C "$R" config user.email a@b.c; git -C "$R" config user.name t
echo 'a' > "$R/src/old.ts"; echo 'b' > "$R/src/mine.ts"; git -C "$R" add -A; git -C "$R" commit -qm init
git -C "$R" update-ref refs/remotes/origin/main HEAD
echo 'changed' > "$R/src/mine.ts"
printf 'echo "src/old.ts(1,1): error TS2322: x"; echo "src/old.ts(2,1): error TS2322: y"; exit 2\n' > "$T/tc-other.sh"
printf 'echo "src/old.ts(1,1): error TS2322: x"; echo "src/mine.ts(3,4): error TS2339: z"; exit 2\n' > "$T/tc-mine.sh"
printf 'echo "vue-tsc: out of memory"; exit 137\n' > "$T/tc-crash.sh"
printf 'echo fine\n' > "$T/tc-ok.sh"
is 0   "$(cd "$R" && rc bash "$S/slipway-typecheck.sh" bash "$T/tc-other.sh")" "errors only in untouched files pass"
is 1   "$(cd "$R" && rc bash "$S/slipway-typecheck.sh" bash "$T/tc-mine.sh")" "an error in a changed file fails"
is 137 "$(cd "$R" && rc bash "$S/slipway-typecheck.sh" bash "$T/tc-crash.sh")" "a crash without an error line is never a pass"
is 0   "$(cd "$R" && rc bash "$S/slipway-typecheck.sh" bash "$T/tc-ok.sh")" "a clean run passes"
msg=$(cd "$R" && bash "$S/slipway-typecheck.sh" bash "$T/tc-other.sh" 2>&1 >/dev/null)
echo "$msg" | grep -q '2 error(s): 0 in files this branch changed, 2 pre-existing in 1 untouched file'; is 0 $? "and it says how many it left unchecked"

echo "# slipway-verify.sh: the repo's profile and sandbox handling"
BE="$T/be"; mkdir -p "$BE/test"
git -C "$BE" init -q -b main; git -C "$BE" config user.email a@b.c; git -C "$BE" config user.name t
touch "$BE/test/server.http.test.ts" "$BE/test/a.test.ts"
git -C "$BE" add -A; git -C "$BE" commit -qm init
# a profile whose steps record how they ran
cat > "$T/api.sh" <<'EOP'
FULL_STEPS=("test|echo \"test sandboxed=${SLIPWAY_SANDBOXED:-no}\" >> \"$HOME/calls\"|hard" "lint|false|soft")
UNSANDBOXED_STEPS=("http suites|echo http >> \"$HOME/calls\"|hard")
SANDBOX_SKIP_FIND='*.http.test.ts'
NOT_CHECKED="e2e"
EOP
is 2 "$(rc bash "$S/slipway-verify.sh" "$BE")" "a repo that isn't in slipway.json is refused"
printf '{"repos":[{"name":"api","path":"%s"}]}\n' "$BE" > "$T/.claude/slipway.json"
out=$(bash "$S/slipway-verify.sh" "$BE" 2>&1); echo "$out" | grep -q 'no profile for api'; is 0 $? "a repo without a profile says how to add one"
printf '{"repos":[{"name":"api","path":"%s","profile":"%s"}]}\n' "$BE" "$T/api.sh" > "$T/.claude/slipway.json"
out=$(SLIPWAY_SANDBOXED=1 bash "$S/slipway-verify.sh" "$BE" 2>&1); got=$?
is 0 "$got" "inside the sandbox the full run passes (a soft failure is a WARN)"
echo "$out" | grep -q '^WARN lint'; is 0 $? "the soft step is reported as WARN"
echo "$out" | grep -q 'SANDBOX_SKIP .*server.http.test.ts'; is 0 $? "and the skipped http suite is named"
grep -q "test sandboxed=1" "$T/calls"; is 0 $? "the profile's steps ran"
rm -f "$T/calls"
out=$(bash "$S/slipway-verify.sh" "$BE" 2>&1)
echo "$out" | grep -q SANDBOX_SKIP; is 1 $? "outside the sandbox nothing is skipped"
rm -f "$T/calls"
bash "$S/slipway-verify.sh" --unsandboxed "$BE" >/dev/null 2>&1; is 0 $? "--unsandboxed runs outside the sandbox"
is http "$(cat "$T/calls")" "and runs only the unsandboxed steps"
is 2 "$(SLIPWAY_SANDBOXED=1 rc bash "$S/slipway-verify.sh" --unsandboxed "$BE")" "--unsandboxed refuses inside the sandbox"
rm -f "$T/.claude/slipway.json"

echo "# slipway-metrics.sh on the shape of real logs"
mkdir -p "$T/.slipway/PROJ-9001"
cat > "$T/.slipway/PROJ-9001/state.json" <<'EOS'
{"stage":"in-review","type":"fix","work":{"api":{"rounds":{"review":2,"fixReview":1},"continuations":1}}}
EOS
cat > "$T/.slipway/PROJ-9001/log.md" <<'EOS'
2026-12-01T08:00:00Z intake: context written
2026-12-01T08:10:00Z slipway-ui: Gate 1 (intent) approved by me; refined v1
- 2026-12-01T09:00:00Z implement: legacy-format line
2026-12-01T09:05:00Z slipway-ui: allowed Shell in slipway-ui
2026-12-01T09:06:00Z slipway-ui: allowed Write from now on in slipway-ui
2026-12-01T09:07:00Z slipway-ui: answered a question
2026-12-01T10:00:00Z slipway-ui: run done: /slipway PROJ-9001 ($1.50)
2026-12-01T11:00:00Z state: stage→blocked
2026-12-01T11:30:00Z slipway-ui: unblocked in slipway-ui
2026-12-01T14:00:00Z state: stage→in-review
EOS
printf '{"result":"x","total_cost_usd":2.25}' > "$T/.slipway/PROJ-9001/implementer-api-1.json"
printf '{"result":"x","total_cost_usd":0.75}' > "$T/.slipway/PROJ-9001/code-review-api-1.json"
printf '{"gates":{}}' > "$T/.slipway/PROJ-9001/approvals.json"
"$S/slipway-metrics.sh" PROJ-9001 >/dev/null; M="$T/.slipway/PROJ-9001/metrics.json"
is 6 "$(jq -r '.leadTime.hoursToPr' "$M")" "lead time: first line to in-review is 6 h"
is 5 "$(jq -r '.interventions.total' "$M")" "step-ins: 1 gate + 2 allows + 1 answer + 1 unblock"
is 4.5 "$(jq -r '.cost.totalUsd' "$M")" "cost: headless 3.00 + coordinator 1.50"
is 2 "$(jq -r '.cost.headlessRuns' "$M")" "two headless result files counted, approvals.json ignored"
is 1 "$(jq -r '.blockedCount' "$M")" "one block"
is 1 "$(jq -r '.continuations' "$M")" "one continuation"
is 2 "$(jq -r '.rounds.api.review' "$M")" "rounds per kind are copied"
is 2 "$(rc "$S/slipway-metrics.sh" ../x)" "a bad key is a usage error"
is 1 "$(rc "$S/slipway-metrics.sh" PROJ-9999)" "an unknown ticket is refused"

echo "passed=$pass failed=$fail"
[ "$fail" -eq 0 ]

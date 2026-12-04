#!/usr/bin/env bash
# State, lock and round tests: bash ~/.claude/skills/slipway/tests/state-test.sh   (must end with failed=0)
# Everything runs in a temporary HOME; it never touches your ~/.slipway.
set -uo pipefail
S="$(cd "$(dirname "${BASH_SOURCE[0]}")/../scripts" && pwd)"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
export HOME="$T"
unset SLIPWAY_STATE_DIR SLIPWAY_LOCK_OWNER SLIPWAY_LOCK_PID SLIPWAY_RUNTIME SLIPWAY_ROUND_KIND
mkdir -p "$T/.claude" "$T/repos/api" "$T/repos/web" "$T/wt/api/PROJ-5" "$T/wt/web/PROJ-5"
printf '{"repos":{"api":"%s","web":"%s"},"worktrees":"%s"}\n' "$T/repos/api" "$T/repos/web" "$T/wt" > "$T/.claude/slipway.json"
pass=0; fail=0
is() { if [ "$1" = "$2" ]; then pass=$((pass + 1)); else fail=$((fail + 1)); echo "FAIL: $3 (want '$1', got '$2')"; fi; }
rc() { "$@" >/dev/null 2>&1; echo $?; }
ST="$S/slipway-state.sh"; LK="$S/slipway-lock.sh"; RD="$S/slipway-rounds.sh"

echo "# slipway-state.sh"
is 0 "$(rc "$ST" set PROJ-1 '.stage="intake" | .type="Bug" | .blocked="waiting on X"')" "set creates the file"
is "fix"    "$("$ST" get PROJ-1 .type)" "Bug is normalised to fix"
is "Bug"    "$("$ST" get PROJ-1 .jiraType)" "the Jira name is kept"
is "waiting on X" "$("$ST" get PROJ-1 .blocked.reason)" "a blocked string becomes an object"
is "intake" "$("$ST" get PROJ-1 .blocked.stage)" "with the stage it was in"
is 1 "$(rc "$ST" set PROJ-1 '.stage="nonsense"')" "an unknown stage is refused"
is 1 "$(rc "$ST" set PROJ-1 '.type="weird"')" "an unknown type is refused"
is 1 "$(rc "$ST" set PROJ-1 '.gates.plan={"by":"x"}')" "a gate without approvedAt is refused"
is 1 "$(rc "$ST" set PROJ-1 '.blocked={"stage":"plan"}')" "blocked without a reason is refused"
is "intake" "$("$ST" get PROJ-1 .stage)" "a refused write changes nothing"
is 0 "$(rc "$ST" set PROJ-1 '.stage="plan" | .blocked=null | .x=$v' --arg v hi)" "extra jq arguments work"
is "hi" "$("$ST" get PROJ-1 .x)" "and reach the update"
grep -q 'state: stage→plan$' "$T/.slipway/PROJ-1/log.md"; is 0 $? "a stage change logs itself"
"$ST" log PROJ-1 plan "created
two lines"
tail -1 "$T/.slipway/PROJ-1/log.md" | grep -qE '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}Z plan: created two lines$'; is 0 $? "log: UTC time, stage, one line"
is 2 "$(rc "$ST" get ../x .stage)" "a bad key is a usage error"
"$ST" set PROJ-2 '.n=0' >/dev/null
for _ in $(seq 30); do "$ST" set PROJ-2 '.n += 1' >/dev/null & done; wait
is 30 "$("$ST" get PROJ-2 .n)" "30 parallel writers lose nothing"
ls "$T/.slipway/PROJ-2" | grep -q '^\.state\.' ; is 1 $? "no temp file or lock is left behind"

echo "# slipway-lock.sh"
# a terminal session is `term:<pid of its claude process>`: here a background process stands in for it
sleep 600 & HOLDER=$!; disown "$HOLDER" 2>/dev/null
trap 'kill "$HOLDER" 2>/dev/null; rm -rf "$T"' EXIT
ME="term:$HOLDER"
is 0 "$(SLIPWAY_LOCK_OWNER=$ME rc "$LK" acquire PROJ-3 test)" "acquire a free ticket"
is 0 "$(SLIPWAY_LOCK_OWNER=$ME rc "$LK" acquire PROJ-3)" "and again: it is ours"
is 0 "$(SLIPWAY_LOCK_OWNER=$ME rc "$LK" check PROJ-3)" "check: ours"
is 1 "$(SLIPWAY_LOCK_OWNER=ui:other SLIPWAY_LOCK_PID=$$ rc "$LK" acquire PROJ-3)" "another owner is refused while ours is alive"
is 1 "$(SLIPWAY_LOCK_OWNER=term:424242 rc "$LK" release PROJ-3)" "and cannot release it"
is 0 "$(SLIPWAY_LOCK_OWNER=ui:other rc "$LK" release PROJ-3)" "a slipway-ui run's release is a no-op: slipway-ui frees its own lock"
is "term:$HOLDER" "$("$LK" status PROJ-3 | jq -r .owner)" "and the lock is still the holder's"
is 1 "$(rc "$LK" check PROJ-3)" "check: someone else's"
kill "$HOLDER"; sleep 0.3
is true "$("$LK" status PROJ-3 | jq -r .stale)" "a dead pid makes the lock stale"
is 0 "$(SLIPWAY_LOCK_OWNER=ui:r1 SLIPWAY_LOCK_PID=$$ rc "$LK" acquire PROJ-3)" "a stale lock is taken over"
is ui:r1 "$("$LK" status PROJ-3 | jq -r .owner)" "by the new owner"
is 0 "$(SLIPWAY_LOCK_OWNER=ui:r1 rc "$LK" acquire PROJ-3)" "a slipway-ui run is re-entrant through its environment"
is 0 "$(rc "$LK" check PROJ-3)" "a child of the owner's process counts as the owner"
jq '.pid = 1' "$T/.slipway/PROJ-3/run.lock" > "$T/x" && mv "$T/x" "$T/.slipway/PROJ-3/run.lock"
jq --arg hb "2020-01-01T00:00:00Z" '.pid = '"$$"' | .heartbeat = $hb' "$T/.slipway/PROJ-3/run.lock" > "$T/x" && mv "$T/x" "$T/.slipway/PROJ-3/run.lock"
is true "$("$LK" status PROJ-3 | jq -r .stale)" "an old heartbeat makes it stale"
is 3 "$(rc "$LK" check PROJ-4)" "check: free"
SLIPWAY_LOCK_OWNER="term:$$" "$LK" acquire PROJ-4 >/dev/null
is 0 "$(SLIPWAY_LOCK_OWNER="term:$$" rc "$LK" release PROJ-4)" "the owner releases"
is "{}" "$("$LK" status PROJ-4)" "and it is free"

echo "# slipway-rounds.sh"
"$ST" set PROJ-5 '.stage="review"' >/dev/null
for i in 1 2 3; do is 0 "$(rc "$RD" PROJ-5 api review take)" "round $i is available"; done
is 3 "$("$ST" get PROJ-5 .work.api.rounds.review)" "three rounds counted"
is 7 "$(rc "$RD" PROJ-5 api review take)" "the fourth is refused (exit 7)"
is 7 "$(rc "$RD" PROJ-5 api review check)" "check says the same"
is 0 "$(rc "$RD" PROJ-5 api ci check)" "other kinds count separately"
is 0 "$(rc "$RD" PROJ-5 web review check)" "and so do other repos"
echo '{"review":1}' > "$T/.slipway/PROJ-5/override.json"
is 0 "$(rc "$RD" PROJ-5 api review take)" "one more round, allowed by the user in slipway-ui"
is 7 "$(rc "$RD" PROJ-5 api review take)" "and no more than that"
printf '{"limits":{"ci":1}}' | jq -s --slurpfile c "$T/.claude/slipway.json" '$c[0] * .[0]' > "$T/cfg" && mv "$T/cfg" "$T/.claude/slipway.json"
is 0 "$(rc "$RD" PROJ-5 api ci take)" "a limit from slipway.json: the first ci round"
is 7 "$(rc "$RD" PROJ-5 api ci take)" "ci stops at its own limit of 1"
is 2 "$(rc "$RD" PROJ-5 api nonsense take)" "an unknown kind is a usage error"

echo "# run-agent.sh counts a fix round before anything starts"
printf 'mode: fixes\nrepo: api\n' > "$T/task.md"
WTB="$T/wt/api/PROJ-5"
is 2 "$(rc "$S/run-agent.sh" "$WTB" PROJ-5 implementer code "$T/task.md")" "a fixes run needs SLIPWAY_ROUND_KIND"
"$ST" set PROJ-6 '.stage="review"' >/dev/null
WT6="$T/wt/api/PROJ-6"; mkdir -p "$WT6"
for i in 1 2 3; do SLIPWAY_ROUND_KIND=review SLIPWAY_RUNTIME=cursor "$S/run-agent.sh" "$WT6" PROJ-6 implementer code "$T/task.md" >/dev/null 2>&1 </dev/null; done
is 3 "$("$ST" get PROJ-6 .work.api.rounds.review)" "each launch took a round"
SLIPWAY_ROUND_KIND=review SLIPWAY_RUNTIME=cursor "$S/run-agent.sh" "$WT6" PROJ-6 implementer code "$T/task.md" >/dev/null 2>"$T/err" </dev/null; got=$?
is 7 "$got" "the fourth launch is refused with exit 7"
grep -q 'round limit reached' "$T/err"; is 0 $? "and says why"
printf 'mode: plan\n' > "$T/plan-task.md"
SLIPWAY_RUNTIME=cursor "$S/run-agent.sh" "$WT6" PROJ-6 implementer code "$T/plan-task.md" >/dev/null 2>&1 </dev/null
is 3 "$("$ST" get PROJ-6 .work.api.rounds.review)" "a plan run is not a round"

echo "# run-agent.sh puts back .env files a run emptied"
if command -v timeout >/dev/null 2>&1; then
  mkdir -p "$T/bin"
  printf '#!/bin/sh\n: > "$PWD/.env.local"\n: > "$PWD/.env.dev"\necho "{\\"result\\":\\"ok\\",\\"is_error\\":false}"\n' > "$T/bin/claude"; chmod +x "$T/bin/claude"
  WT7="$T/wt/api/PROJ-7"; mkdir -p "$WT7"
  printf 'SECRET=1\n' > "$WT7/.env.local"; printf 'VITE_API_BASE_URL=https://x\n' > "$WT7/.env.dev"
  "$ST" set PROJ-7 '.stage="implement"' >/dev/null
  printf 'mode: plan\n' > "$T/task7.md"
  out=$(PATH="$T/bin:$PATH" SLIPWAY_RUNTIME=claude "$S/run-agent.sh" "$WT7" PROJ-7 implementer code "$T/task7.md" 2>/dev/null </dev/null | tail -1)
  is "SECRET=1" "$(cat "$WT7/.env.local")" "an emptied .env.local is restored"
  is "VITE_API_BASE_URL=https://x" "$(cat "$WT7/.env.dev")" "and so is .env.dev"
  is 2 "$(jq '.envRestored | length' "$out")" "the result names both"
  printf '#!/bin/sh\nprintf "NEW=1\\n" > "$PWD/.env.dist"\necho "{\\"result\\":\\"ok\\"}"\n' > "$T/bin/claude"
  printf 'OLD=1\n' > "$WT7/.env.dist"
  PATH="$T/bin:$PATH" SLIPWAY_RUNTIME=claude "$S/run-agent.sh" "$WT7" PROJ-7 implementer code "$T/task7.md" >/dev/null 2>&1 </dev/null
  is "NEW=1" "$(cat "$WT7/.env.dist")" "a real edit of a .env file is kept"
else
  echo "(skipped: no timeout command)"
fi

echo "# continuation, slipway-result.sh, slipway-state.sh now"
printf 'mode: fixes\ncontinuation: yes\nrepo: api\n' > "$T/cont.md"
SLIPWAY_ROUND_KIND=review SLIPWAY_RUNTIME=cursor "$S/run-agent.sh" "$WT6" PROJ-6 implementer code "$T/cont.md" >/dev/null 2>&1 </dev/null
is 3 "$("$ST" get PROJ-6 .work.api.rounds.review)" "a continuation is not a new round (still 3)"
SLIPWAY_ROUND_KIND=review SLIPWAY_RUNTIME=cursor "$S/run-agent.sh" "$WT6" PROJ-6 implementer code "$T/cont.md" >/dev/null 2>"$T/err2" </dev/null
grep -q 'round limit reached' "$T/err2"; is 1 $? "a continuation is not refused at the limit"
mkdir -p "$T/.slipway/PROJ-8"; echo '{}' > "$T/.slipway/PROJ-8/result-plan-api.json"
is "$T/.slipway/PROJ-8/result-plan-api.json" "$("$S/slipway-result.sh" PROJ-8 plan api path)" "slipway-result path"
"$S/slipway-result.sh" PROJ-8 plan api clear; [ ! -e "$T/.slipway/PROJ-8/result-plan-api.json" ]; is 0 $? "slipway-result clear removes a stale result"
is 2 "$(rc "$S/slipway-result.sh" PROJ-8 nonsense api clear)" "slipway-result: a bad mode is a usage error"
"$ST" now | grep -qE '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}Z$'; is 0 $? "slipway-state.sh now prints a UTC time"

echo "# another Jira project (tracker.jira.project in slipway.json)"
cp "$T/.claude/slipway.json" "$T/cfg.keep"
jq '.tracker = {type: "jira", jira: {project: "ABC"}}' "$T/cfg.keep" > "$T/.claude/slipway.json"
is 0 "$(rc "$ST" set ABC-1 '.stage="intake"')" "ABC-1 is a ticket when the project is ABC"
is 2 "$(rc "$ST" get PROJ-1 .stage)" "and PROJ-1 no longer is"
is 0 "$(rc "$ST" set SBX-7 '.stage="intake"')" "sandbox tickets always are"
jq '.tracker = {type: "jira", jira: {project: "lower case"}}' "$T/cfg.keep" > "$T/.claude/slipway.json"
is 0 "$(rc "$ST" get PROJ-1 .stage)" "a bad project falls back to PROJ"
jq '.tracker = {type: "github", github: {repo: "me/app"}}' "$T/cfg.keep" > "$T/.claude/slipway.json"
is 0 "$(rc "$ST" set GH-12 '.stage="intake"')" "GitHub Issues: GH-12 is a ticket"
is 2 "$(rc "$ST" get PROJ-1 .stage)" "and PROJ-1 is not"
cp "$T/cfg.keep" "$T/.claude/slipway.json"

echo "passed=$pass failed=$fail"
[ "$fail" -eq 0 ]

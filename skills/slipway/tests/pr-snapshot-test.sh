#!/usr/bin/env bash
# pr-snapshot.sh against a fake `gh`: bash ~/.claude/skills/slipway/tests/pr-snapshot-test.sh  (must end failed=0)
# Temporary HOME, no network. The fake gh answers `pr view`, `repo view` and the threads query from fixture files.
set -uo pipefail
S="$(cd "$(dirname "${BASH_SOURCE[0]}")/../scripts" && pwd)"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
export HOME="$T"
pass=0; fail=0
is() { if [ "$1" = "$2" ]; then pass=$((pass + 1)); else fail=$((fail + 1)); echo "FAIL: $3 (want '$1', got '$2')"; fi; }
mkdir -p "$T/.claude" "$T/repos/api" "$T/bin" "$T/fx"
printf '{"repos":{"api":"%s","web":"%s"},"worktrees":"%s","branches":{"targets":["development","non-prod","main"]}}\n' "$T/repos/api" "$T/repos/web" "$T/wt" > "$T/.claude/slipway.json"
cat > "$T/bin/gh" <<'EOS'
#!/usr/bin/env bash
# fake gh: fixtures in $FX (pr-<n>.json, threads-<n>.json, already filtered the way the real --jq would)
case "$1 $2" in
  "repo view") case "$*" in *owner*) echo acme ;; *) echo app ;; esac ;;
  "pr view") cat "$FX/pr-$3.json" ;;
  "api graphql") n=$(printf '%s\n' "$@" | sed -n 's/^pr=//p'); cat "$FX/threads-$n.json" 2>/dev/null || echo '[]' ;;
  "api repos/{owner}/{repo}/issues/"*) n=${2#repos/\{owner\}/\{repo\}/issues/}; n=${n%%/*}; cat "$FX/comments-$n.json" 2>/dev/null || echo '[]' ;;
  *) echo "fake gh: unexpected $*" >&2; exit 1 ;;
esac
EOS
chmod +x "$T/bin/gh"
export PATH="$T/bin:$PATH" FX="$T/fx"
SS="$S/slipway-state.sh"
"$SS" set PROJ-9100 '.stage="in-review" | .work.api.prs = {"development": 11, "non-prod": 12, "main": 13}' >/dev/null
pr() { # pr <n> <state> <mergeable> <decision> <head> <checks-json>
  printf '{"number":%s,"state":"%s","mergeable":"%s","reviewDecision":"%s","headRefOid":"%s","statusCheckRollup":%s}\n' "$1" "$2" "$3" "$4" "$5" "$6" > "$FX/pr-$1.json"
}
green='[{"name":"build","status":"COMPLETED","conclusion":"SUCCESS","detailsUrl":"https://github.com/o/r/actions/runs/1"}]'
snap() { "$S/pr-snapshot.sh" api PROJ-9100 "$@" 2>/dev/null; }
types() { jq -r '[.events[].type] | sort | join(",")'; }
for n in 11 12 13; do pr $n OPEN MERGEABLE "" aaa "$green"; done

echo "# first snapshot, nothing wrong"
is "" "$(snap | types)" "no events when everything is green"
echo "# nothing changed"
is "" "$(snap | types)" "still no events (the snapshot was saved)"

echo "# a check fails"
red='[{"name":"lint","status":"COMPLETED","conclusion":"FAILURE","detailsUrl":"https://github.com/o/r/actions/runs/77"}]'
pr 12 OPEN MERGEABLE "" bbb "$red"
out=$(snap)
is check_failed "$(types <<<"$out")" "a failing check is one event"
is lint "$(jq -r '.events[0].name' <<<"$out")" "with the check's name"
is 77 "$(jq -r '.events[0].runId' <<<"$out")" "and the run id from the Actions URL"
is non-prod "$(jq -r '.events[0].base' <<<"$out")" "and the PR's base"
is "" "$(snap | types)" "the same failure is not reported twice"
pr 12 OPEN MERGEABLE "" ccc "$red"
is check_failed "$(snap | types)" "a new commit that still fails is reported again"
pr 12 OPEN MERGEABLE "" ddd "$green"; snap >/dev/null

echo "# a conflict"
pr 11 OPEN CONFLICTING "" aaa "$green"
is conflict "$(snap | types)" "a new conflict is an event"
is "" "$(snap | types)" "and only once"

echo "# review decision"
pr 13 OPEN MERGEABLE APPROVED aaa "$green"
is review_decision "$(snap | types)" "an approval is an event"

echo "# threads"
printf '[{"id":"T1","pr":13,"comments":{"nodes":[{"databaseId":5,"body":"please rename x"}]}}]\n' > "$FX/threads-13.json"
out=$(snap)
is threads "$(types <<<"$out")" "an open thread waiting for the agent is an event"
is T1 "$(jq -r '.events[0].ids[0]' <<<"$out")" "naming the thread"
is "" "$(snap | types)" "not reported again while unchanged"
printf '[{"id":"T1","pr":13,"comments":{"nodes":[{"databaseId":5,"body":"please rename x"},{"databaseId":6,"body":"🤖 slipway: renamed in abc123"}]}}]\n' > "$FX/threads-13.json"
is "" "$(snap | types)" "a thread the agent answered last is not waiting"

echo "# top-level comments"
printf '[{"id":901,"user":{"login":"mate","type":"User"},"created_at":"2026-12-02T10:00:00Z","html_url":"u","body":"two points"}]\n' > "$FX/comments-13.json"
out=$(snap)
is comments "$(types <<<"$out")" "a reviewer's top-level comment is an event"
is "" "$(snap | types)" "reported once"
printf '[{"id":901,"user":{"login":"mate","type":"User"},"created_at":"2026-12-02T10:00:00Z","html_url":"u","body":"two points"},{"id":902,"user":{"login":"me","type":"User"},"created_at":"2026-12-02T11:00:00Z","html_url":"u","body":"🤖 slipway: answers"}]\n' > "$FX/comments-13.json"
is "" "$(snap | types)" "once we replied, nothing is waiting"

echo "# --no-save"
pr 11 OPEN MERGEABLE "" eee "$green"; snap >/dev/null
pr 12 OPEN MERGEABLE "" fff "$red"
is check_failed "$(snap --no-save | types)" "--no-save reports the event"
is check_failed "$(snap | types)" "and leaves it to be reported by the next real snapshot"

echo "# the main PR closes"
pr 13 MERGED MERGEABLE APPROVED aaa "$green"
is main_closed "$(snap | types | tr ',' '\n' | grep -c main_closed | sed 's/1/main_closed/')" "a merged main PR is main_closed"

echo "# errors"
is 2 "$("$S/pr-snapshot.sh" api nonsense >/dev/null 2>&1; echo $?)" "a bad key is a usage error"
is 1 "$("$S/pr-snapshot.sh" api PROJ-9999 >/dev/null 2>&1; echo $?)" "an unknown ticket is a read error"
rm "$FX/pr-11.json"
is 1 "$(snap >/dev/null; "$S/pr-snapshot.sh" api PROJ-9100 >/dev/null 2>&1; echo $?)" "a PR gh cannot read fails instead of reporting nothing"

echo "passed=$pass failed=$fail"
[ "$fail" -eq 0 ]

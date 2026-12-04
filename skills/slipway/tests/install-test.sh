#!/usr/bin/env bash
# install / uninstall in a temporary HOME: bash ~/.claude/skills/slipway/tests/install-test.sh  (must end failed=0)
# Uses SLIPWAY_INSTALL_LIGHT=1: no npm, launchd, network or logins. Never touches your real ~/.claude or ~/.slipway.
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
export HOME="$T"
pass=0; fail=0
is() { if [ "$1" = "$2" ]; then pass=$((pass + 1)); else fail=$((fail + 1)); echo "FAIL: $3 (want '$1', got '$2')"; fi; }
sum() { jq -S . "$1" | cksum; }
mkdir -p "$T/.claude" "$T/.cursor" "$T/.slipway/PROJ-1" "$T/repos/api" "$T/repos/web" "$T/.local/bin"
echo '{"stage":"plan"}' > "$T/.slipway/PROJ-1/state.json"
# a user who already has their own settings, one of our override names set the other way, and a hook of their own
cat > "$T/.claude/settings.json" <<'EOS'
{"theme":"dark","env":{"MY_VAR":"1","CLAUDE_CODE_ENABLE_TELEMETRY":"1"},"skillOverrides":{"steward":"on"},
 "hooks":{"PreToolUse":[{"matcher":"Bash","hooks":[{"type":"command","command":"/usr/local/bin/mine.sh"}]}]}}
EOS
echo '{"version":1,"hooks":{"beforeShellExecution":[{"command":"/usr/local/bin/mine-cursor.sh"}]}}' > "$T/.cursor/hooks.json"
cp "$T/.claude/settings.json" "$T/settings.before"; cp "$T/.cursor/hooks.json" "$T/cursor.before"
run() { SLIPWAY_INSTALL_LIGHT=1 SLIPWAY_GH_LOGIN=tester SLIPWAY_REPOS="api=$T/repos/api,web=$T/repos/web" SLIPWAY_WORKTREES="$T/wt" \
  SLIPWAY_TRACKER=jira SLIPWAY_JIRA_SITE=acme.atlassian.net SLIPWAY_JIRA_PROJECT=ABC SLIPWAY_TARGETS="development main" \
  SLIPWAY_REQUIRE_APPROVAL=false bash "$REPO/install.sh" "$@" >"$T/out" 2>&1; }

echo "# install"
run; is 0 $? "install succeeds"
[ -L "$T/.claude/skills/slipway" ] && [ "$(readlink "$T/.claude/skills/slipway")" = "$REPO/skills/slipway" ]; is 0 $? "skills are linked into the repo"
[ -L "$T/.claude/hooks/slipway-guard.py" ]; is 0 $? "the guard is linked"
is tester "$(jq -r .ghUser "$T/.claude/slipway.json")" "config written"
is "api web" "$(jq -r '[.repos[].name] | join(" ")' "$T/.claude/slipway.json")" "with every repo"
is ABC "$(jq -r .tracker.jira.project "$T/.claude/slipway.json")" "the Jira project"
is "development main" "$(jq -r '.branches.targets | join(" ")' "$T/.claude/slipway.json")" "the target branches"
is false "$(jq -r .merge.requireApproval "$T/.claude/slipway.json")" "and the merge policy"
is null "$(jq -r .gateway "$T/.claude/slipway.json")" "no gateway unless you give one"
is null "$(jq -r .apiKeyHelper "$T/.claude/settings.json")" "so no apiKeyHelper is set"
is on "$(jq -r '.skillOverrides.steward' "$T/.claude/settings.json")" "your own skillOverrides are untouched"
is 1 "$(jq -r '.env.CLAUDE_CODE_ENABLE_TELEMETRY' "$T/.claude/settings.json")" "your env value wins"
jq -e '.hooks.PreToolUse[] | select(.hooks[0].command | test("slipway-guard"))' "$T/.claude/settings.json" >/dev/null; is 0 $? "the guard hook is merged"
jq -e '.hooks.PreToolUse[] | select(.hooks[0].command == "/usr/local/bin/mine.sh")' "$T/.claude/settings.json" >/dev/null; is 0 $? "and your own hook is still there"
[ -f "$T/.claude/slipway-installed.json" ]; is 0 $? "what was added is recorded"
before=$(sum "$T/.claude/settings.json")
run; is 0 $? "a second run works"
is "$before" "$(sum "$T/.claude/settings.json")" "and changes nothing"
is true "$(jq -r '.cursorHooks | length > 0' "$T/.claude/slipway-installed.json")" "Cursor hooks were recorded, and kept after the second run"

echo "# uninstall"
run --uninstall; is 0 $? "uninstall succeeds"
[ ! -e "$T/.claude/skills/slipway" ] && [ ! -L "$T/.claude/skills/slipway" ]; is 0 $? "skill links are gone"
[ ! -L "$T/.claude/hooks/slipway-guard.py" ]; is 0 $? "hook links are gone"
[ ! -L "$T/.local/bin/slipway-dashboard" ]; is 0 $? "the command is gone"
is "$(sum "$T/settings.before")" "$(sum "$T/.claude/settings.json")" "settings.json is exactly what it was before"
is "$(sum "$T/cursor.before")" "$(sum "$T/.cursor/hooks.json")" "so is ~/.cursor/hooks.json"
[ ! -f "$T/.claude/slipway-installed.json" ]; is 0 $? "the record is removed"
[ -f "$T/.slipway/PROJ-1/state.json" ]; is 0 $? "your tickets in ~/.slipway are kept"
[ -f "$T/.claude/slipway.json" ]; is 0 $? "and the config"
run --uninstall; is 1 $? "a second uninstall says there is nothing recorded"

echo "# purge"
run; run --uninstall --purge
[ ! -e "$T/.slipway" ] && [ ! -e "$T/.claude/slipway.json" ]; is 0 $? "--purge removes ~/.slipway and the config"
run --purge; is 2 $? "--purge alone is refused"

echo "# a gateway"
cp "$T/settings.before" "$T/.claude/settings.json"
SLIPWAY_GATEWAY_URL=https://gw.example.com/anthropic run; is 0 $? "install with a gateway succeeds"
is https://gw.example.com/anthropic "$(jq -r .gateway.anthropicBaseUrl "$T/.claude/slipway.json")" "the gateway is in the config"
is https://gw.example.com/anthropic "$(jq -r .env.ANTHROPIC_BASE_URL "$T/.claude/settings.json")" "ANTHROPIC_BASE_URL is set"
is "~/.claude/hooks/gateway-token.sh" "$(jq -r .apiKeyHelper "$T/.claude/settings.json")" "with the Keychain helper"
run --uninstall --purge
is "$(sum "$T/settings.before")" "$(sum "$T/.claude/settings.json")" "and uninstall takes both away again"

echo "passed=$pass failed=$fail"
[ "$fail" -eq 0 ]

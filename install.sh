#!/usr/bin/env bash
# install.sh: link the slipway workflow into ~/.claude and ~/.local/bin (idempotent; safe to rerun).
# Works from wherever you cloned the repo. First run writes ~/.claude/slipway.json (repos, tracker, branches, login).
# Anything in the way that isn't already our link is moved to ~/.claude/slipway-backup/<ts>/ (outside skills/,
# so Claude Code never loads a backup copy as a skill). Merges only our entries into ~/.claude/settings.json.
# Never reads or prints the gateway key. macOS only.
#   ./install.sh                 install or update
#   ./install.sh --chats         ask again which agents slipway-ui's Chats tab lists
#   ./install.sh --uninstall     remove what the installer added (links, hook entries, service, app); keeps ~/.slipway
#   ./install.sh --uninstall --purge   also remove ~/.slipway (your tickets!), ~/.claude/slipway.json and the backups
# What it added is recorded in ~/.claude/slipway-installed.json, which is what --uninstall reads.
set -euo pipefail
[ "$(uname)" = Darwin ] || { echo "install: slipway needs macOS (launchd, Keychain, the Slipway app)" >&2; exit 1; }
CHATS_ASK=""; UNINSTALL=0; PURGE=0
for a in "$@"; do case $a in --chats) CHATS_ASK=--ask ;; --uninstall) UNINSTALL=1 ;; --purge) PURGE=1 ;; *) echo "usage: install.sh [--chats | --uninstall [--purge]]" >&2; exit 2 ;; esac; done
[ "$PURGE" = 0 ] || [ "$UNINSTALL" = 1 ] || { echo "install: --purge goes with --uninstall" >&2; exit 2; }
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
C="$HOME/.claude"
MAN="$C/slipway-installed.json"

if [ "$UNINSTALL" = 1 ]; then
  [ -f "$MAN" ] || { echo "uninstall: $MAN not found, so there is nothing recorded to remove (was slipway installed with this version?)" >&2; exit 1; }
  echo "== uninstall (removes only what $MAN records)"
  [ ! -x "$REPO/bin/slipway-dashboard" ] || "$REPO/bin/slipway-dashboard" service uninstall 2>/dev/null || true
  rm -rf "${SLIPWAY_APP_DIR:-$HOME/Applications}/Slipway.app" && echo "  removed Slipway.app"
  while IFS= read -r l; do
    if [ -L "$l" ] && case "$(readlink "$l")" in "$REPO"/*) true ;; *) false ;; esac; then rm "$l"; echo "  unlinked $l"; fi
  done < <(jq -r '.links[]?' "$MAN")
  S="$C/settings.json"
  if [ -f "$S" ]; then
    new=$(jq --slurpfile m "$MAN" '($m[0].settings // {}) as $a
      | (if $a.apiKeyHelper == true and .apiKeyHelper == "~/.claude/hooks/gateway-token.sh" then del(.apiKeyHelper) else . end)
      | .env |= (if . == null then null else with_entries(select(.key as $k | ($a.env // []) | index($k) | not)) end)
      | .skillOverrides |= (if . == null then null else with_entries(select(.key as $k | ($a.skillOverrides // []) | index($k) | not)) end)
      | (.hooks // {}) as $h
      | .hooks = ($h | map_values(map(select((.hooks[0].command // "") as $c | ($a.hooks // []) | index($c) | not))) | with_entries(select(.value | length > 0)))
      | if (.env // {}) == {} then del(.env) else . end
      | if (.skillOverrides // {}) == {} then del(.skillOverrides) else . end
      | if (.hooks // {}) == {} then del(.hooks) else . end' "$S") && { printf '%s\n' "$new" > "$S.tmp" && mv "$S.tmp" "$S"; echo "  removed our entries from settings.json"; }
  fi
  CH="$HOME/.cursor/hooks.json"
  if [ -f "$CH" ]; then
    new=$(jq --slurpfile m "$MAN" '($m[0].cursorHooks // []) as $a
      | .hooks |= (if . == null then null else map_values(map(select(.command as $c | $a | index($c) | not))) | with_entries(select(.value | length > 0)) end)' "$CH") && { printf '%s\n' "$new" > "$CH.tmp" && mv "$CH.tmp" "$CH"; echo "  removed our entries from ~/.cursor/hooks.json"; }
  fi
  if [ "$(jq -r '.cursorMcp // false' "$MAN")" = true ] && [ -f "$HOME/.cursor/mcp.json" ]; then
    jq 'del(.mcpServers.atlassian)' "$HOME/.cursor/mcp.json" > "$HOME/.cursor/mcp.json.tmp" && mv "$HOME/.cursor/mcp.json.tmp" "$HOME/.cursor/mcp.json"; echo "  removed the Atlassian MCP we added to ~/.cursor/mcp.json"
  fi
  if [ "$(jq -r '.cursorAllow // false' "$MAN")" = true ] && [ -f "$HOME/.cursor/cli-config.json" ]; then
    jq '.permissions.allow -= ["Mcp(atlassian:*)"]' "$HOME/.cursor/cli-config.json" > "$HOME/.cursor/cli-config.json.tmp" && mv "$HOME/.cursor/cli-config.json.tmp" "$HOME/.cursor/cli-config.json"; echo "  removed the Jira allow rule we added to ~/.cursor/cli-config.json"
  fi
  if [ "$(jq -r '.plugin // false' "$MAN")" = true ] && command -v claude >/dev/null; then claude plugin uninstall security-guidance@claude-plugins-official --scope user >/dev/null 2>&1 && echo "  removed the security-guidance plugin"; fi
  rm -f "$MAN"
  if [ "$PURGE" = 1 ]; then
    rm -rf "$HOME/.slipway" "$C/slipway.json" "$C/slipway-backup"; echo "  PURGED ~/.slipway, slipway.json and the backups"
  else echo "  kept ~/.slipway (your tickets), ~/.claude/slipway.json and ~/.claude/slipway-backup (add --purge to remove them)"; fi
  echo "Done. Restart Claude Code. This checkout ($REPO) is untouched; delete it yourself if you want it gone."
  exit 0
fi
LINKS=(); ADDED_CURSOR_HOOKS='[]'; ADDED_SETTINGS='{}'; CURSOR_MCP=false; CURSOR_ALLOW=false; PLUGIN=false
TS=$(date +%Y%m%d-%H%M%S); BK="$C/slipway-backup/$TS"
changed=0
# SLIPWAY_INSTALL_LIGHT=1 (used by tests/install-test.sh only): links, config, settings and the manifest, nothing that needs
# the network, launchd, npm or your logins.
LIGHT=${SLIPWAY_INSTALL_LIGHT:-}
if [ -z "$LIGHT" ]; then
  for tool in jq git gh node npm /usr/bin/python3; do command -v "$tool" >/dev/null || { echo "install: missing $tool" >&2; exit 1; }; done
  command -v claude >/dev/null || command -v agent >/dev/null || { echo "install: missing claude (Claude Code) or agent (Cursor CLI)" >&2; exit 1; }
  gh auth status >/dev/null 2>&1 || { echo "install: gh is not logged in; run: gh auth login" >&2; exit 1; }
else command -v jq >/dev/null || { echo "install: missing jq" >&2; exit 1; }; fi

echo "== config (~/.claude/slipway.json: your repos, tracker, target branches, GitHub login)"
CFG="$C/slipway.json"
if [ -f "$CFG" ]; then echo "  kept the existing one"
else
  # Every answer can come from the environment instead (the tests do): SLIPWAY_REPOS="name=path[,name=path…]",
  # SLIPWAY_WORKTREES, SLIPWAY_TRACKER (jira|github), SLIPWAY_JIRA_SITE, SLIPWAY_JIRA_PROJECT, SLIPWAY_GH_ISSUES_REPO,
  # SLIPWAY_TARGETS ("main" or "development main"), SLIPWAY_GATEWAY_URL, SLIPWAY_REQUIRE_APPROVAL (true|false).
  ask() { # ask <prompt> <default>: the answer, or the default without a terminal
    local answer
    if [ ! -t 0 ]; then echo "$2"; return; fi
    read -r -p "  $1 [${2:-none}]: " answer </dev/tty
    echo "${answer:-$2}"
  }
  login=${SLIPWAY_GH_LOGIN:-$([ -n "$LIGHT" ] || gh api user --jq .login)} || { echo "install: cannot read your GitHub login" >&2; exit 1; }
  repos=${SLIPWAY_REPOS:-}
  if [ -z "$repos" ] && [ -t 0 ]; then
    echo "  The repos slipway works on. One per line as name=path (name: lowercase, e.g. api=~/code/api); empty line to finish."
    while :; do r=$(ask "repo" ""); [ -z "$r" ] && break; repos="${repos:+$repos,}$r"; done
  fi
  repos_json=$(printf '%s' "$repos" | tr ',' '\n' | jq -Rn --arg home "$HOME" '[inputs | select(test("^[a-z0-9][a-z0-9._-]*="))
    | capture("^(?<name>[^=]+)=(?<path>.+)$") | .path |= sub("^~"; $home)]')
  first=$(jq -r '.[0].path // empty' <<<"$repos_json")
  wt=${SLIPWAY_WORKTREES:-$(ask "worktrees folder (the agents' checkouts)" "$(dirname "${first:-$HOME/x}")/slipway-wt")}
  tracker=${SLIPWAY_TRACKER:-$(ask "tracker: jira or github" jira)}
  if [ "$tracker" = github ]; then
    ghrepo=${SLIPWAY_GH_ISSUES_REPO:-$(ask "GitHub repo of the issues (owner/repo)" "")}
    tracker_json=$(jq -n --arg r "$ghrepo" '{type: "github", github: {repo: $r}}')
  else
    site=${SLIPWAY_JIRA_SITE:-$(ask "Jira site (e.g. acme.atlassian.net)" "")}
    proj=${SLIPWAY_JIRA_PROJECT:-$(ask "Jira project key" PROJ)}
    tracker_json=$(jq -n --arg s "$site" --arg p "$proj" '{type: "jira", jira: {site: $s, project: $p}}')
  fi
  targets=${SLIPWAY_TARGETS:-$(ask "target branches, the last one is merged (e.g. main, or development main)" main)}
  approval=${SLIPWAY_REQUIRE_APPROVAL:-$(ask "require a teammate's approval before merging (true|false)" true)}
  gateway=${SLIPWAY_GATEWAY_URL:-$(ask "Anthropic gateway URL (empty: Anthropic directly)" "")}
  jq -n --arg u "$login" --argjson repos "$repos_json" --arg wt "$wt" --argjson tracker "$tracker_json" --arg targets "$targets" \
    --arg approval "$approval" --arg gw "$gateway" '{ghUser: $u, repos: $repos, worktrees: $wt, tracker: $tracker,
      branches: {targets: ($targets | split(" ") | map(select(length > 0)))}, merge: {requireApproval: ($approval != "false")}}
      + (if $gw == "" then {} else {gateway: {anthropicBaseUrl: $gw}} end)' > "$CFG"
  echo "  written"; changed=1
fi
. "$REPO/skills/slipway/scripts/slipway-config.sh"
"$REPO/skills/slipway/scripts/slipway-config.sh" | sed 's/^/  /'
[ -n "$(slipway_repo_names)" ] || echo "  WARNING: no repos in $CFG. Add them (repos: [{name, path, profile}]) and rerun"
for r in $(slipway_repo_names); do
  [ -d "$(slipway_repo_path "$r")/.git" ] || echo "  WARNING: no git checkout for $r at $(slipway_repo_path "$r"). Clone it there, or fix $CFG"
  [ -n "$(slipway_repo_profile "$r")" ] || echo "  NOTE: $r has no profile: copy skills/slipway/profiles/example-node.sh, adapt it, and set repos[].profile"
done
[ -n "$SLIPWAY_GH_USER" ] || echo "  WARNING: ghUser is empty in $CFG"
GATEWAY_URL=$(_slipway_cfg .gateway.anthropicBaseUrl)

link() { # link <target-in-repo> <link-path>
  local src=$1 dst=$2
  mkdir -p "$(dirname "$dst")"
  if [ -L "$dst" ] && [ "$(readlink "$dst")" = "$src" ]; then return; fi
  if [ -e "$dst" ] || [ -L "$dst" ]; then
    mkdir -p "$BK$(dirname "${dst#$HOME}")"; mv "$dst" "$BK${dst#$HOME}"; echo "  backed up $dst"
  fi
  ln -s "$src" "$dst"; echo "  linked $dst"; changed=1
}
track() { LINKS+=("$1"); }
retire() { # move an old, renamed path out of the way
  local p=$1
  if [ -e "$p" ] || [ -L "$p" ]; then mkdir -p "$BK$(dirname "${p#$HOME}")"; mv "$p" "$BK${p#$HOME}"; echo "  retired $p"; changed=1; fi
}

echo "== links"
for d in "$REPO"/skills/*/; do d=${d%/}; link "$d" "$C/skills/$(basename "$d")"; track "$C/skills/$(basename "$d")"; done
for f in "$REPO"/agents/*.md; do link "$f" "$C/agents/$(basename "$f")"; track "$C/agents/$(basename "$f")"; done
for f in "$REPO"/hooks/*; do link "$f" "$C/hooks/$(basename "$f")"; track "$C/hooks/$(basename "$f")"; done
link "$REPO/security/claude-security-guidance.md" "$C/claude-security-guidance.md"
link "$REPO/security/security-patterns.json" "$C/security-patterns.json"
link "$REPO/bin/slipway-dashboard" "$HOME/.local/bin/slipway-dashboard"
track "$HOME/.local/bin/slipway-dashboard"; track "$C/claude-security-guidance.md"; track "$C/security-patterns.json"

[ -n "$LIGHT" ] || {
echo "== slipway-ui dependencies (the Claude Agent SDK and the page, pinned in dashboard/package-lock.json, from the public npm registry)"
if (cd "$REPO/dashboard" && npm ci --registry https://registry.npmjs.org/ --ignore-scripts --no-audit --no-fund --silent); then
  echo "  installed"
  if (cd "$REPO/dashboard" && npm run build --silent); then echo "  built the slipway-ui page (dashboard/dist)"; else echo "  WARNING: the slipway-ui page did not build; slipway-dashboard will say so until 'npm run build' works in $REPO/dashboard"; fi
else
  echo "  WARNING: npm ci failed in $REPO/dashboard; slipway-ui can't start until it works"
fi
# slipway-ui's terminals use node-pty's prebuilt binary; npm doesn't keep its helper executable ("posix_spawnp failed")
chmod +x "$REPO"/dashboard/node_modules/node-pty/prebuilds/darwin-*/spawn-helper 2>/dev/null || true

echo "== chats (slipway-ui's Chats tab: only the agents you choose)"
node --no-warnings "$REPO/dashboard/chats/setup.mjs" $CHATS_ASK || echo "  WARNING: could not set up the Chats tab; rerun ./install.sh --chats"

if [ "$(uname)" = Darwin ]; then
  echo "== slipway-ui without a terminal (LaunchAgent + Slipway.app)"
  # re-install keeps the mode you chose before (slipway-dashboard service install --dev|--stable changes it)
  "$REPO/bin/slipway-dashboard" service install || echo "  WARNING: could not install the slipway-ui service; run it by hand: slipway-dashboard service install"
  "$REPO/skills/slipway/scripts/slipway-app-install.sh" || echo "  WARNING: could not build Slipway.app"
fi

}

echo "== settings.json (merge, our entries only)"
S="$C/settings.json"; [ -f "$S" ] || echo '{}' > "$S"
# ours = the hooks and env of settings/claude-hooks.json, plus the gateway (apiKeyHelper and ANTHROPIC_BASE_URL) only
# when gateway.anthropicBaseUrl is set in slipway.json
OURS=$(mktemp); trap 'rm -f "$OURS"' EXIT
jq --arg gw "$GATEWAY_URL" '. + (if $gw == "" then {} else {apiKeyHelper: "~/.claude/hooks/gateway-token.sh",
    env: (.env + {ANTHROPIC_BASE_URL: $gw, CLAUDE_CODE_API_KEY_HELPER_TTL_MS: "3600000"})} end)' "$REPO/settings/claude-hooks.json" > "$OURS"
# what is ours, for --uninstall: absent before, or already exactly our value (an earlier install). A value you set
# differently is yours and never recorded.
ADDED_SETTINGS=$(jq --slurpfile f "$OURS" '($f[0]) as $s | . as $cur | {
  apiKeyHelper: ($s.apiKeyHelper != null and (($cur.apiKeyHelper // $s.apiKeyHelper) == $s.apiKeyHelper)),
  env: [$s.env | to_entries[] | select(. as $e | ((($cur.env // {})[$e.key]) // $e.value) == $e.value) | .key],
  skillOverrides: [],
  hooks: [$s.hooks | to_entries[] | .value[] | .hooks[0].command]
}' "$S")
new=$(jq --slurpfile f "$OURS" '
  ($f[0]) as $s
  | if $s.apiKeyHelper then .apiKeyHelper = (.apiKeyHelper // $s.apiKeyHelper) else . end
  | .env = ($s.env + (.env // {}))
  | reduce ($s.hooks | to_entries[]) as $e (.; . as $r
      | .hooks[$e.key] = (($r.hooks[$e.key] // []) + [ $e.value[]
          | select(.hooks[0].command as $c | ([$r.hooks[$e.key][]?.hooks[]?.command] | index($c) | not)) ]))
' "$S")
if [ "$new" != "$(jq . "$S")" ]; then
  mkdir -p "$BK/.claude"; cp "$S" "$BK/.claude/settings.json"
  printf '%s\n' "$new" > "$S.tmp" && mv "$S.tmp" "$S"; echo "  merged (previous copy in $BK)"; changed=1
else echo "  already up to date"; fi

echo "== Cursor hooks (~/.cursor/hooks.json: the guard again, failing closed; merge, our entries only)"
if [ -d "$HOME/.cursor" ]; then
  CH="$HOME/.cursor/hooks.json"; [ -f "$CH" ] || echo '{"version": 1, "hooks": {}}' > "$CH"
  ADDED_CURSOR_HOOKS=$(jq --slurpfile f "$REPO/settings/cursor-hooks.json" --arg home "$HOME" -n \
    '[$f[0].hooks | to_entries[] | .value[] | (.command | sub("~/"; "\($home)/"))]')
  new=$(jq --slurpfile f "$REPO/settings/cursor-hooks.json" --arg home "$HOME" '
    ($f[0].hooks | map_values(map(.command |= sub("~/"; "\($home)/")))) as $s
    | .version = (.version // 1)
    | reduce ($s | to_entries[]) as $e (.; . as $r
        | .hooks[$e.key] = (($r.hooks[$e.key] // []) + [ $e.value[]
            | select(.command as $c | ([$r.hooks[$e.key][]?.command] | index($c) | not)) ]))
  ' "$CH")
  if [ "$new" != "$(jq . "$CH")" ]; then
    mkdir -p "$BK/.cursor"; cp "$CH" "$BK/.cursor/hooks.json"
    printf '%s\n' "$new" > "$CH.tmp" && mv "$CH.tmp" "$CH"; echo "  merged (previous copy in $BK)"; changed=1
  else echo "  already up to date"; fi
else echo "  no ~/.cursor: skipped"; fi

if [ -z "$LIGHT" ]; then
echo "== security-guidance plugin (installed, off in normal sessions, on for the headless agents)"
if ! command -v claude >/dev/null; then echo "  no claude: skipped"
else
  if ! claude plugin list 2>/dev/null | grep -q "security-guidance@claude-plugins-official"; then
    claude plugin install security-guidance@claude-plugins-official --scope user && { changed=1; PLUGIN=true; }
  fi
  if [ "$(jq -r '.enabledPlugins["security-guidance@claude-plugins-official"] | tostring' "$S")" != false ]; then
    claude plugin disable security-guidance@claude-plugins-official --scope user >/dev/null && echo "  disabled for normal sessions"
  fi
fi

if [ -n "$GATEWAY_URL" ]; then
  KC_SERVICE=$(_slipway_cfg .gateway.keychainService); KC_SERVICE=${KC_SERVICE:-ANTHROPIC_API_KEY}
  echo "== gateway key (gateway.anthropicBaseUrl is set)"
  if security find-generic-password -s "$KC_SERVICE" -a "$(id -un)" >/dev/null 2>&1; then echo "  present in the Keychain"
  else
    echo "  MISSING. Add your gateway key yourself (it prompts, so the key never lands in your shell history):"
    echo "    security add-generic-password -s $KC_SERVICE -a $(id -un) -w"
  fi
fi

if [ "$SLIPWAY_TRACKER" = jira ]; then
echo "== Jira (Atlassian MCP server)"
if jq -e '.mcpServers.atlassian' "$HOME/.claude.json" >/dev/null 2>&1; then echo "  configured"
else
  echo "  MISSING. Add it, then run /mcp in Claude Code and log in to ${SLIPWAY_JIRA_SITE:-your Jira site}:"
  echo "    claude mcp add --transport http --scope user atlassian https://mcp.atlassian.com/v2/mcp"
fi
fi

echo "== Cursor CLI (for tickets on the Cursor runtime: login$([ "$SLIPWAY_TRACKER" = jira ] && echo ', Atlassian MCP, Jira tools allowed'))"
if command -v agent >/dev/null && [ "$SLIPWAY_TRACKER" != jira ]; then
  agent status 2>/dev/null | grep -q "Logged in" && echo "  logged in" || echo "  NOT logged in. Run: agent login"
elif command -v agent >/dev/null; then
  agent status 2>/dev/null | grep -q "Logged in" && echo "  logged in" || echo "  NOT logged in. Run: agent login"
  # cursor_merge <file> <what> <jq filter>: apply the filter, keeping everything else; a copy goes to the backup
  cursor_merge() {
    local f=$1 what=$2 filter=$3 new
    [ -f "$f" ] || echo '{}' > "$f"
    new=$(jq "$filter" "$f") || { echo "  WARNING: $f is not valid JSON; $what left alone"; return; }
    if [ "$new" = "$(jq . "$f")" ]; then echo "  $what: already there"; return; fi
    mkdir -p "$BK/.cursor"; cp "$f" "$BK/.cursor/$(basename "$f")"
    printf '%s\n' "$new" > "$f.tmp" && mv "$f.tmp" "$f"; echo "  $what: added (previous copy in $BK)"; changed=1
  }
  # Jira for the CLI: the IDE's Atlassian plugin can't be logged in from the CLI, the same server under mcpServers can
  jq -e '.mcpServers.atlassian' "$HOME/.cursor/mcp.json" >/dev/null 2>&1 || CURSOR_MCP=true
  jq -e '.permissions.allow // [] | index("Mcp(atlassian:*)")' "$HOME/.cursor/cli-config.json" >/dev/null 2>&1 || CURSOR_ALLOW=true
  cursor_merge "$HOME/.cursor/mcp.json" "Atlassian MCP in ~/.cursor/mcp.json" \
    '.mcpServers.atlassian //= {url: "https://mcp.atlassian.com/v2/mcp"}'
  # headless runs refuse every MCP call that isn't allowed here; the guard still enforces the Jira rules
  cursor_merge "$HOME/.cursor/cli-config.json" "Jira tools allowed in ~/.cursor/cli-config.json" \
    '.permissions.allow = ((.permissions.allow // []) + ["Mcp(atlassian:*)"] | unique) | .permissions.deny //= [] | .version //= 1'
  # the CLI keeps an MCP login per folder: slipway-ui's Cursor runs start in ~/.slipway/coordinator, its "My tickets" lookup
  # in ~/.slipway/jira-lookup (read-only), yours in your checkouts
  mkdir -p "$HOME/.slipway/coordinator" "$HOME/.slipway/jira-lookup"
  for r in "$HOME/.slipway/coordinator" "$HOME/.slipway/jira-lookup" $(for n in $(slipway_repo_names); do slipway_repo_path "$n"; done); do
    [ -d "$r" ] || continue
    if (cd "$r" && agent mcp list 2>/dev/null | grep -q "^atlassian: ready"); then echo "  Atlassian logged in for $(basename "$r")"
    else echo "  Atlassian NOT logged in for $(basename "$r"). Run: cd $r && agent mcp login atlassian"; fi
  done
else echo "  no agent: the Cursor runtime is unavailable"; fi

fi

echo "== record what was added (~/.claude/slipway-installed.json, read by --uninstall)"
OLD='{}'; [ -f "$MAN" ] && OLD=$(cat "$MAN")
jq -n --argjson old "$OLD" --argjson links "$(jq -n '$ARGS.positional' --args ${LINKS[@]+"${LINKS[@]}"})" \
  --argjson settings "$ADDED_SETTINGS" --argjson ch "$ADDED_CURSOR_HOOKS" --argjson mcp "$CURSOR_MCP" --argjson allow "$CURSOR_ALLOW" --argjson plugin "$PLUGIN" --arg repo "$REPO" '
  def u($a; $b): (($a // []) + ($b // [])) | unique;
  { repo: $repo, links: u($old.links; $links),
    settings: { apiKeyHelper: (($old.settings.apiKeyHelper // false) or $settings.apiKeyHelper), env: u($old.settings.env; $settings.env),
                skillOverrides: u($old.settings.skillOverrides; $settings.skillOverrides), hooks: u($old.settings.hooks; $settings.hooks) },
    cursorHooks: u($old.cursorHooks; $ch), cursorMcp: (($old.cursorMcp // false) or $mcp), cursorAllow: (($old.cursorAllow // false) or $allow),
    plugin: (($old.plugin // false) or $plugin) }' > "$MAN.tmp" && mv "$MAN.tmp" "$MAN" && echo "  written"

[ -n "$LIGHT" ] || { echo "== guard tests"; bash "$REPO/skills/slipway/tests/guard-test.sh" | tail -1; }

[ "$changed" = 1 ] && echo "Done. Restart Claude Code to load the changes." || echo "Done. Nothing changed."

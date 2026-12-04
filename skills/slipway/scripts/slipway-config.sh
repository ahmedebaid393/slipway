#!/usr/bin/env bash
# slipway-config.sh: this machine's settings, from ~/.claude/slipway.json (written by install.sh).
#   source it:  SLIPWAY_WORKTREES, SLIPWAY_GH_USER, SLIPWAY_TARGETS, SLIPWAY_MERGE_TARGET, SLIPWAY_REQUIRE_APPROVAL,
#               SLIPWAY_TRACKER, SLIPWAY_JIRA_SITE, SLIPWAY_GH_ISSUES_REPO, slipway_repo_names, slipway_repo_path,
#               slipway_repo_profile, slipway_repo_of_worktree, slipway_sandbox_settings, slipway_cursor_sandbox,
#               slipway_runtime, slipway_resolve_model, slipway_resolve_effort, slipway_normalize_result
#   run it:     prints the values (no secrets)
# The file lives under ~/.claude, which the headless agents' sandbox can't write and the guard protects.
SLIPWAY_CONFIG="$HOME/.claude/slipway.json"
# _slipway_cfg [jq options...] <filter>: safe under set -e, prints nothing when the file or the value is missing
_slipway_cfg() { [ -f "$SLIPWAY_CONFIG" ] && jq -r "${@:1:$#-1}" "(${!#}) // empty" "$SLIPWAY_CONFIG" 2>/dev/null; return 0; }
_slipway_abs() { case "$1" in "~") echo "$HOME" ;; "~/"*) echo "$HOME/${1#"~/"}" ;; *) echo "$1" ;; esac; }
# repos: [{name, path, profile}], or the short form {"<name>": "<path>"}
_SLIPWAY_REPOS='(.repos // []) | if type == "object" then to_entries | map({name: .key, path: .value}) else . end
  | map(select(.name | type == "string" and test("^[a-z0-9][a-z0-9._-]{0,39}$")))'
SLIPWAY_WORKTREES=$(_slipway_abs "$(_slipway_cfg .worktrees)"); SLIPWAY_WORKTREES=${SLIPWAY_WORKTREES:-$HOME/slipway-wt}
SLIPWAY_GH_USER=$(_slipway_cfg .ghUser)
SLIPWAY_TARGETS=$(_slipway_cfg '(.branches.targets // []) | map(select(type == "string")) | join(" ")'); SLIPWAY_TARGETS=${SLIPWAY_TARGETS:-main}
SLIPWAY_MERGE_TARGET=${SLIPWAY_TARGETS##* }   # the last target is the one slipway-merge.sh merges
SLIPWAY_REQUIRE_APPROVAL=$(_slipway_cfg 'if .merge.requireApproval == false then "false" else "true" end'); SLIPWAY_REQUIRE_APPROVAL=${SLIPWAY_REQUIRE_APPROVAL:-true}
SLIPWAY_JIRA_SITE=$(_slipway_cfg .tracker.jira.site)        # e.g. acme.atlassian.net
SLIPWAY_GH_ISSUES_REPO=$(_slipway_cfg .tracker.github.repo) # e.g. you/your-repo
. "$(dirname "${BASH_SOURCE[0]}")/slipway-key.sh"   # SLIPWAY_TRACKER, SLIPWAY_PROJECT, SLIPWAY_KEY_RE, SLIPWAY_TICKET_RE, SLIPWAY_BRANCH_RE

slipway_repo_names() { _slipway_cfg "$_SLIPWAY_REPOS | .[].name"; }
slipway_repo_path() { _slipway_abs "$(_slipway_cfg --arg n "$1" "$_SLIPWAY_REPOS | map(select(.name == \$n))[0].path")"; }
slipway_repo_profile() { _slipway_abs "$(_slipway_cfg --arg n "$1" "$_SLIPWAY_REPOS | map(select(.name == \$n))[0].profile")"; }
slipway_is_repo() { slipway_repo_names | grep -qxF -- "$1"; }
# The repo name of a worktree <worktrees>/<repo>/<KEY>, or nothing
slipway_repo_of_worktree() { local n; n=$(basename "$(dirname "$1")"); slipway_is_repo "$n" && echo "$n"; return 0; }
# Hosts from the config the sandbox and the guard allow: the Jira site, the gateway, gateway.extraAllowedHosts
slipway_config_hosts() {
  _slipway_cfg '[.tracker.jira.site, .gateway.anthropicBaseUrl, (.gateway.extraAllowedHosts // [])[]]
    | map(select(type == "string") | sub("^https?://"; "") | sub("[/:].*$"; "") | ascii_downcase | select(length > 0)) | unique | .[]'
}

# Expands the template's placeholders: @WORKTREES@, @SLIPWAYDIR@, @REPOGITS@ (each repo's .git), @CONFIGHOSTS@
_slipway_render() { # _slipway_render <template> <ticket-dir>
  local gits hosts r
  gits=$(for r in $(slipway_repo_names); do printf '%s/.git\n' "$(slipway_repo_path "$r")"; done | jq -Rsc 'split("\n") | map(select(length > 0))')
  hosts=$(slipway_config_hosts | jq -Rsc 'split("\n") | map(select(length > 0))')
  jq --arg wt "$SLIPWAY_WORKTREES" --arg slipway "$2" --argjson gits "$gits" --argjson hosts "$hosts" '
    def paths: map(if . == "@REPOGITS@" then $gits[] else sub("^@WORKTREES@"; $wt) | sub("^@SLIPWAYDIR@"; $slipway) end);
    .sandbox.filesystem |= (.allowWrite |= paths | .denyWrite |= paths)
    | .sandbox.network.allowedDomains |= (map(if . == "@CONFIGHOSTS@" then $hosts[] else . end) | unique)' "$1"
}

# Renders settings/worktree-sandbox.json with this machine's paths into a fresh temp file; prints its path.
slipway_sandbox_settings() { # slipway_sandbox_settings <KEY>: the run may write only ~/.slipway/<KEY>/, never the human-only files in it
  local key=${1:-_none} tpl out
  tpl="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/settings/worktree-sandbox.json"
  out=$(mktemp -t slipway-sandbox) || return 1
  _slipway_render "$tpl" "$HOME/.slipway/$key" > "$out" || return 1
  echo "$out"
}

# The same rules for Cursor, as <worktree>/.cursor/sandbox.json (Cursor's per-workspace sandbox file). The worktree
# itself is the workspace, so it isn't listed. Plus <worktree>/.cursor/cli.json: headless Cursor runs reject file-tool
# writes outside the workspace, so it allows the ticket's own ~/.slipway/<KEY>/ (the guard still protects the human-only
# files there); and Cursor's sandbox lets gh and authenticated git through, so it denies them. Both files are kept
# out of commits by the repo's info/exclude.
slipway_cursor_sandbox() { # slipway_cursor_sandbox <worktree>   (<worktree> ends in the ticket key)
  local wt=$1 tpl git_dir f
  tpl="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/settings/worktree-sandbox.json"
  mkdir -p "$wt/.cursor" || return 1
  _slipway_render "$tpl" "$HOME/.slipway/$(basename "$wt")" | jq --arg wtroot "$SLIPWAY_WORKTREES" --arg home "$HOME" '{
      type: "workspace_readwrite",
      additionalReadwritePaths: [.sandbox.filesystem.allowWrite[] | select(. != $wtroot) | sub("^~"; $home)],
      networkPolicy: {default: "deny", allow: .sandbox.network.allowedDomains}
    }' > "$wt/.cursor/sandbox.json" || return 1
  # deny: what Claude keeps outside its sandbox (excludedCommands), which a headless run there can't get approved
  jq -n --arg dir "$HOME/.slipway/$(basename "$wt")" '{permissions: {
      allow: ["Write(\($dir)/**)"],
      deny: ["Shell(gh)", "Shell(git:push*)", "Shell(git:fetch*)", "Shell(git:pull*)", "Shell(git:ls-remote*)"]}}' \
    > "$wt/.cursor/cli.json" || return 1
  git_dir=$(git -C "$wt" rev-parse --path-format=absolute --git-common-dir) || return 1
  for f in /.cursor/sandbox.json /.cursor/cli.json; do
    grep -qxF "$f" "$git_dir/info/exclude" 2>/dev/null || echo "$f" >> "$git_dir/info/exclude"
  done
}

# The runtime a ticket runs on (claude | cursor): SLIPWAY_RUNTIME (set by slipway-ui per run), else the ticket's
# state.json, else ~/.claude/slipway.json, else claude.
slipway_runtime() { # slipway_runtime [PROJ-KEY]
  local r=${SLIPWAY_RUNTIME:-}
  [ -z "$r" ] && [ -n "${1:-}" ] && r=$(jq -r '.runtime // empty' "$HOME/.slipway/$1/state.json" 2>/dev/null)
  [ -z "$r" ] && r=$(_slipway_cfg .runtime)
  case "$r" in cursor) echo cursor ;; *) echo claude ;; esac
}

# Tiers: reason (intent, spec, plan, review), code (implement, fixes, verify), fast (intake, PRs, status, Jira).
# The old names still work: opus = reason, sonnet = code, haiku = fast. Anything else is taken as a model id.
_slipway_tier() { case "$1" in reason|opus) echo reason ;; code|sonnet) echo code ;; fast|haiku) echo fast ;; *) echo "" ;; esac; }

# The model for a tier on a runtime: SLIPWAY_MODEL_<TIER>, else the ticket's own .models.<runtime>.<tier> in
# ~/.slipway/<KEY>/state.json, else the same in ~/.claude/slipway.json, else the defaults. On Cursor the context and
# effort go in the id as [name=value,…] with the model's own parameter names (e.g. reasoning_effort, or effort
# for Claude models); without them the CLI reuses whatever ~/.cursor/cli-config.json saved last (modelParameters), e.g. 300K.
# Claude runs go to Anthropic (directly or through gateway.anthropicBaseUrl): only Anthropic models (an alias or a
# claude-… id, optionally [1m]). Anything else there is replaced by the tier's default, with a warning.
_slipway_anthropic() { [[ "$1" =~ ^((opus|sonnet|haiku)|claude-[A-Za-z0-9._-]+)(\[1m\])?$ ]]; }
slipway_resolve_model() { # slipway_resolve_model <tier|alias|model-id> [runtime] [PROJ-KEY]
  local tier rt=${2:-claude} key=${3:-} m var
  tier=$(_slipway_tier "$1")
  if [ -z "$tier" ]; then
    if [ "$rt" = claude ] && ! _slipway_anthropic "$1"; then
      echo "slipway-config: $1 is not an Anthropic model; Claude uses sonnet[1m]" >&2; echo 'sonnet[1m]'; return
    fi
    echo "$1"; return
  fi
  var="SLIPWAY_MODEL_$(printf '%s' "$tier" | tr '[:lower:]' '[:upper:]')"
  m=${!var:-}
  [ -z "$m" ] && [ -n "$key" ] && m=$(jq -r --arg rt "$rt" --arg t "$tier" '.models[$rt][$t] // empty' "$HOME/.slipway/$key/state.json" 2>/dev/null)
  [ -z "$m" ] && m=$(_slipway_cfg ".models.$rt.$tier")
  if [ -n "$m" ] && [ "$rt" = claude ] && ! _slipway_anthropic "$m"; then
    echo "slipway-config: $m is not an Anthropic model; Claude uses the default for $tier" >&2; m=""
  fi
  if [ -z "$m" ]; then
    case "$rt:$tier" in
      cursor:reason) m='gemini-4-neon[context=1m,reasoning_effort=medium]' ;;
      cursor:code) m='gemini-4-carbon[context=1m,reasoning_effort=medium]' ;;
      cursor:fast) m=composer-2.5 ;;
      *:reason) m='opus[1m]' ;; *:code) m='sonnet[1m]' ;; *) m=haiku ;;
    esac
  fi
  echo "$m"
}

# Claude's --effort for a tier: medium for reason and code, the model's default for fast (prints nothing).
slipway_resolve_effort() { # slipway_resolve_effort <tier|alias|model-id>
  case "$(_slipway_tier "$1")" in reason|code) echo medium ;; *) echo "" ;; esac
}

# A headless agent's result JSON with runtime and model added, and null for what Cursor doesn't report (cost,
# turns). A file that isn't a JSON object is left as it is.
slipway_normalize_result() { # slipway_normalize_result <file> <runtime> <model>
  local tmp
  tmp=$(mktemp) || return 0
  if jq -e --arg rt "$2" --arg m "$3" 'select(type == "object") | . + {runtime: $rt, model: $m}
      | .num_turns //= null | .total_cost_usd //= null' "$1" > "$tmp" 2>/dev/null; then mv "$tmp" "$1"; else rm -f "$tmp"; fi
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  rt=$(slipway_runtime)
  printf 'config:    %s%s\n' "$SLIPWAY_CONFIG" "$([ -f "$SLIPWAY_CONFIG" ] || echo ' (missing: run install.sh)')"
  for r in $(slipway_repo_names); do printf 'repo:      %s = %s (profile %s)\n' "$r" "$(slipway_repo_path "$r")" "$(slipway_repo_profile "$r")"; done
  printf 'worktrees: %s\nghUser:    %s\ntracker:   %s (%s)\ntargets:   %s (merges %s, approval required: %s)\nruntime:   %s (reason %s, code %s, fast %s)\n' \
    "$SLIPWAY_WORKTREES" "${SLIPWAY_GH_USER:-(unset)}" "$SLIPWAY_TRACKER" \
    "$([ "$SLIPWAY_TRACKER" = github ] && echo "${SLIPWAY_GH_ISSUES_REPO:-(unset)}" || echo "${SLIPWAY_JIRA_SITE:-(unset)} $SLIPWAY_PROJECT")" \
    "$SLIPWAY_TARGETS" "$SLIPWAY_MERGE_TARGET" "$SLIPWAY_REQUIRE_APPROVAL" \
    "$rt" "$(slipway_resolve_model reason "$rt")" "$(slipway_resolve_model code "$rt")" "$(slipway_resolve_model fast "$rt")"
fi

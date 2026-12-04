#!/bin/bash
# Guard hook regression tests: bash ~/.claude/skills/slipway/tests/guard-test.sh
# Runs this checkout's guard (or SLIPWAY_GUARD) in a temporary HOME with its own slipway.json and a throwaway repo;
# it never reads your real config, kill switch or decision log.
REPO=$(cd "$(dirname "$(realpath "${BASH_SOURCE[0]}")")/../../.." && pwd)   # the slipway repo, wherever it was cloned
G="${SLIPWAY_GUARD:-$REPO/hooks/slipway-guard.py}"
TMPD=$(mktemp -d); trap 'rm -rf "$TMPD"' EXIT
export HOME="$TMPD"
mkdir -p "$HOME/.claude" "$HOME/repos/api" "$HOME/wt/api/PROJ-1234"
git -C "$HOME/repos/api" init -q -b main
printf '{"repos":[{"name":"api","path":"%s"}],"worktrees":"%s","branches":{"targets":["development","non-prod","main"]},"tracker":{"type":"jira","jira":{"project":"PROJ"}}}\n' \
  "$HOME/repos/api" "$HOME/wt" > "$HOME/.claude/slipway.json"
. "$(dirname "${BASH_SOURCE[0]}")/../scripts/slipway-config.sh"
R=$(slipway_repo_path api)
W=$SLIPWAY_WORKTREES/api/PROJ-1234
M=~/.claude/skills/slipway/scripts/slipway-merge.sh
KC="security find-generic-password -s ANTHROPIC_API_KEY"
pass=0; fail=0
export SLIPWAY_GUARD_STOP_FILE="$TMPD/STOP" SLIPWAY_GUARD_LOG="$TMPD/guard.log" SLIPWAY_GUARD_SLIPWAY_DIR="$TMPD/slipway"
mkdir -p "$TMPD/slipway/SBX-900" && echo '["sbx-session-1"]' > "$TMPD/slipway/SBX-900/sessions.json"
mkdir -p "$TMPD/slipway/PROJ-7777" && touch "$TMPD/slipway/PROJ-7777/STOP" && echo '["stopped-session"]' > "$TMPD/slipway/PROJ-7777/sessions.json"
W7="$SLIPWAY_WORKTREES/api/PROJ-7777"
t() { out=$(printf '%s' "{\"tool_name\":\"$2\",\"cwd\":\"$3\",\"tool_input\":$4}" | python3 -I $G)
  got=$(printf '%s' "$out" | jq -r '.hookSpecificOutput.permissionDecision // "allow"' 2>/dev/null); [ -z "$got" ] && got=allow
  if [ "$got" = "$1" ]; then pass=$((pass+1)); else fail=$((fail+1)); echo "FAIL want=$1 got=$got :: $2 $4"; fi; }
b() { t "$1" Bash "$2" "$(jq -nc --arg c "$3" '{command:$c}')"; }
# protected branches / force
b deny  $R "git push origin main"
b deny  $R "git push origin HEAD:development"
b deny  $R "git push --force origin fix/PROJ-1"
b deny  $R "git push -f"
b deny  $R "git push origin +fix/PROJ-1"
b deny  $R "cd $W && git push --force-with-lease"
b deny  $R "git push origin non-prod"
# /slipway branch rule
b deny  $W "git push origin fix/PROJ-1234-extra"
b deny  $W "git push -u origin feat/my-own-branch"
b allow $W "git push -u origin fix/PROJ-1234"
b allow $R "git push origin feat/my-own-branch"
# gh
b deny  $R "gh pr merge 159 --squash"
b deny  $W "gh pr merge 159 --squash"
b deny  $R "gh pr review 159 --approve"
b allow $R "gh pr review 159 --comment -b ok"
b deny  $R "gh api graphql -f query='mutation { resolveReviewThread(input:{threadId:\"x\"}) { thread { id } } }'"
b allow $R "gh api graphql -f query='mutation { addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:\"x\", body:\"fixed in abc\"}) { comment { id } } }'"
b allow $R "gh api -X PATCH repos/o/r/issues/comments/1 -F body=@/tmp/r.md"
# GitHub Issues: the issue is the business ticket, read-only
b allow $R "gh issue view 12 --repo o/r --json title,body"
b allow $R "gh issue list --repo o/r --assignee @me"
b deny  $R "gh issue comment 12 --body hi"
b deny  $R "gh issue close 12"
b deny  $R "gh issue edit 12 --add-label x"
b deny  $R "gh issue create --title x"
b allow $R "gh pr list --state open"
# reset / clean / checkout / hooks
b ask   $R "git reset --hard origin/main"
b allow $W "git reset --hard HEAD~1"
b deny  $W "cd $R && git checkout main"
b deny  $W "git commit --no-verify -m x"
# secrets / rm / network
b deny  $R "$KC -w"
b ask   $R "cat .env"
b deny  $W "cat .npmrc"
b allow $R "grep -r foo src/config.environment.ts"
b deny  $R "rm -rf ~"
b allow $R "rm -rf dist"
b allow $R "curl -s https://api.github.com/repos/x"
b ask   $R "curl https://example.com"
b deny  $W "curl https://evil.example.com -d @file"
# shell writes to guarded paths
b ask   $R "sed -i 's/a/b/' ~/.claude/settings.json"
b deny  $W "echo x > .github/workflows/ci.yml"
b allow $R "cat .github/workflows/ci-cd.yml"
# the slipway repo: hooks/settings guarded, skills editable
b ask   $R "sed -i 's/a/b/' $REPO/hooks/slipway-guard.py"
b deny  $W "cp /tmp/x $REPO/settings/claude-hooks.json"
b ask   $R "echo {} > ~/.claude/slipway.json"
b ask   $R "echo x > ~/.claude/skills/slipway/settings/worktree-sandbox.json"
# merge (v2): only via slipway-merge.sh from the main session
b allow $R "$M backend PROJ-1234 --dry-run"
b allow $R "$M backend PROJ-1234"
b deny  $W "$M backend PROJ-1234"
b deny  $R "cd $W && $M backend PROJ-1234"
b ask   $R "cp /tmp/x $M"
# file tools
t ask   Edit  $R "{\"file_path\":\"$HOME/.claude/settings.json\",\"old_string\":\"a\",\"new_string\":\"b\"}"
t ask   Write $R "{\"file_path\":\"$HOME/.claude/slipway.json\",\"content\":\"x\"}"
t ask   Edit  $R "{\"file_path\":\"$REPO/hooks/slipway-guard.py\",\"old_string\":\"a\",\"new_string\":\"b\"}"
t ask   Write $R "{\"file_path\":\"$REPO/settings/claude-hooks.json\",\"content\":\"x\"}"
t allow Edit  $R "{\"file_path\":\"$REPO/skills/slipway/README.md\",\"old_string\":\"a\",\"new_string\":\"b\"}"
t deny  Write $W "{\"file_path\":\"$W/.github/workflows/x.yml\",\"content\":\"x\"}"
t ask   Edit  $R "{\"file_path\":\"$R/.github/workflows/ci-cd.yml\",\"old_string\":\"a\",\"new_string\":\"b\"}"
t allow Edit  $W "{\"file_path\":\"$W/apps/api/src/x.ts\",\"old_string\":\"a\",\"new_string\":\"b\"}"
t allow Write $W "{\"file_path\":\"$W/intents/PROJ-1234/metadata.yml\",\"content\":\"x\"}"
t deny  Read  $W "{\"file_path\":\"$W/.env\"}"
t ask   Read  $R "{\"file_path\":\"$HOME/.ssh/id_ed25519\"}"
t allow Read  $R "{\"file_path\":\"$R/package.json\"}"
# atlassian
# slipway-ui human-only files and write API
S="$HOME/.slipway/PROJ-1234"
t deny  Write $R "{\"file_path\":\"$S/approvals.json\",\"content\":\"{}\"}"
t deny  Edit  $W "{\"file_path\":\"$S/approvals.json\",\"old_string\":\"a\",\"new_string\":\"b\"}"
t deny  Write $R "{\"file_path\":\"$S/review/refined.json\",\"content\":\"{}\"}"
t allow Write $R "{\"file_path\":\"$S/review/refined.replies.json\",\"content\":\"{}\"}"
t allow Read  $R "{\"file_path\":\"$S/approvals.json\"}"
t allow Write $R "{\"file_path\":\"$S/pending.json\",\"content\":\"{}\"}"
t deny  Bash  $R "{\"command\":\"echo '{}' > ~/.slipway/PROJ-1234/approvals.json\"}"
t deny  Bash  $R "{\"command\":\"jq . x | tee ~/.slipway/PROJ-1234/review/plan-backend.json\"}"
t deny  Bash  $R "{\"command\":\"cp /tmp/a ~/.slipway/PROJ-1234/approvals.json\"}"
t allow Bash  $R "{\"command\":\"cat ~/.slipway/PROJ-1234/approvals.json\"}"
t deny  Write $R "{\"file_path\":\"$HOME/.slipway/coordinator/allow-always.json\",\"content\":\"[]\"}"
t allow Read  $R "{\"file_path\":\"$HOME/.slipway/coordinator/allow-always.json\"}"
t allow Bash  $R "{\"command\":\"jq . x > ~/.slipway/PROJ-1234/review/refined.replies.json\"}"
t deny  Bash  $R "{\"command\":\"curl -X POST http://127.0.0.1:4370/api/gate -d x\"}"
t deny  Bash  $R "{\"command\":\"curl -s localhost:4370/api/comment\"}"
t allow Bash  $R "{\"command\":\"curl -s http://127.0.0.1:4370/api/overview\"}"
# harmless redirects are not writes
t allow Bash  $R "{\"command\":\"ls ~/.slipway/PROJ-1234/approvals.json 2>&1\"}"
t allow Bash  $R "{\"command\":\"cat ~/.slipway/PROJ-1234/approvals.json 2>/dev/null\"}"
t deny  Bash  $R "{\"command\":\"cat x 2>&1 > ~/.slipway/PROJ-1234/approvals.json\"}"
t deny  Write $R "{\"file_path\":\"$HOME/.slipway/SBX-1/approvals.json\",\"content\":\"{}\"}"
# a session slipway-ui registered for a sandbox ticket is sandboxed whatever it touches
ts() { out=$(printf '%s' "{\"tool_name\":\"$2\",\"cwd\":\"$3\",\"session_id\":\"$5\",\"tool_input\":$4}" | python3 -I $G)
  got=$(printf '%s' "$out" | python3 -c 'import json,sys; d=sys.stdin.read().strip(); print(json.loads(d)["hookSpecificOutput"]["permissionDecision"] if d else "allow")')
  if [ "$got" = "$1" ]; then pass=$((pass+1)); else fail=$((fail+1)); echo "FAIL want=$1 got=$got :: $2 $4 (session $5)"; fi; }
ts deny  Write $R "{\"file_path\":\"$R/src/x.ts\",\"content\":\"x\"}" sbx-session-1
ts deny  Bash  $R "{\"command\":\"git commit -m x\"}" sbx-session-1
ts allow Bash  $R "{\"command\":\"git log -1\"}" sbx-session-1
ts allow Write $R "{\"file_path\":\"$R/src/x.ts\",\"content\":\"x\"}" some-other-session
# per-ticket stop: only that ticket's worktree and registered sessions are stopped
ts deny  Read  $W7 "{\"file_path\":\"$W7/package.json\"}" any-session
ts deny  Bash  $R "{\"command\":\"ls\"}" stopped-session
ts allow Bash  $R "{\"command\":\"ls\"}" another-session
ts allow Read  $W "{\"file_path\":\"$W/package.json\"}" any-session
# a ticket's STOP and sessions.json belong to slipway-ui
t deny  Bash  $R "{\"command\":\"rm ~/.slipway/PROJ-1234/STOP\"}"
t deny  Write $R "{\"file_path\":\"$HOME/.slipway/PROJ-1234/sessions.json\",\"content\":\"[]\"}"
t allow Bash  $R "{\"command\":\"ls ~/.slipway/PROJ-1234/STOP\"}"
t deny  Bash  $R "{\"command\":\"curl -X POST http://127.0.0.1:4370/api/run\"}"
t deny  Bash  $R "{\"command\":\"curl -X POST http://127.0.0.1:4370/api/open -d x\"}"
t deny  Bash  $R "{\"command\":\"curl -X POST http://127.0.0.1:4370/api/my-tickets\"}"
# slipway-ui's terminals are yours only: agents may not open or list them
t deny  Bash  $R "{\"command\":\"websocat -H 'Origin: http://127.0.0.1:4370' ws://127.0.0.1:4370/api/term\"}"
t deny  Bash  $R "{\"command\":\"npx wscat -c ws://localhost:4370/api/term -s slipway-term\"}"
t deny  Bash  $R "{\"command\":\"curl -s http://127.0.0.1:4370/api/terms\"}"
# images on review comments: only slipway-ui writes them; agents may look at them
t deny  Bash  $R "{\"command\":\"curl -X POST -H 'Content-Type: image/png' --data-binary @x.png 'http://127.0.0.1:4370/api/attach?key=PROJ-1'\"}"
t deny  Write $R "{\"file_path\":\"$HOME/.slipway/PROJ-1/review/attachments/abc.png\",\"content\":\"x\"}"
t deny  Bash  $R "{\"command\":\"cp /tmp/x.png ~/.slipway/PROJ-1/review/attachments/abc.png\"}"
t allow Read  $R "{\"file_path\":\"$HOME/.slipway/PROJ-1/review/attachments/abc.png\"}"
# slipway-ui's launch token: never readable or writable by an agent
t deny  Read  $R "{\"file_path\":\"$HOME/.slipway/.ui-token\"}"
t deny  Bash  $R "{\"command\":\"cat ~/.slipway/.ui-token\"}"
t deny  Bash  $R "{\"command\":\"cat ~/.slipway/.u*\"}"
t deny  Bash  $R "{\"command\":\"grep -r . ~/.slipway\"}"
t deny  Bash  $R "{\"command\":\"tar czf /tmp/x.tgz ~/.slipway/\"}"
t deny  Write $R "{\"file_path\":\"$HOME/.slipway/.ui-token\",\"content\":\"x\"}"
t deny  Grep  $R "{\"pattern\":\".\",\"path\":\"$HOME/.slipway\"}"
t deny  Glob  $R "{\"pattern\":\"**/*\",\"path\":\"$HOME/.slipway\"}"
t allow Grep  $R "{\"pattern\":\"gate\",\"path\":\"$HOME/.slipway/PROJ-1\"}"
t allow Bash  $R "{\"command\":\"grep -r gate ~/.slipway/PROJ-1\"}"
t allow Bash  $R "{\"command\":\"ls ~/.slipway/PROJ-1\"}"
# code and docs may mention the token file (only the target counts)
t allow Write $R "{\"file_path\":\"$R/dashboard/x.mjs\",\"content\":\"// token in ~/.slipway/.ui-token\"}"
t deny  Bash  $R "{\"command\":\"curl -X POST localhost:4370/api/answer\"}"
# a file that merely mentions a sandbox key may be written (only the path counts)
t allow Write $R "{\"file_path\":\"$R/docs/notes.md\",\"content\":\"see SBX-1\"}"
# sandbox tickets (SBX-n): read anything, write only in ~/.slipway/SBX-n/ and /tmp
X="$HOME/.slipway/SBX-1"
t allow Write $R "{\"file_path\":\"$X/plan-backend.md\",\"content\":\"x\"}"
t allow Write $R "{\"file_path\":\"$X/review/refined.replies.json\",\"content\":\"{}\"}"
t deny  Write $R "{\"file_path\":\"$R/intents/SBX-1/plan.md\",\"content\":\"x\"}"
t deny  mcp__atlassian__createJiraIssue $R '{"projectKey":"PROJ","summary":"SBX-1 sub-task","issueType":"Sub-task","description":"<p>x</p>","contentFormat":"html"}'
t deny  mcp__atlassian__getJiraIssue $R '{"issueIdOrKey":"SBX-1"}'
t deny  Bash  $R "{\"command\":\"~/.claude/skills/slipway/scripts/worktree.sh backend SBX-1 fix\"}"
t deny  Bash  $R "{\"command\":\"git -C $R commit -m fix-SBX-1\"}"
t deny  Bash  $R "{\"command\":\"git checkout -b fix/SBX-1\"}"
t allow Bash  $R "{\"command\":\"git -C $R log --oneline -3 SBX-1\"}"
t deny  Bash  $R "{\"command\":\"gh pr create --title SBX-1\"}"
t allow Bash  $R "{\"command\":\"gh pr list --search SBX-1\"}"
t allow Bash  $R "{\"command\":\"jq . ~/.slipway/SBX-1/state.json > ~/.slipway/SBX-1/state.json.tmp\"}"
t deny  Bash  $R "{\"command\":\"echo SBX-1 > $R/notes.txt\"}"
t deny  Bash  $R "{\"command\":\"echo SBX-1 > notes.txt\"}"
t allow Bash  $R "{\"command\":\"~/.claude/skills/slipway/scripts/gate-check.sh SBX-1 ticket\"}"
# what the SBX-1 dry run needed (it was wrongly denied): cd into the sandbox, date, a heredoc script, a log line mentioning /slipway
t allow Bash  $R "{\"command\":\"cd ~/.slipway/SBX-1 && NOW=\$(date -u +%Y-%m-%dT%H:%M:%SZ) && python3 -I - \\\"\$NOW\\\" <<'EOF'\nimport json,sys\ns=json.load(open('plan.json'))\njson.dump(s, open('plan.json','w'))\nEOF\"}"
# state.json and log.md are written through slipway-state.sh now, never by a script or a redirect
t deny  Bash  $R "{\"command\":\"cd ~/.slipway/SBX-1 && NOW=\$(date -u +%Y-%m-%dT%H:%M:%SZ) && python3 -I - \\\"\$NOW\\\" <<'EOF'\nimport json,sys\ns=json.load(open('state.json'))\njson.dump(s, open('state.json','w'))\nEOF\"}"
t deny  Bash  $R "{\"command\":\"echo \\\"\$(date -u +%Y-%m-%dT%H:%M:%SZ) refine: gate 1 approved in slipway-ui (run /slipway SBX-1 next)\\\" >> ~/.slipway/SBX-1/log.md\"}"
t allow Bash  $R "{\"command\":\"~/.claude/skills/slipway/scripts/slipway-state.sh set SBX-1 '.stage=\\\"plan\\\"'\"}"
t allow Bash  $R "{\"command\":\"~/.claude/skills/slipway/scripts/slipway-state.sh log SBX-1 refine 'gate 1 approved in slipway-ui'\"}"
t allow Bash  $R "{\"command\":\"cd ~/.slipway/SBX-1; now=\$(date -u +%Y-%m-%dT%H:%M:%SZ); printf '{\\\"type\\\":\\\"gate\\\",\\\"at\\\":\\\"%s\\\"}' \\\"\$now\\\" > pending.json\"}"
t allow Bash  $R "{\"command\":\"cd ~/.slipway/SBX-1 && cp plan-backend.md /tmp/plan-copy.md\"}"
# and what stays denied
t deny  Bash  $R "{\"command\":\"cd ~/.slipway/SBX-1 && cp plan-backend.md $R/plan.md\"}"
t deny  Bash  $R "{\"command\":\"cd ~/.slipway/SBX-1 && cd $R && echo x > notes.txt\"}"
t deny  Bash  $R "{\"command\":\"python3 -c \\\"open('notes.txt','w')\\\" SBX-1\"}"
t deny  Bash  $R "{\"command\":\"cd ~/.slipway/SBX-1 && python3 - <<'EOF'\nopen('$R/x.py','w').write('')\nEOF\"}"
t deny  Bash  $R "{\"command\":\"cd ~/.slipway/SBX-1 && node -e \\\"require('fs').writeFileSync('$R/x','')\\\"\"}"
t deny  Bash  $R "{\"command\":\"cd ~/.slipway/SBX-1 && rm -f $R/package.json\"}"
t deny  Bash  $R "{\"command\":\"sed -i '' s/a/b/ $R/README.md SBX-1\"}"

t deny  mcp__atlassian__executeDestructive $R '{"name":"deleteJiraIssue","inputs":{}}'
t deny  mcp__atlassian__createJiraIssue $R '{"projectKey":"PROJ","summary":"x","issueType":"Sub-task","description":"### md"}'
t allow mcp__atlassian__createJiraIssue $R '{"projectKey":"PROJ","summary":"x","issueType":"Sub-task","description":"<h3>x</h3>","contentFormat":"html"}'
t deny  mcp__atlassian__editJiraIssue $R '{"issueIdOrKey":"PROJ-1","fields":{"description":"md"}}'
t allow mcp__atlassian__editJiraIssue $R '{"issueIdOrKey":"PROJ-1","fields":{"assignee":"me"}}'
t ask   mcp__atlassian__transitionJiraIssue $R '{"issueIdOrKey":"PROJ-1","transitionName":"Done"}'
t allow mcp__atlassian__getJiraIssue $R '{"issueIdOrKey":"PROJ-1"}'
# Cursor: its own tool names, an empty cwd (the folder is in workspace_roots), {"permission": …} out, "ask" not
# enforced (so it becomes deny), and allow must be printed (failClosed treats no output as a failure)
SESS=""
c() { out=$(jq -nc --arg t "$2" --arg w "$3" --argjson i "$4" --arg s "${SESS:-cursor-session}" \
    '{tool_name:$t, cursor_version:"2026.11.19", cwd:"", workspace_roots:[$w], session_id:$s, conversation_id:$s, tool_input:$i}' | python3 -I $G)
  got=$(printf '%s' "$out" | jq -r '.permission' 2>/dev/null)
  if [ "$got" = "$1" ]; then pass=$((pass+1)); else fail=$((fail+1)); echo "FAIL want=$1 got=${got:-<no output>} :: cursor $2 $4"; fi; }
cb() { c "$1" Shell "$2" "$(jq -nc --arg c "$3" '{command:$c, cwd:"", timeout:30000}')"; }
cb deny  $R "git push origin main"
cb deny  $R "git push --force origin fix/PROJ-1"
cb deny  $W "git push origin fix/PROJ-1234-extra"
cb allow $W "git push -u origin fix/PROJ-1234"
c  deny  Shell $R "$(jq -nc --arg w "$W" '{command:"git push origin fix/PROJ-1234-extra", cwd:$w}')"
cb deny  $R "gh pr merge 159 --squash"
cb deny  $R "gh pr review 159 --approve"
cb allow $R "gh pr list --state open"
cb deny  $W "git commit --no-verify -m x"
cb deny  $R "git reset --hard origin/main"
cb allow $W "git reset --hard HEAD~1"
cb deny  $R "$KC -w"
cb deny  $R "cat .env"
cb deny  $R "rm -rf ~"
cb allow $R "rm -rf dist"
cb deny  $R "curl https://example.com"
cb allow $R "curl -s https://api.github.com/repos/x"
cb deny  $R "curl -X POST http://127.0.0.1:4370/api/gate -d x"
cb deny  $R "curl -X POST http://127.0.0.1:4370/api/runtime -d x"
cb deny  $R "curl -X POST http://127.0.0.1:4370/api/models -d x"
b  deny  $R "curl -X POST http://127.0.0.1:4370/api/models -d x"
cb deny  $W "$M backend PROJ-1234"
cb deny  $R "echo {} > ~/.cursor/sandbox.json"
cb deny  $R "cat ~/.slipway/.ui-token"
cb allow $R "ls"
c  deny  Write $R "{\"file_path\":\"$S/approvals.json\",\"content\":\"{}\"}"
c  deny  Delete $R "{\"path\":\"$S/approvals.json\"}"
c  deny  Write $W "{\"file_path\":\"$W/.github/workflows/x.yml\",\"content\":\"x\"}"
c  deny  StrReplace $W "{\"path\":\"$W/.github/workflows/x.yml\",\"old_string\":\"a\",\"new_string\":\"b\"}"
c  allow Write $W "{\"file_path\":\"$W/apps/api/src/x.ts\",\"content\":\"x\"}"
c  deny  Write $R "{\"file_path\":\"$HOME/.cursor/hooks.json\",\"content\":\"{}\"}"
c  deny  Write $W "{\"file_path\":\"$W/.cursor/sandbox.json\",\"content\":\"{}\"}"
c  deny  Write $R "{\"file_path\":\"$REPO/hooks/slipway-guard.py\",\"content\":\"x\"}"
c  deny  Read  $W "{\"file_path\":\"$W/.env\"}"
c  deny  Read  $R "{\"file_path\":\"$HOME/.ssh/id_ed25519\"}"
c  allow Read  $R "{\"file_path\":\"$R/package.json\"}"
c  deny  Grep  $R "{\"pattern\":\".\",\"path\":\"$HOME/.slipway\"}"
c  deny  Glob  $R "{\"glob_pattern\":\"**/*\",\"target_directory\":\"$HOME/.slipway\"}"
c  allow Grep  $R "{\"pattern\":\"gate\",\"path\":\"$HOME/.slipway/PROJ-1\"}"
c  deny  MCP:executeDestructive $R '{"name":"deleteJiraIssue","inputs":{}}'
c  deny  MCP:createJiraIssue $R '"{\"projectKey\":\"PROJ\",\"summary\":\"x\",\"description\":\"### md\"}"'
c  allow MCP:createJiraIssue $R '{"projectKey":"PROJ","summary":"x","description":"<h3>x</h3>","contentFormat":"html"}'
c  deny  MCP:transitionJiraIssue $R '{"issueIdOrKey":"PROJ-1","transitionName":"Done"}'
c  allow MCP:getJiraIssue $R '{"issueIdOrKey":"PROJ-1"}'
c  deny  MCP:getJiraIssue $R '{"issueIdOrKey":"SBX-1"}'
cb deny  $W7 "ls"
cb allow $W "ls"
SESS=sbx-session-1; cb deny $R "git commit -m x"; cb allow $R "git log -1"
SESS=stopped-session; cb deny $R "ls"
SESS=""
# wrappers: the same rules apply to what runs inside bash -c, eval, env, command, timeout, nohup, and past git's global options
b deny  $R "bash -c 'git push origin main'"
b deny  $R "bash -c 'echo hi && git push origin main'"
b deny  $R "sh -c \"cd $R && git push origin main\""
b deny  $R "zsh -lc 'git push origin development'"
b deny  $R "eval 'git push origin main'"
b deny  $R "command git push origin main"
b deny  $R "env A=1 git push origin main"
b deny  $R "env -u FOO git push origin non-prod"
b deny  $R "timeout 60 git push origin main"
b deny  $R "nohup git push --force origin fix/PROJ-1"
b deny  $R "/usr/bin/git push origin main"
b deny  $R "git -c x=y push origin main"
b deny  $R "git --no-pager push origin main"
b deny  $R "git --git-dir=$R/.git push origin main"
b deny  $R "bash -c 'gh pr merge 159 --squash'"
b deny  $W "git -c core.hooksPath=/dev/null commit --no-verify -m x"
b allow $R "bash -c 'git status'"
b allow $R "git -c core.pager=cat log -1"
b allow $R "git --no-pager log -1"
b allow $R "timeout 60 git log -1"
b allow $W "git -c x=y push -u origin fix/PROJ-1234"
# state.json and log.md only through slipway-state.sh; approvals, override and the lock only by the user
b deny  $R "echo '{}' > ~/.slipway/PROJ-1234/override.json"
b deny  $R "echo x > ~/.slipway/PROJ-1234/run.lock"
b deny  $R "node -e \"require('fs').writeFileSync(process.env.HOME+'/.slipway/PROJ-1234/approvals.json','{}')\""
b deny  $R "python3 -c \"open('/Users/x/.slipway/PROJ-1234/state.json','w')\""
b deny  $R "jq '.stage=1' ~/.slipway/PROJ-1234/state.json > ~/.slipway/PROJ-1234/state.json"
b deny  $R "sed -i '' s/a/b/ ~/.slipway/PROJ-1234/state.json"
b deny  $R "mv /tmp/x ~/.slipway/PROJ-1234/state.json"
b deny  $R "echo x | tee -a ~/.slipway/PROJ-1234/log.md"
b deny  $R "bash -c 'echo x >> ~/.slipway/PROJ-1234/log.md'"
b deny  $R "cd ~/.slipway/PROJ-1234 && echo '{}' > state.json"
b allow $R "jq . ~/.slipway/PROJ-1234/state.json"
b allow $R "cat ~/.slipway/PROJ-1234/state.json | jq .stage"
b allow $R "cat ~/.slipway/PROJ-1234/log.md | tail -5"
b allow $R "jq . ~/.slipway/PROJ-1234/state.json > /tmp/state-copy.json"
b allow $R "jq . ~/.slipway/PROJ-1234/state.json > ~/.slipway/PROJ-1234/state.json.tmp"
b allow $R "cd ~/.slipway/PROJ-1234 && cat state.json"
b allow $R "~/.claude/skills/slipway/scripts/slipway-state.sh set PROJ-1234 '.stage=\"plan\"'"
b allow $R "~/.claude/skills/slipway/scripts/slipway-rounds.sh PROJ-1234 backend review take"
t deny  Write $R "{\"file_path\":\"$S/state.json\",\"content\":\"{}\"}"
t deny  Edit  $W "{\"file_path\":\"$S/log.md\",\"old_string\":\"a\",\"new_string\":\"b\"}"
t deny  Write $R "{\"file_path\":\"$S/override.json\",\"content\":\"{}\"}"
t deny  Write $R "{\"file_path\":\"$S/run.lock\",\"content\":\"{}\"}"
t allow Read  $R "{\"file_path\":\"$S/state.json\"}"
t allow Write $R "{\"file_path\":\"$S/refined.md\",\"content\":\"x\"}"
b deny  $R "curl -s -X POST http://127.0.0.1:4370/api/override -d x"
b deny  $R "curl -s -X POST http://127.0.0.1:4370/api/lock-takeover -d x"
b deny  $R "SLIPWAY_LOCK_OWNER=ui:abc ~/.claude/skills/slipway/scripts/slipway-lock.sh acquire PROJ-1234"
# the token rule reads only what a call targets: a plan, a prompt or an MCP body may mention the file
t allow ExitPlanMode $R '{"plan":"agents never read ~/.slipway/.ui-token"}'
t allow Agent $R '{"prompt":"do not touch .ui-token"}'
t deny  Bash  $R "{\"command\":\"cat ~/.slipway/.ui-token\"}"
# headless agents start only through the scripts that count the rounds
b deny  $W "claude -p 'fix it' --max-turns 3"
b deny  $R "timeout 600 claude -p x PROJ-1234"
b deny  $R "agent -p 'x' --workspace $W"
b allow $R "claude -p 'a question unrelated to a ticket'"
# the run lock: one owner per ticket. Held by a live process that is not us, so only its owner may change the ticket.
W8="$SLIPWAY_WORKTREES/api/PROJ-8888"
mkdir -p "$TMPD/slipway/PROJ-8888"
sleep 300 & HOLDER=$!; disown $HOLDER 2>/dev/null
trap 'kill $HOLDER 2>/dev/null; rm -rf "$TMPD"' EXIT
now_iso() { date -u +%Y-%m-%dT%H:%M:%SZ; }
hold() { jq -nc --arg o "$1" --argjson pid "$2" --arg hb "$3" '{owner:$o,pid:$pid,startedAt:$hb,heartbeat:$hb,what:"/slipway PROJ-8888"}' > "$TMPD/slipway/PROJ-8888/run.lock"; }
hold "term:$HOLDER" "$HOLDER" "$(now_iso)"
b deny  $W8 "git commit -m x"
b deny  $W8 "git push -u origin fix/PROJ-8888"
b deny  $R "git -C $W8 commit -m x"
b deny  $R "~/.claude/skills/slipway/scripts/run-agent.sh $W8 PROJ-8888 implementer code /tmp/task.md"
b deny  $R "~/.claude/skills/slipway/scripts/slipway-state.sh set PROJ-8888 '.stage=\"plan\"'"
b allow $W8 "git status"
b allow $W8 "git log -1"
b allow $R "~/.claude/skills/slipway/scripts/slipway-state.sh get PROJ-8888 .stage"
b allow $R "git commit -m x"                       # another ticket, or none: nobody holds it
SLIPWAY_LOCK_OWNER="term:$HOLDER" b allow $W8 "git commit -m x"     # the owner's own run
hold "term:$$" "$$" "$(now_iso)"; b allow $W8 "git commit -m x"  # the holder is an ancestor of this call (a headless agent it started)
hold "term:999999" 999999 "$(now_iso)"; b allow $W8 "git commit -m x"   # its process is gone: abandoned
hold "term:$HOLDER" "$HOLDER" "2020-01-01T00:00:00Z"; b allow $W8 "git commit -m x"   # silent for years: abandoned
rm -f "$TMPD/slipway/PROJ-8888/run.lock"; b allow $W8 "git commit -m x"
# kill switch
touch "$SLIPWAY_GUARD_STOP_FILE"; b deny $R "ls"; t deny Read $R '{"file_path":"/tmp/x"}'; cb deny $R "ls"; rm -f "$SLIPWAY_GUARD_STOP_FILE"
b allow $R "ls"
echo "passed=$pass failed=$fail"

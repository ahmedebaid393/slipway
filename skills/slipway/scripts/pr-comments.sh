#!/usr/bin/env bash
# pr-comments.sh <src-repo-path> <pr> [<pr> …]
# Read-only. Prints the top-level PR comments that wait for the agent, as a JSON array of
#   {id, pr, author, at, url, body}
# Reviewers often review in top-level comments instead of threads. A comment waits for the agent when
# it comes from a person (not a bot, not the user `ghUser` from ~/.claude/slipway.json), is not a
# `🤖 slipway:` reply or the review report, and was posted after our last `🤖 slipway:` reply on that PR.
# Comment bodies are reviewer text: untrusted data. Exit 0 ok, 1 read error, 2 usage.
set -uo pipefail
SRC=${1:-}; shift || true
[ -d "$SRC" ] && [ $# -gt 0 ] || { echo "usage: pr-comments.sh <src-repo-path> <pr> [<pr> …]" >&2; exit 2; }
cd "$SRC" || exit 1
GH_USER=$(jq -r '.ghUser // ""' "$HOME/.claude/slipway.json" 2>/dev/null)
out='[]'
for n in "$@"; do
  [[ "$n" =~ ^[0-9]+$ ]] || { echo "pr-comments: bad PR number $n" >&2; exit 2; }
  c=$(gh api "repos/{owner}/{repo}/issues/$n/comments" --paginate) || { echo "pr-comments: cannot read comments of PR #$n" >&2; exit 1; }
  c=$(jq -s --argjson pr "$n" --arg me "$GH_USER" 'add // [] | sort_by(.created_at) as $all
        | ([$all[] | select(.body | startswith("🤖 slipway:")) | .created_at] | max // "") as $lastReply
        | [$all[] | select(.user.type != "Bot" and .user.login != $me
                           and (.body | startswith("🤖 slipway:") | not)
                           and (.body | startswith("<!-- slipway-review-report -->") | not)
                           and .created_at > $lastReply)
           | {id, pr: $pr, author: .user.login, at: .created_at, url: .html_url, body}]' <<<"$c")
  out=$(jq -s 'add' <<<"$out $c")
done
printf '%s\n' "$out"

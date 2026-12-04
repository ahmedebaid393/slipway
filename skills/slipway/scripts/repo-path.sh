#!/usr/bin/env bash
# repo-path.sh <repo>|worktrees -> path on this machine (from repos[] and worktrees in ~/.claude/slipway.json)
. "$(dirname "${BASH_SOURCE[0]}")/slipway-config.sh"
case "${1:-}" in
  worktrees) echo "$SLIPWAY_WORKTREES" ;;
  *)
    slipway_is_repo "${1:-}" || { echo "repo-path: use worktrees or one of: $(slipway_repo_names | tr '\n' ' ')" >&2; exit 2; }
    p=$(slipway_repo_path "$1")
    [ -n "$p" ] || { echo "repo-path: no path for $1" >&2; exit 2; }
    echo "$p" ;;
esac

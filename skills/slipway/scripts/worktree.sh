#!/usr/bin/env bash
# worktree.sh <repo> <PROJ-MAIN> <fix|feat>
# Creates (or reuses) <worktrees>/<repo>/<PROJ-MAIN> (paths from ~/.claude/slipway.json) on branch <type>/<PROJ-MAIN>
# from origin/<merge target> (the last of branches.targets, default main).
# Never touches the main checkout's working tree or current branch. On a fresh worktree it runs the repo profile's
# setup() if there is one (e.g. npm ci, installing git hooks, copying a local env file: the profile decides).
# Writes the Cursor sandbox file <worktree>/.cursor/sandbox.json (slipway_cursor_sandbox). Prints the worktree path.
set -euo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/slipway-key.sh"
REPO=$1; MAIN=$2; TYPE=$3
[[ "$MAIN" =~ $SLIPWAY_TICKET_RE ]] || { echo "worktree: bad key $MAIN" >&2; exit 2; }
[[ "$TYPE" =~ ^(fix|feat)$ ]] || { echo "worktree: type must be fix|feat" >&2; exit 2; }
. "$(dirname "$0")/slipway-config.sh"
SRC=$("$(dirname "$0")/repo-path.sh" "$REPO")
BASE=$SLIPWAY_MERGE_TARGET
BRANCH="$TYPE/$MAIN"
WT="$SLIPWAY_WORKTREES/$REPO/$MAIN"
if [ -d "$WT/.git" ] || [ -f "$WT/.git" ]; then
  cur=$(git -C "$WT" rev-parse --abbrev-ref HEAD)
  [ "$cur" = "$BRANCH" ] || { echo "worktree: $WT is on $cur, expected $BRANCH" >&2; exit 3; }
  slipway_cursor_sandbox "$WT" || { echo "worktree: cannot write $WT/.cursor/sandbox.json" >&2; exit 7; }
  echo "$WT"; exit 0
fi
mkdir -p "$(dirname "$WT")"
git -C "$SRC" fetch -q origin "$BASE"
if git -C "$SRC" ls-remote --exit-code --heads origin "$BRANCH" >/dev/null 2>&1; then
  git -C "$SRC" fetch -q origin "$BRANCH"
  if git -C "$SRC" show-ref --verify --quiet "refs/heads/$BRANCH"; then
    git -C "$SRC" worktree add -q "$WT" "$BRANCH"
  else
    git -C "$SRC" worktree add -q --track -b "$BRANCH" "$WT" "origin/$BRANCH"
  fi
elif git -C "$SRC" show-ref --verify --quiet "refs/heads/$BRANCH"; then
  # Local branch exists (e.g. checked out in your main checkout): git refuses a second checkout of it.
  if [ "$(git -C "$SRC" rev-parse --abbrev-ref HEAD)" = "$BRANCH" ]; then
    echo "worktree: $BRANCH is checked out in your main checkout $SRC; switch it away or push it first" >&2; exit 4
  fi
  git -C "$SRC" worktree add -q "$WT" "$BRANCH"
else
  git -C "$SRC" worktree add -q --no-track -b "$BRANCH" "$WT" "origin/$BASE"
fi
PROFILE=$(slipway_repo_profile "$REPO")
if [ -n "$PROFILE" ] && [ -f "$PROFILE" ]; then
  mkdir -p "$HOME/.slipway/logs"
  log="$HOME/.slipway/logs/setup-$REPO-$MAIN.log"
  # setup() runs in the new worktree with SRC (your checkout) and WT set
  ( cd "$WT" && export SRC WT && . "$PROFILE" && if declare -F setup >/dev/null; then setup; fi ) >"$log" 2>&1 \
    || { echo "worktree: the profile's setup() failed, see $log" >&2; exit 5; }
fi
slipway_cursor_sandbox "$WT" || { echo "worktree: cannot write $WT/.cursor/sandbox.json" >&2; exit 7; }
echo "$WT"

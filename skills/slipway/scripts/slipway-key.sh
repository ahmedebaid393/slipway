#!/usr/bin/env bash
# slipway-key.sh: the ticket-key rules, from `tracker` in ~/.claude/slipway.json. Source it.
#   SLIPWAY_TRACKER     jira | github
#   SLIPWAY_PROJECT     the Jira project key (tracker.jira.project, default PROJ), or GH for GitHub Issues
#   SLIPWAY_KEY_RE      ^(PROJ|SBX)-[0-9]+$   any ticket slipway handles (SBX = made-up rehearsal tickets, never in the tracker)
#   SLIPWAY_TICKET_RE   ^PROJ-[0-9]+$         a real ticket
#   SLIPWAY_BRANCH_RE   ^(fix|feat)/PROJ-[0-9]+$
# The same rule lives in dashboard/keys.mjs and hooks/slipway-guard.py; keep the three in step.
SLIPWAY_TRACKER=$(jq -r '.tracker.type // empty' "$HOME/.claude/slipway.json" 2>/dev/null || true)  # safe under set -e
if [ "$SLIPWAY_TRACKER" = github ]; then
  SLIPWAY_PROJECT=GH
else
  SLIPWAY_TRACKER=jira
  SLIPWAY_PROJECT=$(jq -r '.tracker.jira.project // empty' "$HOME/.claude/slipway.json" 2>/dev/null || true)
  [[ "$SLIPWAY_PROJECT" =~ ^[A-Z][A-Z0-9]{1,9}$ ]] || SLIPWAY_PROJECT=PROJ
fi
SLIPWAY_KEY_RE="^($SLIPWAY_PROJECT|SBX)-[0-9]+\$"
SLIPWAY_TICKET_RE="^$SLIPWAY_PROJECT-[0-9]+\$"
SLIPWAY_BRANCH_RE="^(fix|feat)/$SLIPWAY_PROJECT-[0-9]+\$"

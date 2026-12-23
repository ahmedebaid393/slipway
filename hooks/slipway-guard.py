#!/usr/bin/env -S python3 -I
"""PreToolUse guard for all Claude Code and Cursor sessions (registered in ~/.claude/settings.json, which Cursor
also loads, and in ~/.cursor/hooks.json with failClosed).

Deterministic safety net under the /slipway skills: a prompt can be ignored, this cannot.
- DENY  = never allowed, for any agent.
- ASK   = needs a human click (used outside /slipway worktrees, where you may legitimately want it).
- Inside /slipway worktrees (WT_ROOT) the ASK cases become DENY. In Cursor they always do: Cursor accepts "ask"
  from preToolUse but doesn't enforce it.
Cursor sends its own tool names (Shell, StrReplace, ...) and an empty cwd; from_cursor() maps them to Claude's.
Kill switch: while ~/.slipway/STOP exists, every tool call is denied (the emergency brake, terminal only).
Per-ticket stop: while ~/.slipway/<KEY>/STOP exists, calls for that ticket are denied: from its worktree, or from a
session Slipway registered for it in ~/.slipway/<KEY>/sessions.json. Other tickets and sessions carry on.
Human-only files: gate approvals and review comments that Slipway writes for the user
(~/.slipway/PROJ-x/approvals.json, ~/.slipway/PROJ-x/review/<doc>.json) are never written by an agent, and agents
never call Slipway's write API. Agents answer comments in review/<doc>.replies.json instead.
Sandbox tickets (SBX-<n>, never a Jira key): any call that names one may read, but may not write anywhere except
~/.slipway/SBX-<n>/ and /tmp: no git or GitHub writes, no Jira, no worktrees, no headless agents, no merges.
"""
from __future__ import annotations

import os
import sys

# python3 -I strips the script directory from sys.path; resolve symlinks so ~/.claude/hooks/slipway-guard.py finds guard_lib/
_SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from guard_lib.cursor_map import from_cursor
from guard_lib.rules_git import git_strip
from guard_lib.rules_policy import _ancestors
from guard_lib.rules_policy import check_lock as _rules_check_lock
from guard_lib.runner import run_entrypoint
from guard_lib.runner import run_main as main
from guard_lib.shell_parse import drop_prefix, segments, split_commands


def check_lock(cmd: str, cwd: str) -> None:
    """Wrapper so callers patching slipway_guard._ancestors affect check_lock."""
    _rules_check_lock(cmd, cwd, ancestors_fn=_ancestors)


__all__ = [
    "_ancestors",
    "check_lock",
    "drop_prefix",
    "from_cursor",
    "git_strip",
    "main",
    "segments",
    "split_commands",
]


if __name__ == "__main__":
    run_entrypoint()

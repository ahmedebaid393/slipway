"""Protected file, secret, state, and UI-token rules for slipway-guard."""
from __future__ import annotations

import os
import re
import sys
from typing import Any

from .config import (
    BARE_FILES,
    HOME,
    HUMAN_ONLY,
    OWNED_FILES,
    PROTECTED_EDIT_PATHS,
    PURE_READ,
    RECURSIVE_READ,
    SECRET_PATHS,
    STATE_FILES,
    STATE_MSG,
    TICKET_DIR,
    TOKEN_ANCESTORS,
    UI_TOKEN,
    is_tracked_env,
)
from .output import decide, escalate, in_slipway
from .shell_parse import is_shell_c, resolve_path, segments, write_targets


def check_protected_writes(cmd: str, cwd: str) -> None:
    """state.json and log.md only through slipway state (or legacy slipway-state.sh); approvals, override and the run
    lock only by the user in Slipway. Follows `cd`, looks inside `bash -c` and heredoc scripts, and lets plain reads through."""
    workdir = cwd or os.getcwd()
    for args in segments(cmd):
        prog = os.path.basename(args[0])
        if prog == "cd":
            workdir = resolve_path(workdir, args[1]) if len(args) > 1 else HOME
            continue
        for target in write_targets(args, workdir):
            if HUMAN_ONLY.search(target):
                decide("deny", "shell write to an approvals, override, lock or review-comments file: only you write those, in Slipway")
            if STATE_FILES.search(target):
                decide("deny", STATE_MSG)
        joined = " ".join(args)
        is_sort_o = prog == "sort" and any(a == "-o" or a.startswith(("-o", "--output")) for a in args[1:])
        has_subst = "$(" in joined or "`" in joined
        if (prog in PURE_READ and not is_sort_o and not has_subst) or prog == "eval" or is_shell_c(args):
            continue  # a read, or a shell whose -c string was already checked on its own
        if (
            OWNED_FILES.search(joined)
            or HUMAN_ONLY.search(joined)
            or (TICKET_DIR.search(os.path.abspath(workdir)) and BARE_FILES.search(joined))
        ):
            decide(
                "deny",
                "a command or script naming state.json, log.md, approvals.json, override.json, STOP, sessions.json, or run.lock may not run: "
                "use slipway state for state and log; approvals and overrides are yours, in Slipway",
            )


def check_file(tool: str, path: str, slipway: bool, cwd: str | None = None) -> None:
    candidates = [path]
    if path:
        try:
            full = os.path.realpath(os.path.expanduser(path))
            if full != path:
                candidates.append(full)
        except OSError:
            pass
    for p in candidates:
        if tool != "Read" and HUMAN_ONLY.search(p):
            decide("deny", f"{tool} on {path}: approvals, overrides, the run lock and review comments are written only by you, in Slipway")
        if tool != "Read" and STATE_FILES.search(p):
            decide("deny", f"{tool} on {path}: {STATE_MSG}")
        if any(pat.search(p) for pat in SECRET_PATHS) and not is_tracked_env(p, cwd):
            escalate(slipway, f"{tool} on a secrets file {path}")
        if tool != "Read" and any(pat.search(p) for pat in PROTECTED_EDIT_PATHS):
            escalate(slipway or in_slipway(p), f"{tool} on protected path {path}")


_SECRET_SEARCH_RE = re.compile(
    r"(^|[\s/'\"*,])(\.env(\b|[.*?\[])|\.envrc|\.npmrc|\.netrc|\.git-credentials|\.ui-token|\.(ssh|aws)(/|\b))",
    re.IGNORECASE,
)


def check_search(tool: str, tin: dict[str, Any], cwd: str, slipway: bool) -> None:
    """Block Grep/Glob targeting secret paths or secret filename globs."""
    raw_path = str(tin.get("path") or cwd or "")
    expanded = os.path.expanduser(raw_path)
    abs_p = os.path.abspath(expanded if os.path.isabs(expanded) else os.path.join(cwd, expanded))
    candidates = [abs_p]
    try:
        real_p = os.path.realpath(abs_p)
        if real_p != abs_p:
            candidates.append(real_p)
    except OSError:
        pass
    for p in candidates:
        if any(pat.search(p) for pat in SECRET_PATHS) and not is_tracked_env(p, cwd):
            escalate(slipway or in_slipway(p), f"{tool} on a secrets path {raw_path}")
    for key_name in ("glob", "pattern"):
        val = str(tin.get(key_name) or "")
        if val and _SECRET_SEARCH_RE.search(val):
            # Allow explicit exact approved template globs only if no wildcard
            if not any(c in val for c in "*?[") and is_tracked_env(val, cwd):
                continue
            escalate(slipway, f"{tool} {key_name} targeting secrets ({val})")


def _fold_token_path(p: str) -> str:
    return p.lower() if sys.platform == "darwin" else p


def check_ui_token(tool: str, tin: dict[str, Any], cwd: str) -> None:
    """Agents never read or change Slipway's launch token. It is what lets the page's buttons act."""
    if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit", "Read"):
        raw_t = str(tin.get("file_path") or tin.get("notebook_path") or "")
        target = raw_t
        if raw_t:
            try:
                resolved = os.path.realpath(os.path.join(cwd or "", os.path.expanduser(raw_t)))
                if resolved != raw_t:
                    target = f"{raw_t} {resolved}"
            except OSError:
                pass
    elif tool in ("Grep", "Glob"):
        target = " ".join(str(tin.get(k) or "") for k in ("path", "pattern", "glob"))
    elif tool == "Bash":
        target = str(tin.get("command") or "")
    else:
        target = ""
    if UI_TOKEN.search(target):
        decide("deny", "Slipway's launch token (~/.slipway/.ui-token) is yours only")
    if tool in ("Grep", "Glob"):
        ancestors = {_fold_token_path(a) for a in TOKEN_ANCESTORS}
        raw_root = os.path.join(cwd, os.path.expanduser(str(tin.get("path") or cwd)))
        for cand in (os.path.abspath(raw_root), os.path.realpath(raw_root)):
            if _fold_token_path(cand) in ancestors:
                decide("deny", "searching all of ~/.slipway (or ~) would read Slipway's launch token; search a ticket folder instead")
    if tool == "Bash" and RECURSIVE_READ.search(tin.get("command", "")):
        decide("deny", "a recursive read of ~/.slipway (or ~) would include Slipway's launch token; name a ticket folder instead")

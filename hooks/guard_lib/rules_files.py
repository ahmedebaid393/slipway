"""Protected file, secret, state, and UI-token rules for slipway-guard."""
from __future__ import annotations

import os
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
        if prog in PURE_READ or prog == "eval" or is_shell_c(args):
            continue  # a read, or a shell whose -c string was already checked on its own
        if OWNED_FILES.search(" ".join(args)) or (TICKET_DIR.search(os.path.abspath(workdir)) and BARE_FILES.search(" ".join(args))):
            decide(
                "deny",
                "a command or script naming state.json, log.md, approvals.json, override.json or run.lock may not run: "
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


def check_ui_token(tool: str, tin: dict[str, Any], cwd: str) -> None:
    """Agents never read or change Slipway's launch token. It is what lets the page's buttons act."""
    # what the call reads or writes, never the content it writes (code and docs may mention the file)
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
        target = ""  # free text (a plan, an agent prompt, an MCP body) may mention the file: it reads nothing
    if UI_TOKEN.search(target):
        decide("deny", "Slipway's launch token (~/.slipway/.ui-token) is yours only")
    if tool in ("Grep", "Glob"):
        root = os.path.abspath(os.path.join(cwd, os.path.expanduser(tin.get("path") or cwd)))
        if root in TOKEN_ANCESTORS:
            decide("deny", "searching all of ~/.slipway (or ~) would read Slipway's launch token; search a ticket folder instead")
    if tool == "Bash" and RECURSIVE_READ.search(tin.get("command", "")):
        decide("deny", "a recursive read of ~/.slipway (or ~) would include Slipway's launch token; name a ticket folder instead")

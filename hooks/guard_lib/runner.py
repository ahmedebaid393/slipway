"""Main dispatch and Bash rule orchestration for slipway-guard."""
from __future__ import annotations

import json
import os
import re
import sys

from . import output
from .config import (
    ALLOWED_HOSTS,
    BASH_GUARDED,
    BASH_WRITE,
    HARMLESS_REDIRECT,
    HUMAN_ONLY,
    KEY_IN,
    LOCK_TAKEOVER_CMD,
    MERGE_CMD,
    SLIPWAY_UI_WRITE_API,
    STOP_FILE,
    WT_ROOT,
    is_tracked_env,
)
from .cursor_map import from_cursor
from .output import allow, decide, escalate, in_slipway
from .rules_files import check_file, check_protected_writes, check_ui_token
from .rules_git import check_gh, check_git
from .rules_mcp import check_atlassian
from .rules_policy import check_lock, check_sandbox, stopped_ticket
from .shell_parse import segments


def check_bash(cmd: str, cwd: str, slipway: bool) -> None:
    if re.search(r"security\s+find-(generic|internet)-password[^|;&]*\s-w", cmd):
        decide("deny", "reading Keychain secrets is reserved for the apiKeyHelper")
    if re.search(r"\bSLIPWAY_LOCK_(OWNER|PID)=", cmd):
        decide("deny", "an agent never sets the run lock's owner")
    if LOCK_TAKEOVER_CMD.search(cmd):
        decide("deny", "taking over a live run lock is reserved for the user in Slipway")
    check_protected_writes(cmd, cwd)
    check_lock(cmd, cwd)
    if re.search(r"(^|[\s/])rm\s+(-[a-zA-Z]*r[a-zA-Z]*f|-[a-zA-Z]*f[a-zA-Z]*r)\s+(/|~|\$HOME|\.\.)(\s|/?$)", cmd):
        decide("deny", "rm -rf on / ~ $HOME or ..")
    for url_host in re.findall(r"(?:curl|wget)\b[^|;&]*?https?://([^/\s:'\"]+)", cmd):
        if not url_host.endswith(ALLOWED_HOSTS):
            escalate(slipway, f"network call to non-allowlisted host {url_host}")
    secret_read = (
        r"\b(?:cat|less|head|tail|more|cp|base64|grep|sed|awk|source)\b[^|;&]*?"
        r"((?:\S*/)?\.(?:env|npmrc)(?:\.[\w.-]+)?|~/\.(?:aws|ssh)/\S*)(?=[\s'\"]|$)"
    )
    for path in re.findall(secret_read, cmd):
        if not is_tracked_env(path, cwd):
            escalate(slipway, f"reading a secrets file ({path})")
    wcmd = HARMLESS_REDIRECT.sub(" ", cmd)  # "2>&1" or ">/dev/null" is not a write to a guarded file
    if BASH_WRITE.search(wcmd) and HUMAN_ONLY.search(wcmd):
        decide("deny", "shell write to an approvals or review-comments file: only you write those, in Slipway")
    if SLIPWAY_UI_WRITE_API.search(cmd):
        decide("deny", "agents never press Slipway buttons or open its terminals (gate, comment, run, answer, open, term)")
    if BASH_WRITE.search(wcmd) and BASH_GUARDED.search(wcmd):
        escalate(slipway, "shell write to a guarded path (.claude settings/hooks, slipway hooks/settings, .github, .aws)")
    if MERGE_CMD.search(cmd):
        # Only the user's main session (skill slipway-merge) may merge, never an agent in a worktree.
        if slipway or re.search(r"\bcd\s+\S*" + re.escape(os.path.basename(WT_ROOT)), cmd):
            decide("deny", "slipway merge may only run from your main session, not from an agent worktree")
        if "slipway-merge.sh" in cmd and re.search(r"(>>?|\bsed\s+-i|\btee\b|\bmv\b|\bcp\b|\brm\b|\bchmod\b)", cmd):
            escalate(slipway, "changing slipway-merge.sh")
    workdir = cwd
    for args in segments(cmd):
        while args and re.match(r"^[A-Z_][A-Z0-9_]*=", args[0]):  # env prefixes
            args = args[1:]
        if not args:
            continue
        prog = os.path.basename(args[0])
        if prog == "cd" and len(args) > 1:
            workdir = os.path.join(workdir, os.path.expanduser(args[1]))
            slipway = slipway or in_slipway(workdir)
        elif prog == "git":
            check_git(args, workdir, slipway or in_slipway(workdir))
        elif prog == "gh":
            check_gh(args)
        elif prog in ("claude", "agent") and any(a in ("-p", "--print") for a in args[1:]) and (slipway or KEY_IN.search(cmd)):
            decide("deny", "headless agents start only through slipway run-agent / slipway review (which enforce sandboxing and round limits)")


def run_main() -> None:
    data = json.load(sys.stdin)
    output.CURSOR = "cursor_version" in data
    if output.CURSOR:
        tool, tin, cwd = from_cursor(data)
    else:
        tool, tin, cwd = data.get("tool_name", ""), data.get("tool_input") or {}, data.get("cwd")
    cwd = cwd or os.getcwd()
    session = data.get("session_id") or data.get("conversation_id") or ""
    output.CTX.update(tool=tool, cwd=cwd, session=session)
    if os.path.exists(STOP_FILE):
        decide("deny", f"kill switch {STOP_FILE} is present; remove it to resume")
    stopped = stopped_ticket(cwd, session)
    if stopped:
        decide("deny", f"{stopped} is stopped in Slipway; press Resume there to continue")
    slipway = in_slipway(cwd)
    output.CTX.update(input=str(tin.get("command") or tin.get("file_path") or tin.get("name") or "")[:300])
    check_ui_token(tool, tin, cwd)
    check_sandbox(tool, tin, cwd, session)
    if tool == "Bash":
        check_bash(tin.get("command", ""), cwd, slipway)
    elif tool in ("Edit", "Write", "MultiEdit", "NotebookEdit", "Read"):
        path = tin.get("file_path") or tin.get("notebook_path") or ""
        check_file(tool, os.path.abspath(os.path.expanduser(path)), slipway or in_slipway(path))
    elif tool.startswith(("mcp__atlassian__", "mcp__cursor__")):
        check_atlassian(tool, tin)
    allow()


def run_entrypoint() -> None:
    try:
        run_main()
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - fail closed inside /slipway worktrees, open elsewhere
        try:
            if in_slipway(output.CTX.get("cwd") or os.getcwd()):
                decide("deny", f"guard error, failing closed: {exc}")
            allow()
        finally:
            sys.exit(0)

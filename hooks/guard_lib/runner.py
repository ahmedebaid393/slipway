"""Main dispatch and Bash rule orchestration for slipway-guard."""
from __future__ import annotations

import ipaddress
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
    HOME,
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
from .rules_files import check_file, check_protected_writes, check_search, check_ui_token
from .rules_git import check_gh, check_git
from .rules_mcp import check_atlassian
from .rules_policy import check_lock, check_sandbox, stopped_ticket
from .shell_parse import segments


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _normalize_host(authority: str) -> str:
    """Extract lowercase hostname without userinfo, port, IPv6 brackets, or trailing dot."""
    host = authority.rsplit("@", 1)[-1].strip()
    if host.startswith("[") and "]" in host:
        host = host[1 : host.index("]")]
    else:
        host = host.split(":", 1)[0]
    return host.lower().rstrip(".")


def is_allowed_host(authority: str, allowed_hosts: tuple[str, ...] = ALLOWED_HOSTS) -> bool:
    """Strict hostname allowlist check: exact match for localhost/IPs, dot-boundary for domains."""
    host = _normalize_host(authority)
    if not host:
        return False
    # Reject bare userinfo tricks like https://user@evil.com? (already stripped above)
    for raw_allowed in allowed_hosts:
        allowed = raw_allowed.lower().rstrip(".")
        if not allowed:
            continue
        if host == allowed:
            return True
        if allowed != "localhost" and not _is_ip_literal(allowed) and host.endswith("." + allowed):
            return True
    return False


def check_bash(cmd: str, cwd: str, slipway: bool) -> None:
    if re.search(r"security\s+(?:find-(?:generic|internet)-password[^|;&]*\s-w|dump-keychain)", cmd):
        decide("deny", "reading Keychain secrets is reserved for the apiKeyHelper")
    if re.search(r"\bSLIPWAY_LOCK_(OWNER|PID)=", cmd):
        decide("deny", "an agent never sets the run lock's owner")
    if LOCK_TAKEOVER_CMD.search(cmd):
        decide("deny", "taking over a live run lock is reserved for the user in Slipway")
    check_protected_writes(cmd, cwd)
    check_lock(cmd, cwd)
    if re.search(r"(^|[\s/])rm\s+(-[a-zA-Z]*r[a-zA-Z]*f|-[a-zA-Z]*f[a-zA-Z]*r)\s+(/|~|\$HOME|\.\.)(\s|/?$)", cmd):
        decide("deny", "rm -rf on / ~ $HOME or ..")
    for seg in re.split(r"[|;&\n]+", cmd):
        if not re.search(r"\b(?:curl|wget)\b", seg):
            continue
        matched_urls = re.findall(r"https?://([^/\s?#\'\"\\]+)", seg, re.IGNORECASE)
        for url_auth in matched_urls:
            if not is_allowed_host(url_auth):
                escalate(slipway, f"network call to non-allowlisted host {_normalize_host(url_auth) or url_auth}")
        if not matched_urls:
            for tok in re.findall(r"(?:^|\s)([A-Za-z0-9.-]+\.[A-Za-z]{2,}(?::\d+)?(?:/\S*)?)", seg):
                host_part = tok.split("/", 1)[0]
                if not is_allowed_host(host_part):
                    escalate(slipway, f"network call to non-allowlisted host {_normalize_host(host_part) or host_part}")
    secret_cmd_re = re.compile(
        r"(?:\b(?:cat|less|head|tail|more|cp|mv|ln|base64|grep|egrep|fgrep|rg|sed|awk|source|strings|xxd|od|hexdump|nl|tac|rev|sort|uniq|tar|zip|gzip|diff|cut|dd|rsync|install|jq|tr|python3?|node|perl|ruby|bash|sh|zsh)\b|(?:^|\s)\.\s|<\s*)",
        re.IGNORECASE,
    )
    home_pat = re.escape(HOME)
    secret_token_re = re.compile(
        r"(?:^|[\s'\"(=<])("
        r"(?:[^\s'\"(=<]*/)?(?:\.(?:env|npmrc)(?:\.[\w.*?\[\]{}-]+|[*?\[])?|\.envrc|\.netrc|\.git-credentials)"
        r"|(?:~|\$HOME|\$\{HOME\}|" + home_pat + r")/(?:\.(?:aws|ssh)|\.config/gh|Library/Keychains)(?:/[^\s'\")]*)?"
        r")(?=[\s'\")]|$)",
        re.IGNORECASE,
    )
    seg_cwd = cwd
    seg_rel: str | None = ""
    for seg in re.split(r"(?:&&|\|\||[|;\n])+", cmd):
        seg_s = seg.strip()
        m_cd = re.match(r"^cd\s+(?:--\s+)?([^\s'\"]+|'[^']+'|\"[^\"]+\")", seg_s)
        if m_cd:
            tdir = os.path.expanduser(m_cd.group(1).strip("'\""))
            if os.path.isabs(tdir):
                seg_cwd = os.path.normpath(tdir)
                seg_rel = None
            else:
                seg_cwd = os.path.normpath(os.path.join(seg_cwd, tdir))
                seg_rel = os.path.normpath(os.path.join(seg_rel, tdir)) if seg_rel is not None else None
        if not secret_cmd_re.search(seg):
            continue
        unquoted_seg = re.sub(r'""|\'\'|\\(?=[^\s])', "", seg)
        found_paths = list(dict.fromkeys(secret_token_re.findall(seg) + secret_token_re.findall(unquoted_seg)))
        for path in found_paths:
            if any(ch in path for ch in "*?[{"):
                escalate(slipway, f"reading or copying secrets via glob ({path})")
            check_path = path
            check_base = seg_cwd
            if seg_rel and not os.path.isabs(os.path.expanduser(path)) and not path.startswith(("$HOME", "${HOME}", "~")):
                check_path = os.path.join(seg_rel, path)
                check_base = cwd
            if not is_tracked_env(check_path, check_base):
                escalate(slipway, f"reading or copying a secrets file ({path})")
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
        elif (
            (prog in ("claude", "agent", "gemini") and any(a in ("-p", "--print") for a in args[1:]))
            or (prog == "codex" and "exec" in args[1:])
        ) and (slipway or KEY_IN.search(cmd)):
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
        raw_p = os.path.expanduser(path)
        abs_p = os.path.abspath(raw_p if os.path.isabs(raw_p) else os.path.join(cwd, raw_p))
        check_file(tool, abs_p, slipway or in_slipway(abs_p), cwd=cwd)
    elif tool in ("Grep", "Glob"):
        check_search(tool, tin, cwd, slipway)
    elif tool.startswith(("mcp__atlassian__", "mcp__cursor__")):
        check_atlassian(tool, tin)
    allow()


def run_entrypoint() -> None:
    try:
        run_main()
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - fail closed on Cursor, bad JSON, or inside /slipway worktrees
        try:
            if output.CURSOR or isinstance(exc, ValueError) or in_slipway(output.CTX.get("cwd") or os.getcwd()):
                decide("deny", f"guard error, failing closed: {exc}")
            allow()
        finally:
            sys.exit(0)

"""Per-ticket stop, sandbox rehearsal, and run-lock policy rules for slipway-guard."""
from __future__ import annotations

import datetime
import json
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Callable
from typing import Any

from .config import (
    FILE_WRITERS,
    GIT_READ,
    HARMLESS_REDIRECT,
    HOME,
    INTERPRETERS,
    KEY_IN,
    LOCK_GUARDED,
    LOCK_KEY_CMDS,
    LOCK_STALE_S,
    SANDBOX_FORBIDDEN_CMDS,
    SANDBOX_KEY,
    SYSTEM_PATH,
    WT_ROOT,
    WT_ROOT_REAL,
    _k,
    is_sandbox_allowed_write,
    slipway_dir,
)
from .output import decide
from .shell_parse import resolve_path, segments


def registered_sessions(key: str) -> set[str]:
    try:
        with open(os.path.join(slipway_dir(), key, "sessions.json")) as f:
            return {str(x) for x in json.load(f)}
    except (OSError, ValueError, TypeError):
        return set()


def stopped_ticket(cwd: str, session: str) -> str | None:
    """The key of a stopped ticket this call belongs to, or None."""
    try:
        keys = [
            d for d in os.listdir(slipway_dir())
            if re.fullmatch(_k(r"(PROJ|SBX)-\d+"), d) and os.path.exists(os.path.join(slipway_dir(), d, "STOP"))
        ]
    except OSError:
        return None
    real = os.path.realpath(cwd) if cwd else ""
    fold = (lambda s: s.lower()) if sys.platform == "darwin" else (lambda s: s)
    freal = fold(real)
    roots = (fold(WT_ROOT), fold(WT_ROOT_REAL))
    for key in keys:
        if session and session in registered_sessions(key):
            return key
        fkey = fold(key)
        for root in roots:
            if freal.startswith(root + os.sep) and os.path.basename(freal.rstrip(os.sep)) == fkey:
                return key
            if re.search(re.escape(root) + r"/[^/]+/" + re.escape(fkey) + r"(/|$)", freal):
                return key
    return None


def sandbox_sessions() -> set[str]:
    """Session ids Slipway registered for sandbox tickets (~/.slipway/SBX-<n>/sessions.json: a JSON list)."""
    ids: set[str] = set()
    root = slipway_dir()
    try:
        for d in os.listdir(root):
            if SANDBOX_KEY.fullmatch(d):
                try:
                    with open(os.path.join(root, d, "sessions.json")) as f:
                        ids.update(str(x) for x in json.load(f))
                except (OSError, ValueError, TypeError):
                    pass
    except OSError:
        pass
    return ids


def acts_on_sandbox(tool: str, tin: dict[str, Any], cwd: str, session: str) -> bool:
    """Whether this call works for a sandbox ticket: a registered sandbox session, or the target names an SBX key.
    For file writes only the path counts (not the content), so code and docs may still mention SBX keys."""
    if session and session in sandbox_sessions():
        return True
    if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit", "Read"):
        target = tin.get("file_path") or tin.get("notebook_path") or ""
    elif tool == "Bash":
        target = tin.get("command", "")
    else:
        target = json.dumps(tin)
    return bool(SANDBOX_KEY.search(target + " " + cwd))


def check_sandbox(tool: str, tin: dict[str, Any], cwd: str, session: str = "") -> None:
    """SBX tickets are rehearsals: reading is fine, nothing may leave ~/.slipway/SBX-<n>/ or /tmp."""
    if not acts_on_sandbox(tool, tin, cwd, session):
        return
    if tool.startswith("mcp__"):
        decide("deny", "sandbox ticket: no Jira or other MCP calls")
    if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        raw_p = os.path.join(cwd, os.path.expanduser(tin.get("file_path") or tin.get("notebook_path") or ""))
        abs_p = os.path.abspath(raw_p)
        real_p = os.path.realpath(abs_p)
        if not (is_sandbox_allowed_write(abs_p) and is_sandbox_allowed_write(real_p)):
            decide("deny", f"sandbox ticket: writes only inside ~/.slipway/SBX-<n>/ or /tmp, not {abs_p}")
    if tool != "Bash":
        return
    cmd = tin.get("command", "")
    if SANDBOX_FORBIDDEN_CMDS.search(cmd):
        decide("deny", "sandbox ticket: no worktrees, headless agents, PRs, threads or merges")
    for args in segments(cmd):
        while args and re.match(r"^[A-Z_][A-Z0-9_]*=", args[0]):
            args = args[1:]
        if not args:
            continue
        prog = os.path.basename(args[0])
        if prog == "git":
            rest = list(args[1:])
            if "-C" in rest:
                i = rest.index("-C")
                rest = rest[:i] + rest[i + 2:]
            words = [a for a in rest if not a.startswith("-") and not a.startswith("#")]
            sub = "branch --show-current" if words[:1] == ["branch"] and "--show-current" in rest else (words[0] if words else "")
            if sub not in GIT_READ or any(a.startswith("--output") for a in rest):
                decide("deny", f"sandbox ticket: git {sub or '(no subcommand)'} is not a read")
        if prog == "gh":
            joined = " ".join([prog, *args[1:]])
            read = re.match(r"gh (pr (view|list|checks|diff)|issue (view|list)|repo view|run (view|list)|auth status)\b", joined)
            api_get = args[1:2] == ["api"] and not re.search(
                r"(-X|--method)[=\s]*(POST|PUT|PATCH|DELETE)|\s-(f|F)\s|--field|--raw-field|--input", joined
            )
            if not (read or api_get):
                decide("deny", "sandbox ticket: GitHub is read-only")
        if prog in ("curl", "wget") and re.search(
            r"\s(-X\s*(POST|PUT|PATCH|DELETE)|-d|--data\S*|-F|--form)(\s|$)", " " + " ".join(args)
        ):
            decide("deny", "sandbox ticket: no network writes")
    sandbox_shell_writes(cmd, cwd)


def sandbox_shell_writes(cmd: str, cwd: str) -> None:
    """A sandbox ticket's shell may write only in ~/.slipway/SBX-<n>/ or /tmp. Follows `cd` per segment; the write
    targets are redirects, tee and the operands of file commands (echo/printf text is not a target). A script
    (python -, node -e, a heredoc, ...) may run only from an allowed folder and may not name a path outside it."""
    def allowed(x: str) -> bool:
        return is_sandbox_allowed_write(x) and is_sandbox_allowed_write(os.path.realpath(x))

    def deny(why: str) -> None:
        decide("deny", f"sandbox ticket: {why}")

    workdir, heredoc, body_of = cwd, None, None
    for raw in [x.strip() for x in re.split(r"&&|\|\||[;|\n]", cmd)]:
        if heredoc:  # a heredoc body: data for the command that reads it
            if raw == heredoc:
                heredoc = None
            elif body_of:
                for t in re.findall(r"(?:~|\$HOME)/[^\s'\"),]*|(?<![\w.])/[A-Za-z][^\s'\"),]*", raw):
                    x = resolve_path(body_of, t)
                    if not allowed(x) and not SYSTEM_PATH.match(x):
                        deny(f"a script may not name a path outside ~/.slipway/SBX-<n>/ or /tmp ({t})")
            continue
        if not raw:
            continue
        m = re.search(r"<<-?\s*['\"]?(\w+)['\"]?", raw)
        heredoc = m.group(1) if m else None
        try:
            args = shlex.split(raw)
        except ValueError:
            args = raw.split()
        while args and re.match(r"^[A-Z_][A-Z0-9_]*=", args[0]):
            args = args[1:]
        if not args:
            continue
        prog = os.path.basename(args[0])
        if prog == "cd":
            workdir = resolve_path(workdir, args[1]) if len(args) > 1 else HOME
            continue
        body_of = None
        w = HARMLESS_REDIRECT.sub(" ", raw)
        targets = [resolve_path(workdir, t) for t in re.findall(r"(?<![<\d])>>?\s*([^\s|;&<>]+)", w)]
        if prog in FILE_WRITERS or (prog == "sed" and any(a.startswith("-i") for a in args)):
            ops = [a for a in args[1:] if not a.startswith("-")]
            if prog in ("cp", "mv", "ln", "install", "rsync"):
                ops = ops[-1:]
            elif prog == "sed":
                ops = ops[1:]
            targets += [resolve_path(workdir, a) for a in ops]
        script = prog in INTERPRETERS and (heredoc or any(a in ("-", "-c", "-e") for a in args[1:]))
        if script:
            if not allowed(workdir + "/"):
                deny("run scripts from ~/.slipway/SBX-<n>/ (cd there first)")
            body_of = workdir if heredoc else None
            for t in re.findall(r"(?:~|\$HOME)/[^\s'\"),]*|(?<![\w.])/[A-Za-z][^\s'\"),]*", " ".join(args[1:])):
                x = resolve_path(workdir, t)
                if not allowed(x) and not SYSTEM_PATH.match(x):
                    deny(f"a script may not name a path outside ~/.slipway/SBX-<n>/ or /tmp ({t})")
        bad = [x for x in targets if not allowed(x)]
        if bad:
            deny(f"shell writes only inside ~/.slipway/SBX-<n>/ or /tmp, not {bad[0]}")


def _alive(pid: Any) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except PermissionError:
        return True
    except (OSError, ValueError, TypeError):
        return False


def _ancestors() -> set[int]:
    pids: set[int] = set()
    pid = os.getpid()
    for _ in range(40):
        try:
            pid = int(subprocess.run(
                ["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True, timeout=3, check=False
            ).stdout.strip() or 0)
        except Exception:  # noqa: BLE001
            break
        if pid <= 1:
            break
        pids.add(pid)
    return pids


def check_lock(cmd: str, cwd: str, ancestors_fn: Callable[[], set[int]] | None = None) -> None:
    """One owner per ticket: while a live ~/.slipway/<KEY>/run.lock belongs to someone else, this call may not change the
    ticket (headless agents, commits and pushes in its worktree, state writes). The owner is the run whose environment
    says so (SLIPWAY_LOCK_OWNER, set by Slipway) or whose process started this one."""
    if not LOCK_GUARDED.search(cmd):
        return
    m = re.search(re.escape(WT_ROOT) + _k(r"/[^/]+/((?:PROJ|SBX)-\d+)(?:/|\b)"), f"{cwd} {cmd}")
    if not m and LOCK_KEY_CMDS.search(cmd):
        m = KEY_IN.search(cmd)
    if not m:
        return
    key = m.group(1)
    path = os.path.join(slipway_dir(), key, "run.lock")
    try:
        with open(path) as f:
            lock = json.load(f)
        heartbeat = datetime.datetime.fromisoformat(str(lock["heartbeat"]).replace("Z", "+00:00"))  # noqa: FURB162
    except (OSError, ValueError, KeyError, TypeError):
        return
    age = (datetime.datetime.now(datetime.timezone.utc) - heartbeat).total_seconds()  # noqa: UP017
    if not _alive(lock.get("pid")) or age > LOCK_STALE_S:
        return  # abandoned: anyone may take it
    get_ancestors = ancestors_fn or _ancestors
    if os.environ.get("SLIPWAY_LOCK_OWNER") == lock.get("owner") or lock.get("pid") in get_ancestors():
        try:  # the owner is at work: keep the lock fresh
            lock["heartbeat"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: UP017
            tmp = f"{path}.{os.getpid()}.tmp"
            with open(tmp, "w") as f:
                json.dump(lock, f)
                f.write("\n")
            os.replace(tmp, path)
        except OSError:
            pass
        return
    decide(
        "deny",
        f"{key} is held by {lock.get('owner')} since {lock.get('startedAt')} ({lock.get('what')}): "
        "it may change only there. Tell the user; they can press Take over in Slipway",
    )

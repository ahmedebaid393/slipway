"""Per-ticket run lock (~/.slipway/<KEY>/run.lock).

One live owner per ticket:
- Slipway UI runs own `ui:<runId>` with the server PID.
- Terminal sessions own `term:<pid>` where `<pid>` is the enclosing claude/cursor process.
A lock is stale when its PID is dead or its heartbeat is older than STALE_MS (30 min).
"""

from __future__ import annotations

import datetime
import errno
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from slipway import SlipwayError
from slipway.config import slipway_dir
from slipway.keys import is_valid_key
from slipway.state import utc_now
from slipway.state_atomic import _acquire_dir_lock, _release_dir_lock

STALE_MS = 30 * 60 * 1000
_CALLER_RE = re.compile(
    r"(^|/)claude(\s|$)|@anthropic-ai/claude-code|(^|/)(cursor-agent|agent)(\s|$)"
)


def _stale_ms() -> int:
    raw = os.environ.get("SLIPWAY_LOCK_STALE_S")
    if raw:
        try:
            return int(raw) * 1000
        except ValueError:
            pass
    return STALE_MS


def lock_file(key: str) -> Path:
    if not is_valid_key(key):
        raise SlipwayError(f"invalid ticket key: {key!r}", code=400)
    return slipway_dir() / key / "run.lock"


def is_pid_alive(pid: Any) -> bool:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError as exc:
        return exc.errno == errno.EPERM


def _parse_iso_ms(ts: Any) -> float | None:
    if not isinstance(ts, str) or not ts:
        return None
    try:
        dt = datetime.datetime.fromisoformat(ts)
        return dt.timestamp() * 1000.0
    except ValueError:
        return None


def _ps_field(pid: int, field: str) -> str | None:
    try:
        res = subprocess.run(
            ["/bin/ps", "-o", f"{field}=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            shell=False,
        )
        if res.returncode != 0:
            return None
        return res.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def detect_caller() -> str:
    """Identify the lock owner from SLIPWAY_LOCK_OWNER or ancestor claude/cursor process."""
    env_owner = os.environ.get("SLIPWAY_LOCK_OWNER", "").strip()
    if env_owner:
        return env_owner

    pid = os.getpid()
    for _ in range(25):
        if pid <= 1:
            break
        args = _ps_field(pid, "args")
        if args and _CALLER_RE.search(args):
            return f"term:{pid}"
        ppid_str = _ps_field(pid, "ppid")
        if not ppid_str or not ppid_str.isdigit():
            break
        pid = int(ppid_str)
    return f"term:{os.getppid()}"


def descends_from(ancestor_pid: int) -> bool:
    """Return True if ancestor_pid is in the current process's parent chain."""
    if not isinstance(ancestor_pid, int) or ancestor_pid <= 1:
        return False
    pid = os.getpid()
    for _ in range(40):
        if pid == ancestor_pid:
            return True
        if pid <= 1:
            break
        ppid_str = _ps_field(pid, "ppid")
        if not ppid_str or not ppid_str.isdigit():
            break
        pid = int(ppid_str)
    return False


def is_mine(lock_data: dict[str, Any] | None, owner: str) -> bool:
    if not lock_data:
        return False
    lock_owner = str(lock_data.get("owner") or "")
    if lock_owner == owner:
        return True
    if lock_owner.startswith("ui:"):
        return False
    pid = lock_data.get("pid")
    return isinstance(pid, int) and pid > 1 and descends_from(pid)


def pid_for_owner(owner: str) -> int:
    if owner.startswith("term:"):
        suffix = owner[5:]
        if suffix.isdigit():
            return int(suffix)
    env_pid = os.environ.get("SLIPWAY_LOCK_PID", "").strip()
    if env_pid.isdigit():
        return int(env_pid)
    return os.getpid()


def read(key: str, now_ms: float | None = None) -> dict[str, Any] | None:
    """Read lock state as {owner, pid, startedAt, heartbeat, what, stale}, or None if unlocked."""
    try:
        data = json.loads(lock_file(key).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
    except (OSError, ValueError):
        return None

    now = now_ms if now_ms is not None else time.time() * 1000.0
    hb_ms = _parse_iso_ms(data.get("heartbeat"))
    fresh_hb = hb_ms is not None and (now - hb_ms) <= _stale_ms()
    stale = (not is_pid_alive(data.get("pid"))) or (not fresh_hb)
    return {**data, "stale": stale}


def acquire(
    key: str,
    *,
    owner: str | None = None,
    what: str | None = None,
    pid: int | None = None,
) -> dict[str, Any]:
    """Acquire or refresh the ticket lock for owner; raises SlipwayError(409) if held live."""
    effective_owner = owner or detect_caller()
    effective_pid = pid if pid is not None else pid_for_owner(effective_owner)
    effective_what = what or f"/slipway {key}"
    lf = lock_file(key)
    lf.parent.mkdir(parents=True, exist_ok=True)
    mutex = lf.parent / ".run-lock.mutex"
    _acquire_dir_lock(mutex)
    try:
        cur = read(key)
        reentrant = cur is not None and (cur.get("owner") == effective_owner or is_mine(cur, effective_owner))
        if cur is not None and not reentrant:
            if not cur.get("stale"):
                who = (
                    "a terminal session"
                    if str(cur.get("owner", "")).startswith("term:")
                    else "another Slipway run"
                )
                raise SlipwayError(
                    f"{key} is held by {who} since {cur.get('startedAt')} ({cur.get('what')}). "
                    "Finish it there, or press Take over.",
                    code=409,
                )
            lf.unlink(missing_ok=True)

        now = utc_now()
        payload = {
            "owner": effective_owner,
            "pid": effective_pid,
            "startedAt": cur.get("startedAt", now) if reentrant and cur else now,
            "heartbeat": now,
            "what": effective_what,
        }

        if reentrant:
            tmp = lf.parent / f".lock.{os.getpid()}.{time.time_ns()}.tmp"
            tmp.write_text(json.dumps(payload) + "\n", encoding="utf-8")
            os.replace(tmp, lf)
            return payload

        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        try:
            fd = os.open(lf, flags, 0o644)
        except FileExistsError:
            raise SlipwayError(f"{key} was just taken by someone else", code=409)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(payload) + "\n")
        return payload
    finally:
        _release_dir_lock(mutex)


def heartbeat(key: str, owner: str | None = None) -> bool:
    """Refresh lock heartbeat if owned by caller. Returns True if refreshed."""
    effective_owner = owner or detect_caller()
    cur = read(key)
    if not cur or not is_mine(cur, effective_owner):
        return False
    lf = lock_file(key)
    rest = {k: v for k, v in cur.items() if k != "stale"}
    rest["heartbeat"] = utc_now()
    tmp = lf.parent / f".lock.{os.getpid()}.{time.time_ns()}.tmp"
    try:
        tmp.write_text(json.dumps(rest) + "\n", encoding="utf-8")
        os.replace(tmp, lf)
        return True
    except OSError:
        tmp.unlink(missing_ok=True)
        return False


def check(key: str, owner: str | None = None) -> str:
    """Return 'mine', 'free', or 'held' for the given ticket lock."""
    cur = read(key)
    if cur is None or cur.get("stale"):
        return "free"
    effective_owner = owner or detect_caller()
    return "mine" if is_mine(cur, effective_owner) else "held"


def release(key: str, owner: str | None = None) -> bool:
    """Release lock when owned by caller or stale. Returns True if removed or already free."""
    cur = read(key)
    if cur is None:
        return True
    effective_owner = owner or detect_caller()
    if is_mine(cur, effective_owner) or cur.get("stale"):
        lock_file(key).unlink(missing_ok=True)
        return True
    return False


def take_over(key: str) -> dict[str, Any] | None:
    """Force-remove a ticket's run lock on explicit user request and return its prior state."""
    cur = read(key)
    lock_file(key).unlink(missing_ok=True)
    return cur


# Alias for camelCase parity
takeOver = take_over

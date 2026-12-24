"""Decision emission, audit logging, and worktree helpers for slipway-guard."""
from __future__ import annotations

import datetime
import json
import os
import sys
from typing import Any, NoReturn

from .config import GUARD_LOG, WT_ROOT, WT_ROOT_REAL

CTX: dict[str, Any] = {}  # the current call (tool, cwd, short input), set in runner.run_main()
CURSOR = False  # the call came from Cursor (its payload has cursor_version); set in runner.run_main()


def log_decision(kind: str, reason: str) -> None:
    """Append one JSON line per deny/ask. Observability only: never let logging change a decision."""
    try:
        os.makedirs(os.path.dirname(GUARD_LOG), exist_ok=True)
        if os.path.exists(GUARD_LOG) and os.path.getsize(GUARD_LOG) > 5_000_000:
            os.replace(GUARD_LOG, GUARD_LOG + ".1")
        line = {
            "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),  # noqa: UP017
            "decision": kind,
            "reason": reason,
            **CTX,
        }
        with open(GUARD_LOG, "a") as f:
            f.write(json.dumps(line) + "\n")
    except Exception:  # noqa: BLE001, S110
        pass


def decide(kind: str, reason: str) -> NoReturn:
    if CURSOR and kind == "ask":
        kind, reason = "deny", f"{reason} (needs your OK, which Cursor can't ask for here: run it yourself)"
    log_decision(kind, reason)
    if CURSOR:
        print(json.dumps({
            "permission": kind,
            "user_message": f"slipway-guard: {reason}",
            "agent_message": f"slipway-guard: {reason}",
        }))
    else:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": kind,
            "permissionDecisionReason": f"slipway-guard: {reason}",
        }}))
    sys.exit(0)


def allow() -> NoReturn:
    # Cursor's failClosed hooks treat no output as a failure, so allow must be said out loud there
    if CURSOR:
        print(json.dumps({"permission": "allow"}))
    sys.exit(0)


def _fold_path(p: str) -> str:
    return p.lower() if sys.platform == "darwin" else p


def in_slipway(path: str) -> bool:
    if not path:
        return False
    roots = (_fold_path(WT_ROOT) + os.sep, _fold_path(WT_ROOT_REAL) + os.sep)
    for cand in (os.path.abspath(path), os.path.realpath(path)):
        fc = _fold_path(cand)
        if any(fc.startswith(r) for r in roots):
            return True
    return False


def escalate(slipway: bool, reason: str) -> NoReturn:
    decide("deny" if slipway else "ask", reason)

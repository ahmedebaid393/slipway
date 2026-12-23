"""Data models, constants, config helpers, and message extractors for the Slipway conductor."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import os
import re
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from slipway.config import config_path, home_dir, raw_config, slipway_dir
from slipway.keys import is_valid_key
from slipway.state import append_log, update_json

SUBS: frozenset[str] = frozenset(
    {"", "status", "fix-review", "merge", "watch", "watch stop", "watch-tick"}
)
MAX_PARALLEL = 2
SHUTDOWN_GRACE_SECONDS = 3.0
HEARTBEAT_INTERVAL_SECONDS = 60.0

_CLEAN_ENV_RE = re.compile(r"^(CLAUDE|CLAUDECODE|ANTHROPIC_)")


def clean_env(src: Mapping[str, str] | None = None) -> dict[str, str]:
    """Strip inherited Claude/Anthropic session variables so each run is an isolated top-level session."""
    source = os.environ if src is None else src
    return {k: v for k, v in source.items() if not _CLEAN_ENV_RE.match(k)}


def is_auto_approve() -> bool:
    """Return True unless `autoApprove` is explicitly set to False in `~/.claude/slipway.json`."""
    return raw_config().get("autoApprove") is not False


def coordinator_caps() -> dict[str, float | int]:
    """Return coordinator turn and USD budget caps from `~/.claude/slipway.json`."""
    limits = raw_config().get("limits")
    limits_dict = limits if isinstance(limits, dict) else {}
    turns = int(limits_dict.get("coordinatorTurns") or 200)
    budget = float(limits_dict.get("coordinatorBudgetUsd") or 15)
    return {"turns": turns, "budget": budget}


def _claude_always() -> list[str]:
    val = raw_config().get("claudeAllowAlways")
    return [str(x) for x in val] if isinstance(val, list) else []


def _remember_claude(rules: list[str]) -> None:
    if not rules:
        return

    def _merge(cfg: Any) -> dict[str, Any]:
        base = cfg if isinstance(cfg, dict) else {}
        cur = base.get("claudeAllowAlways")
        existing = [str(x) for x in cur] if isinstance(cur, list) else []
        merged = list(dict.fromkeys([*existing, *rules]))
        return {**base, "claudeAllowAlways": merged}

    update_json(config_path(), _merge)


def _dir_of(key: str) -> Path:
    return slipway_dir() / key


def _stop_file(key: str) -> Path:
    return _dir_of(key) / "STOP"


def _waiting_file(key: str) -> Path:
    return _dir_of(key) / "waiting.json"


def is_stopped(key: str) -> bool:
    """Return True if `~/.slipway/<KEY>/STOP` exists."""
    return is_valid_key(key) and _stop_file(key).exists()


def log_line(key: str, text: str) -> None:
    """Best-effort append of a Slipway lifecycle entry to `~/.slipway/<KEY>/log.md`."""
    try:
        append_log(key, "slipway", text)
    except Exception:  # noqa: BLE001, S110
        pass


def _own_ticket_file(file_path: Any, key: str) -> bool:
    if not isinstance(file_path, str) or not file_path:
        return False
    expanded = str(home_dir() / file_path[2:]) if file_path.startswith("~/") else file_path
    resolved = Path(expanded).resolve()
    ticket_root = _dir_of(key).resolve()
    try:
        resolved.relative_to(ticket_root)
        return resolved != ticket_root
    except ValueError:
        return False


def _register_session(key: str, session_id: str) -> None:
    def _add(cur: Any) -> list[str]:
        items = [str(x) for x in cur] if isinstance(cur, list) else []
        if session_id not in items:
            items.append(session_id)
        return items[-50:]

    update_json(_dir_of(key) / "sessions.json", _add)


def _clear_waiting(key: str) -> None:
    with contextlib.suppress(OSError):
        _waiting_file(key).unlink(missing_ok=True)


def _cap_reason(subtype: Any, caps: dict[str, float | int]) -> str:
    if subtype == "error_max_turns":
        return f"hit the coordinator turn limit ({caps['turns']}); press Continue to go on"
    if subtype == "error_max_budget_usd":
        return (
            f"hit the coordinator budget cap ({caps['budget']} USD); "
            "raise limits.coordinatorBudgetUsd in slipway.json, then press Continue"
        )
    return str(subtype or "failed")


def _extract_init_session(msg: Any) -> str | None:
    if isinstance(msg, dict):
        if msg.get("type") == "system" and msg.get("subtype") == "init":
            sid = msg.get("session_id")
            return str(sid) if sid else None
        return None
    if type(msg).__name__ == "SystemMessage" and getattr(msg, "subtype", None) == "init":
        data = getattr(msg, "data", None)
        if isinstance(data, dict) and data.get("session_id"):
            return str(data["session_id"])
    return None


def _extract_result(msg: Any) -> dict[str, Any] | None:
    if isinstance(msg, dict):
        if msg.get("type") != "result":
            return None
        return {
            "subtype": msg.get("subtype"),
            "is_error": bool(msg.get("is_error")),
            "total_cost_usd": msg.get("total_cost_usd"),
            "result": msg.get("result"),
        }
    if type(msg).__name__ == "ResultMessage":
        return {
            "subtype": getattr(msg, "subtype", None),
            "is_error": bool(getattr(msg, "is_error", False)),
            "total_cost_usd": getattr(msg, "total_cost_usd", None),
            "result": getattr(msg, "result", None),
        }
    return None


@dataclasses.dataclass
class PendingPrompt:
    card: dict[str, Any]
    tool_input: dict[str, Any]
    resolver: Callable[[dict[str, Any]], None]
    suggestions: list[Any] | None = None


@dataclasses.dataclass
class RunRecord:
    id: str
    key: str
    sub: str
    prompt: str
    cwd: str
    runtime: str
    status: str
    started_at: str
    ended_at: str | None = None
    session_id: str | None = None
    cost: float | None = None
    result: str | None = None
    error: str | None = None
    reason: str = "started by you"
    waiting: bool = False
    shutting_down: bool = False
    pending: dict[str, PendingPrompt] = dataclasses.field(default_factory=dict)
    cancel_event: asyncio.Event = dataclasses.field(default_factory=asyncio.Event)
    task: asyncio.Task[Any] | None = None
    then: dict[str, Any] | None = None

    def summary(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "prompt": self.prompt,
            "runtime": self.runtime,
            "status": self.status,
            "startedAt": self.started_at,
            "endedAt": self.ended_at,
            "sessionId": self.session_id,
            "cost": self.cost,
            "result": self.result,
            "error": self.error,
            "reason": self.reason,
            "pending": [p.card for p in self.pending.values()],
        }


def _describe_tool(tool_name: str, tool_input: dict[str, Any], cwd: str) -> dict[str, str]:
    """Describe a tool call for a permission card using `slipway.transcript.describe` when available."""
    try:
        from slipway.transcript import describe as transcript_describe

        desc = transcript_describe(tool_name, tool_input, cwd)
        if isinstance(desc, dict):
            return {
                "verb": str(desc.get("verb", "Tool")),
                "summary": str(desc.get("summary", tool_name)),
                "detail": str(desc.get("detail", "")),
            }
    except Exception:  # noqa: BLE001, S110
        pass

    if tool_name == "Bash":
        cmd = str(tool_input.get("command") or "")
        return {
            "verb": "Ran",
            "summary": str(tool_input.get("description") or cmd.splitlines()[0][:200] if cmd else ""),
            "detail": cmd[:4000],
        }
    if tool_name in ("Edit", "Write", "MultiEdit", "Read"):
        path = str(tool_input.get("file_path") or "")
        verb = {"Edit": "Edited", "MultiEdit": "Edited", "Write": "Wrote", "Read": "Read"}[tool_name]
        detail = str(tool_input.get("content") or tool_input.get("new_string") or "")[:4000]
        return {"verb": verb, "summary": path, "detail": detail}
    return {"verb": "Tool", "summary": tool_name, "detail": json.dumps(tool_input, indent=2)[:3000]}


def _extract_allow_rules(suggestions: Iterable[Any] | None) -> list[str]:
    rules: list[str] = []
    for s in suggestions or ():
        s_type = s.get("type") if isinstance(s, dict) else getattr(s, "type", None)
        s_behavior = s.get("behavior") if isinstance(s, dict) else getattr(s, "behavior", None)
        if s_type != "addRules" or s_behavior != "allow":
            continue
        s_rules = s.get("rules") if isinstance(s, dict) else getattr(s, "rules", None)
        for r in s_rules or []:
            tool_name = r.get("toolName") if isinstance(r, dict) else getattr(r, "tool_name", None)
            content = r.get("ruleContent") if isinstance(r, dict) else getattr(r, "rule_content", None)
            if tool_name:
                rules.append(f"{tool_name}({content})" if content else str(tool_name))
    return rules


def _session_permissions(suggestions: Iterable[Any]) -> list[Any]:
    updated: list[Any] = []
    for s in suggestions:
        if isinstance(s, dict):
            updated.append({**s, "destination": "session"})
        elif dataclasses.is_dataclass(s) and not isinstance(s, type):
            updated.append(dataclasses.replace(s, destination="session"))
        else:
            updated.append(s)
    return updated

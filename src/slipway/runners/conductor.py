"""Async Slipway workflow conductor backed by Python `claude-agent-sdk` and Cursor CLI.

Preserves full behavioral & safety parity with legacy `dashboard/conductor.mjs`:
- `MAX_PARALLEL = 2`, per-ticket `run.lock` with 60s asyncio heartbeat, turn & budget caps.
- Live async `can_use_tool` callbacks for `AskUserQuestion`, `ExitPlanMode`, and `slipway-guard`
  prompts; `autoApprove`, `readonly.read_only_shell`, and own-ticket file bypass.
- `claudeAllowAlways` persistence in `~/.claude/slipway.json`.
- Per-ticket `STOP` file + `/bin/ps` process-tree `SIGTERM`/`SIGKILL` detecting both new
  `slipway run-agent` / `slipway review` Python processes and legacy `.sh` scripts.
- `sessions.json`, `waiting.json`, `start`, `start_or_queue`, `answer`, `stop`, `resume`,
  `unblock`, `shutdown`, and immediate async push notifications via `on_event`.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import inspect
import json
import os
import re
import secrets
import signal
from collections.abc import AsyncIterator, Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from slipway import SlipwayError
from slipway import lock as ticket_lock
from slipway.config import (
    config_path,
    home_dir,
    raw_config,
    resolve_model,
    resolve_runtime,
    slipway_dir,
)
from slipway.keys import is_valid_key, key_src
from slipway.providers import VALID_RUNTIMES, provider_label
from slipway.readonly import read_only_shell
from slipway.runners import codex as codex_runner
from slipway.runners import cursor as cursor_runner
from slipway.runners import gemini as gemini_runner
from slipway.runners import ollama as ollama_runner
from slipway.state import append_log, read_state, update_json, update_state, utc_now

try:
    from claude_agent_sdk import (
        ClaudeAgentOptions,
        PermissionResultAllow,
        PermissionResultDeny,
    )
    from claude_agent_sdk import query as _sdk_query
except ImportError:  # pragma: no cover - optional runtime fallback
    ClaudeAgentOptions = None  # type: ignore[assignment,misc]
    PermissionResultAllow = None  # type: ignore[assignment,misc]
    PermissionResultDeny = None  # type: ignore[assignment,misc]
    _sdk_query = None

SUBS: frozenset[str] = frozenset(
    {"", "status", "fix-review", "merge", "watch", "watch stop", "watch-tick"}
)
MAX_PARALLEL = 2
SHUTDOWN_GRACE_SECONDS = 3.0
HEARTBEAT_INTERVAL_SECONDS = 60.0

_CLEAN_ENV_RE = re.compile(r"^(CLAUDE|CLAUDECODE|ANTHROPIC_)")
_PS_LINE_RE = re.compile(r"^(\d+)\s+(\d+)\s+(.*)$")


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
    return {
        "verb": "Tool",
        "summary": tool_name,
        "detail": json.dumps(tool_input, indent=2)[:3000],
    }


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


def _extract_allow_rules(suggestions: Iterable[Any] | None) -> list[str]:
    rules: list[str] = []
    if not suggestions:
        return rules
    for s in suggestions:
        s_type = s.get("type") if isinstance(s, dict) else getattr(s, "type", None)
        s_behavior = s.get("behavior") if isinstance(s, dict) else getattr(s, "behavior", None)
        if s_type != "addRules" or s_behavior != "allow":
            continue
        s_rules = s.get("rules") if isinstance(s, dict) else getattr(s, "rules", None)
        for r in s_rules or []:
            tool_name = r.get("toolName") if isinstance(r, dict) else getattr(r, "tool_name", None)
            content = r.get("ruleContent") if isinstance(r, dict) else getattr(r, "rule_content", None)
            if not tool_name:
                continue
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


class Conductor:
    """Stateful async workflow conductor managing per-ticket runs, locks, cards, and telemetry events."""

    def __init__(self, *, on_event: Callable[[dict[str, Any]], Any] | None = None) -> None:
        self._runs: dict[str, RunRecord] = {}
        self._starter: Callable[..., AsyncIterator[Any]] | None = None
        self._cursor_starter: Callable[..., AsyncIterator[Any]] | None = None
        self._provider_starters: dict[str, Callable[..., AsyncIterator[Any]]] = {}
        self._runtime_of: Callable[[str], str] = resolve_runtime
        self._cursor_model: Callable[[str], str] = lambda key: resolve_model("reason", "cursor", key)
        self._listeners: list[Callable[[dict[str, Any]], Any]] = []
        if on_event is not None:
            self._listeners.append(on_event)

    def reset(self) -> None:
        """Clear in-memory runs and injected test doubles (used between unit tests)."""
        for run in self._runs.values():
            run.cancel_event.set()
            if run.task is not None and not run.task.done():
                run.task.cancel()
        self._runs.clear()
        self._starter = None
        self._cursor_starter = None
        self._provider_starters.clear()
        self._runtime_of = resolve_runtime
        self._cursor_model = lambda key: resolve_model("reason", "cursor", key)
        self._listeners.clear()

    def set_runner(self, fn: Callable[..., AsyncIterator[Any]] | None) -> None:
        self._starter = fn

    def set_provider_runner(
        self,
        provider: str,
        fn: Callable[..., AsyncIterator[Any]] | None,
    ) -> None:
        if fn is None:
            self._provider_starters.pop(provider, None)
        else:
            self._provider_starters[provider] = fn

    def set_cursor_runner(
        self,
        fn: Callable[..., AsyncIterator[Any]] | None,
        *,
        runtime: Callable[[str], str] | None = None,
        model: Callable[[str], str] | None = None,
    ) -> None:
        self._cursor_starter = fn
        if runtime is not None:
            self._runtime_of = runtime
        if model is not None:
            self._cursor_model = model

    def set_event_listener(self, listener: Callable[[dict[str, Any]], Any] | None) -> None:
        self._listeners = [listener] if listener is not None else []

    def add_event_listener(self, listener: Callable[[dict[str, Any]], Any]) -> None:
        if listener not in self._listeners:
            self._listeners.append(listener)

    def remove_event_listener(self, listener: Callable[[dict[str, Any]], Any]) -> None:
        self._listeners = [cb for cb in self._listeners if cb is not listener]

    def _emit(
        self,
        event: str,
        key: str,
        run: RunRecord | None = None,
        *,
        extra: dict[str, Any] | None = None,
        one_shot: Callable[[dict[str, Any]], Any] | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "type": "conductor",
            "event": event,
            "key": key,
            "run": run.summary() if run is not None else None,
            "ts": utc_now(),
        }
        if extra:
            payload.update(extra)

        callbacks = list(self._listeners)
        if one_shot is not None and one_shot not in callbacks:
            callbacks.append(one_shot)

        for cb in callbacks:
            try:
                res = cb(payload)
                if inspect.isawaitable(res):
                    try:
                        loop = asyncio.get_running_loop()
                        loop.create_task(self._await_safely(res))
                    except RuntimeError:
                        pass
            except Exception:  # noqa: BLE001, S110
                pass

    @staticmethod
    async def _await_safely(awaitable: Any) -> None:
        with contextlib.suppress(Exception):
            await awaitable

    def _build_card(
        self,
        run: RunRecord,
        tool_name: str,
        tool_input: dict[str, Any],
        suggestions: Iterable[Any] | None = None,
    ) -> dict[str, Any]:
        card_id = f"q{secrets.token_hex(5)}"
        if tool_name == "AskUserQuestion":
            questions = []
            for q in tool_input.get("questions") or []:
                if not isinstance(q, dict):
                    continue
                options = [
                    {
                        "label": str(o.get("label", "")),
                        "description": str(o.get("description") or ""),
                    }
                    for o in (q.get("options") or [])
                    if isinstance(o, dict)
                ]
                questions.append(
                    {
                        "question": str(q.get("question", "")),
                        "header": str(q.get("header") or ""),
                        "multiSelect": bool(q.get("multiSelect")),
                        "options": options,
                    }
                )
            return {
                "id": card_id,
                "kind": "question",
                "toolName": tool_name,
                "at": utc_now(),
                "questions": questions,
            }
        if tool_name == "ExitPlanMode":
            return {
                "id": card_id,
                "kind": "plan",
                "toolName": tool_name,
                "at": utc_now(),
                "text": str(tool_input.get("plan") or "")[:20000],
            }
        desc = _describe_tool(tool_name, tool_input, run.cwd)
        rules = _extract_allow_rules(suggestions)
        out: dict[str, Any] = {
            "id": card_id,
            "kind": "permission",
            "toolName": tool_name,
            "at": utc_now(),
            "verb": desc["verb"],
            "summary": desc["summary"],
            "detail": desc["detail"][:4000],
        }
        if rules:
            out["always"] = True
            out["rules"] = rules
        return out

    def _load_waiting(self, key: str) -> RunRecord | None:
        if key in self._runs or not is_valid_key(key) or is_stopped(key):
            return self._runs.get(key)
        try:
            w = json.loads(_waiting_file(key).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(w, dict):
            return None
        w_card = w.get("card")
        if not (isinstance(w_card, dict) and w_card.get("id") and w.get("input") and w.get("sessionId")):
            return None
        run = RunRecord(
            id=str(w.get("id") or f"r{secrets.token_hex(4)}"),
            key=key,
            sub=str(w.get("sub") or ""),
            prompt=str(w.get("prompt") or f"/slipway {key}"),
            cwd=str(w.get("cwd") or ""),
            runtime="cursor",
            status="waiting",
            started_at=str(w.get("startedAt") or utc_now()),
            ended_at=str(w.get("endedAt") or utc_now()),
            session_id=str(w["sessionId"]),
            reason=str(w.get("reason") or "waiting for your answer"),
            waiting=True,
        )
        raw_input = w["input"]
        run.pending[str(w_card["id"])] = PendingPrompt(
            card=w_card,
            tool_input=raw_input,
            resolver=lambda decision: self._continue_cursor(run, raw_input, decision),
        )
        self._runs[key] = run
        return run

    def _cursor_card(self, run: RunRecord, msg: dict[str, Any], on_event: Callable[[dict[str, Any]], Any] | None = None) -> None:
        card_id = f"q{secrets.token_hex(5)}"
        if msg.get("type") == "ask":
            c: dict[str, Any] = {
                "id": card_id,
                "kind": "question",
                "toolName": "AskQuestion",
                "at": utc_now(),
                "questions": msg.get("questions") or [],
            }
        else:
            verb = str(msg.get("verb") or "Run")
            perms = msg.get("permissions") or []
            c = {
                "id": card_id,
                "kind": "permission",
                "toolName": "Write" if verb == "Write" else "Shell",
                "at": utc_now(),
                "verb": verb,
                "summary": str(msg.get("what") or "")[:300],
                "detail": "\n".join(str(p) for p in perms)[:4000],
                "always": True,
            }
        run.waiting = True
        run.pending[card_id] = PendingPrompt(
            card=c,
            tool_input=msg,
            resolver=lambda decision: self._continue_cursor(run, msg, decision),
        )
        try:
            d = _dir_of(run.key)
            d.mkdir(parents=True, exist_ok=True)
            payload = {
                "id": run.id,
                "key": run.key,
                "sub": run.sub,
                "prompt": run.prompt,
                "cwd": run.cwd,
                "startedAt": run.started_at,
                "endedAt": utc_now(),
                "sessionId": run.session_id,
                "reason": run.reason,
                "card": c,
                "input": msg,
            }
            _waiting_file(run.key).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        except OSError:
            pass
        self._emit("card_created", run.key, run, extra={"card": c}, one_shot=on_event)

    def _continue_cursor(self, run: RunRecord, msg: dict[str, Any], decision: dict[str, Any]) -> None:
        _clear_waiting(run.key)
        once: list[str] = []
        if msg.get("type") == "ask":
            answers = (decision.get("updatedInput") or {}).get("answers") or {}
            lines = "\n".join(f"- {q}: {a}" for q, a in answers.items())
            follow_up = (
                "Slipway: your AskQuestion was reported as skipped, but the user answered it in Slipway:\n"
                f"{lines}\nContinue from where you were."
            )
        elif decision.get("behavior") == "allow":
            once = [str(p) for p in (msg.get("permissions") or [])]
            if decision.get("always"):
                cursor_runner.allow_always(once)
            scope = "from now on" if decision.get("always") else "for this run"
            follow_up = (
                f"Slipway: the user allowed {scope}: {msg.get('what', '')}\n"
                "Run it again and continue from where you were."
            )
        else:
            follow_up = (
                f"Slipway: the user denied: {msg.get('what', '')}\n"
                f"Reason: {decision.get('message') or 'none given'}\n"
                "Continue without it, or stop and report why you can't."
            )
        run.waiting = False

        def _kickoff() -> None:
            try:
                self.start(
                    run.key,
                    run.sub,
                    cwd=run.cwd,
                    resume=run.session_id,
                    follow_up=follow_up,
                    once=once,
                    reason="after your answer in Slipway",
                )
            except Exception as exc:  # noqa: BLE001
                log_line(run.key, f"could not continue: {exc}")

        try:
            loop = asyncio.get_running_loop()
            loop.call_soon(_kickoff)
        except RuntimeError:
            _kickoff()

    def start(
        self,
        key: str,
        sub: str = "",
        *,
        cwd: str | Path | None = None,
        reason: str = "started by you",
        resume: str | None = None,
        follow_up: str | None = None,
        once: Iterable[str] = (),
        on_event: Callable[[dict[str, Any]], Any] | None = None,
    ) -> dict[str, Any]:
        """Start a workflow run for `key`, holding its `run.lock` until completion."""
        if not is_valid_key(key):
            raise SlipwayError("bad ticket key", code=400)
        if sub not in SUBS:
            raise SlipwayError("unknown sub-command", code=400)
        if is_stopped(key):
            raise SlipwayError(f"{key} is stopped. Press Resume first.", code=409)
        existing = self._runs.get(key)
        if existing is not None and existing.status == "running":
            raise SlipwayError(f"{key} already has a run going", code=409)
        if self.active_count() >= MAX_PARALLEL:
            raise SlipwayError(
                f"at most {MAX_PARALLEL} runs at a time; wait for one to finish",
                code=429,
            )
        cwd_str = str(cwd) if cwd is not None else ""
        if not cwd_str or not Path(cwd_str).exists():
            raise SlipwayError(
                "no repo checkout found: add one to repos in ~/.claude/slipway.json",
                code=500,
            )

        prev = existing or self._load_waiting(key)
        if prev is not None and prev.status == "waiting" and not resume:
            prev.pending.clear()
            _clear_waiting(key)
            log_line(key, "a new run replaces the one that was waiting for you")

        resolved_rt = self._runtime_of(key)
        # Preserve backward compatibility for tests that inject a Claude fake runner
        # via set_runner() without pinning runtime="claude" in slipway.json.
        if (
            self._starter is not None
            and self._runtime_of is resolve_runtime
            and not os.environ.get("SLIPWAY_RUNTIME")
            and not raw_config().get("runtime")
            and not (read_state(key) or {}).get("runtime")
        ):
            resolved_rt = "claude"
        runtime = resolved_rt if resolved_rt in VALID_RUNTIMES else "ollama"
        command = f"/slipway {key}{f' {sub}' if sub else ''}"
        prompt = follow_up or command
        run_id = f"r{secrets.token_hex(4)}"
        owner = f"ui:{run_id}"
        ticket_lock.acquire(key, owner=owner, what=command)

        run = RunRecord(
            id=run_id,
            key=key,
            sub=sub,
            prompt=f"{command} (continuing)" if follow_up else command,
            cwd=cwd_str,
            runtime=runtime,
            status="running",
            started_at=utc_now(),
            session_id=resume,
            reason=reason,
        )
        self._runs[key] = run
        rt_note = f", on {provider_label(runtime)}" if runtime != "claude" else ""
        log_line(
            key,
            f"run started: {'your answer, continuing the session' if follow_up else prompt} ({reason}{rt_note})",
        )
        self._emit("run_started", key, run, one_shot=on_event)

        auto = is_auto_approve()
        caps = coordinator_caps()
        env = {
            **clean_env(),
            "SLIPWAY_RUNTIME": runtime,
            "SLIPWAY_LOCK_OWNER": owner,
            "SLIPWAY_LOCK_PID": str(os.getpid()),
        }

        async def _can_use_tool(
            tool_name: str,
            tool_input: dict[str, Any],
            context: Any = None,
        ) -> Any:
            decision_reason = (
                context.get("decisionReason") or context.get("decision_reason")
                if isinstance(context, dict)
                else getattr(context, "decision_reason", None)
            )
            suggestions = (
                context.get("suggestions")
                if isinstance(context, dict)
                else getattr(context, "suggestions", None)
            )
            guard_asked = bool(re.search(r"slipway-guard", str(decision_reason or "")))
            needs_human = tool_name in ("AskUserQuestion", "ExitPlanMode") or guard_asked

            def _allow_result(
                updated_input: dict[str, Any],
                updated_permissions: list[Any] | None = None,
            ) -> Any:
                if runtime == "claude" and PermissionResultAllow is not None and self._starter is None:
                    return PermissionResultAllow(
                        updated_input=updated_input,
                        updated_permissions=updated_permissions,
                    )
                res: dict[str, Any] = {"behavior": "allow", "updatedInput": updated_input}
                if updated_permissions:
                    res["updatedPermissions"] = updated_permissions
                return res

            def _deny_result(message: str) -> Any:
                if runtime == "claude" and PermissionResultDeny is not None and self._starter is None:
                    return PermissionResultDeny(message=message)
                return {"behavior": "deny", "message": message}

            if not needs_human and auto:
                return _allow_result(tool_input)
            if not needs_human and tool_name == "Bash" and read_only_shell(tool_input.get("command"), key):
                return _allow_result(tool_input)
            if (
                not needs_human
                and tool_name in ("Edit", "Write")
                and _own_ticket_file(tool_input.get("file_path"), key)
            ):
                return _allow_result(tool_input)

            c = self._build_card(run, tool_name, tool_input, suggestions)
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[dict[str, Any]] = loop.create_future()

            def _resolve(decision: dict[str, Any]) -> None:
                if not fut.done():
                    fut.set_result(decision)

            run.pending[c["id"]] = PendingPrompt(
                card=c,
                tool_input=tool_input,
                resolver=_resolve,
                suggestions=list(suggestions) if suggestions else None,
            )
            self._emit("card_created", key, run, extra={"card": c}, one_shot=on_event)

            async def _cancel_waiter() -> None:
                await run.cancel_event.wait()
                if run.pending.pop(c["id"], None) is not None and not fut.done():
                    fut.set_result({"behavior": "deny", "message": "The run was stopped in Slipway."})

            waiter = asyncio.create_task(_cancel_waiter())
            try:
                decision = await fut
            finally:
                waiter.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await waiter

            if decision.get("behavior") == "allow":
                return _allow_result(
                    decision.get("updatedInput", tool_input),
                    decision.get("updatedPermissions"),
                )
            return _deny_result(str(decision.get("message") or "Denied by you in Slipway."))

        async def _heartbeat_loop() -> None:
            while True:
                await asyncio.sleep(HEARTBEAT_INTERVAL_SECONDS)
                ticket_lock.heartbeat(key, owner)

        async def _drive() -> None:
            hb_task = asyncio.create_task(_heartbeat_loop())
            try:
                stream: AsyncIterator[Any]
                if runtime == "cursor":
                    starter_fn = (
                        self._provider_starters.get("cursor")
                        or self._cursor_starter
                        or cursor_runner.run_cursor
                    )
                    stream = starter_fn(
                        key=key,
                        prompt=prompt,
                        model=self._cursor_model(key),
                        env=env,
                        cancel_event=run.cancel_event,
                        resume=resume,
                        once=list(once),
                        auto_approve=auto,
                    )
                elif runtime == "ollama":
                    ollama_fn = self._provider_starters.get("ollama") or ollama_runner.run_ollama
                    stream = ollama_fn(
                        key=key,
                        prompt=prompt,
                        model=resolve_model("reason", "ollama", key),
                        cwd=cwd_str,
                        env=env,
                        can_use_tool=_can_use_tool,
                        abort_event=run.cancel_event,
                    )
                elif runtime == "codex":
                    codex_fn = self._provider_starters.get("codex") or codex_runner.run_codex
                    stream = codex_fn(
                        key=key,
                        prompt=prompt,
                        model=resolve_model("reason", "codex", key),
                        cwd=cwd_str,
                        env=env,
                        abort_event=run.cancel_event,
                    )
                elif runtime == "gemini":
                    gemini_fn = self._provider_starters.get("gemini") or gemini_runner.run_gemini
                    stream = gemini_fn(
                        key=key,
                        prompt=prompt,
                        model=resolve_model("reason", "gemini", key),
                        cwd=cwd_str,
                        env=env,
                        abort_event=run.cancel_event,
                    )
                elif self._starter is not None:
                    always_tools = _claude_always()
                    opts_dict: dict[str, Any] = {
                        "cwd": cwd_str,
                        "additional_directories": [str(_dir_of(key))],
                        "setting_sources": ["user", "project", "local"],
                        "can_use_tool": _can_use_tool,
                        "env": env,
                        "max_turns": int(caps["turns"]),
                        "max_budget_usd": float(caps["budget"]),
                        "cancel_event": run.cancel_event,
                    }
                    if always_tools:
                        opts_dict["allowed_tools"] = always_tools
                    stream = self._starter(prompt=prompt, options=opts_dict)
                else:
                    if _sdk_query is None or ClaudeAgentOptions is None:
                        raise RuntimeError("claude-agent-sdk is not installed")
                    always_tools = _claude_always()
                    sdk_opts = ClaudeAgentOptions(
                        cwd=cwd_str,
                        add_dirs=[str(_dir_of(key))],
                        setting_sources=["user", "project", "local"],
                        can_use_tool=_can_use_tool,
                        env=env,
                        max_turns=int(caps["turns"]),
                        max_budget_usd=float(caps["budget"]),
                        allowed_tools=always_tools if always_tools else [],
                    )
                    stream = _sdk_query(prompt=prompt, options=sdk_opts)

                async for msg in stream:
                    if run.cancel_event.is_set():
                        break
                    sid = _extract_init_session(msg)
                    if sid and not run.session_id:
                        run.session_id = sid
                        _register_session(key, sid)
                        self._emit("session_init", key, run, one_shot=on_event)
                    if isinstance(msg, dict) and msg.get("type") in ("ask", "blocked"):
                        self._cursor_card(run, msg, on_event=on_event)
                    res = _extract_result(msg)
                    if res is not None:
                        run.cost = res["total_cost_usd"]
                        run.result = str(res["result"] if res["result"] is not None else "")[:6000]
                        is_err = res["is_error"] or (
                            res["subtype"] is not None and res["subtype"] != "success"
                        )
                        run.status = "failed" if is_err else "done"
                        if run.status == "failed" and not run.error:
                            run.error = _cap_reason(res["subtype"], caps)
                        self._emit("run_result", key, run, one_shot=on_event)

                if run.status == "running":
                    if run.cancel_event.is_set():
                        run.status = "stopped"
                    elif run.waiting:
                        run.status = "waiting"
                    else:
                        run.status = "done"
            except asyncio.CancelledError:
                run.status = "stopped"
            except Exception as exc:  # noqa: BLE001
                run.status = "stopped" if run.cancel_event.is_set() else "failed"
                if run.status == "failed":
                    run.error = str(exc)[:500]
            finally:
                hb_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await hb_task
                ticket_lock.release(key, owner)
                run.ended_at = utc_now()
                if run.status != "waiting":
                    for p in list(run.pending.values()):
                        p.resolver({"behavior": "deny", "message": "The run ended."})
                    run.pending.clear()
                if not run.shutting_down:
                    cost_part = f" (${run.cost:.2f})" if run.cost is not None else ""
                    err_part = f" — {run.error}" if run.error else ""
                    wait_part = " (your answer is needed in Slipway)" if run.status == "waiting" else ""
                    label = "continued session" if follow_up else prompt
                    log_line(key, f"run {run.status}: {label}{cost_part}{err_part}{wait_part}")
                self._emit("run_ended", key, run, one_shot=on_event)

                nxt = run.then
                run.then = None
                if nxt and run.status == "done" and not is_stopped(key) and not run.shutting_down:
                    loop = asyncio.get_running_loop()

                    def _start_next() -> None:
                        try:
                            self.start(key, nxt["sub"], **nxt["opts"])
                        except Exception as exc:  # noqa: BLE001
                            log_line(key, f"could not continue: {exc}")

                    loop.call_soon(_start_next)
                elif nxt:
                    log_line(key, f"not continuing after the run {run.status}: press Continue when ready")

        run.task = asyncio.create_task(_drive())
        return run.summary()

    def start_or_queue(
        self,
        key: str,
        sub: str = "",
        **opts: Any,
    ) -> dict[str, Any]:
        """Start the next run now, or queue it to run right after the ticket's active run finishes."""
        cur = self._runs.get(key)
        if cur is not None and cur.status == "running" and not is_stopped(key):
            cur.then = {"sub": sub, "opts": opts}
            log_line(key, f"will continue after the current run ({opts.get('reason') or 'queued'})")
            return {**cur.summary(), "queued": True}
        return self.start(key, sub, **opts)

    def answer(self, key: str, card_id: str, body: dict[str, Any] | None = None) -> dict[str, bool]:
        """Answer a pending question, plan approval, or permission card for `key`."""
        payload = body or {}
        run = self._runs.get(key) or self._load_waiting(key)
        pending = run.pending.get(card_id) if run is not None else None
        if run is None or pending is None:
            raise SlipwayError("that question was already answered or the run ended", code=404)

        answers: dict[str, str] = {}
        if pending.card["kind"] == "question":
            raw_answers = payload.get("answers")
            ans_dict = raw_answers if isinstance(raw_answers, dict) else {}
            for q in pending.card.get("questions") or []:
                q_text = q["question"]
                val = ans_dict.get(q_text)
                if val is None or (
                    isinstance(val, list) and len(val) == 0
                ) or (not isinstance(val, list) and not str(val).strip()):
                    raise SlipwayError(f'Answer "{q_text}" first.', code=400)
                answers[q_text] = (
                    ", ".join(str(v) for v in val)
                    if isinstance(val, list)
                    else str(val)[:2000]
                )

        run.pending.pop(card_id, None)
        if pending.card["kind"] == "question":
            pending.resolver({"behavior": "allow", "updatedInput": {**pending.tool_input, "answers": answers}})
            log_msg = "answered a question"
        elif payload.get("allow") is True:
            always = bool(pending.card.get("always")) and payload.get("always") is True
            if always and pending.suggestions:
                _remember_claude(list(pending.card.get("rules") or []))
            decision: dict[str, Any] = {
                "behavior": "allow",
                "updatedInput": pending.tool_input,
                "always": always,
            }
            if always and pending.suggestions:
                decision["updatedPermissions"] = _session_permissions(pending.suggestions)
            pending.resolver(decision)
            suffix = " from now on" if always else ""
            log_msg = f"allowed {pending.card['toolName']}{suffix}"
        else:
            pending.resolver(
                {
                    "behavior": "deny",
                    "message": str(payload.get("message") or "Denied by you in Slipway.")[:500],
                }
            )
            log_msg = f"denied {pending.card['toolName']}"

        log_line(key, f"{log_msg} in Slipway")
        self._emit("card_answered", key, run, extra={"cardId": card_id})
        return {"ok": True}

    def stop(self, key: str, processes: Iterable[dict[str, Any]] = ()) -> dict[str, Any]:
        """Write `~/.slipway/<KEY>/STOP`, abort any active run, and SIGTERM headless agent processes."""
        if not is_valid_key(key):
            raise SlipwayError("bad ticket key", code=400)
        d = _dir_of(key)
        d.mkdir(parents=True, exist_ok=True)
        _stop_file(key).write_text(f"stopped in Slipway at {utc_now()}\n", encoding="utf-8")

        run = self._runs.get(key) or self._load_waiting(key)
        _clear_waiting(key)
        if run is not None:
            if run.status == "running":
                run.cancel_event.set()
                if run.task is not None and not run.task.done():
                    run.task.cancel()
            elif run.status == "waiting":
                run.pending.clear()
                run.waiting = False
                run.status = "stopped"

        killed = 0
        my_pid = os.getpid()
        for proc in processes:
            if proc.get("key") != key:
                continue
            for pid in [*(proc.get("descendants") or []), proc.get("pid")]:
                if isinstance(pid, int) and pid > 1 and pid != my_pid:
                    try:
                        os.kill(pid, signal.SIGTERM)
                        killed += 1
                    except OSError:
                        pass

        plural = "s" if killed > 1 else ""
        killed_note = f" ({killed} headless agent{plural} signalled)" if killed else ""
        log_line(key, f"ticket stopped{killed_note}")
        self._emit("ticket_stopped", key, run, extra={"killed": killed})
        return {"stopped": True, "killed": killed}

    def resume(self, key: str, **opts: Any) -> dict[str, Any]:
        """Remove `~/.slipway/<KEY>/STOP` and start a resumed workflow run."""
        if not is_valid_key(key):
            raise SlipwayError("bad ticket key", code=400)
        _stop_file(key).unlink(missing_ok=True)
        log_line(key, "ticket resumed")
        self._emit("ticket_resumed", key)
        return self.start(key, "", reason="resumed", **opts)

    def unblock(self, key: str, **opts: Any) -> dict[str, Any]:
        """Clear `.blocked` in `state.json` and restart the ticket workflow."""
        if not is_valid_key(key):
            raise SlipwayError("bad ticket key", code=400)
        if is_stopped(key):
            raise SlipwayError(f"{key} is stopped. Press Resume first.", code=409)
        existing = self._runs.get(key)
        if existing is not None and existing.status == "running":
            raise SlipwayError(f"{key} already has a run going", code=409)
        if (_dir_of(key) / "state.json").exists():
            update_state(key, lambda s: {**s, "blocked": None})
        log_line(key, "unblocked in Slipway")
        return self.start(key, "", reason="unblocked by you in Slipway", **opts)

    def status(self, key: str) -> dict[str, Any]:
        """Return `{stopped: bool, run: dict | None}` for `key`."""
        run = self._runs.get(key) or self._load_waiting(key)
        return {
            "stopped": is_valid_key(key) and is_stopped(key),
            "run": run.summary() if run is not None else None,
        }

    def active_count(self) -> int:
        """Return number of currently running ticket workflows."""
        return sum(1 for r in self._runs.values() if r.status == "running")

    async def shutdown(
        self,
        processes: Iterable[dict[str, Any]] = (),
        *,
        grace_seconds: float = SHUTDOWN_GRACE_SECONDS,
    ) -> dict[str, int]:
        """Abort every running workflow, SIGTERM/SIGKILL headless agents, and release locks."""
        running = [r for r in self._runs.values() if r.status == "running"]
        keys = {r.key for r in running}
        for run in running:
            run.shutting_down = True
            run.cancel_event.set()
            if run.task is not None and not run.task.done():
                run.task.cancel()

        pids: list[int] = []
        my_pid = os.getpid()
        for proc in processes:
            if proc.get("key") not in keys:
                continue
            for pid in [*(proc.get("descendants") or []), proc.get("pid")]:
                if isinstance(pid, int) and pid > 1 and pid != my_pid:
                    try:
                        os.kill(pid, signal.SIGTERM)
                        pids.append(pid)
                    except OSError:
                        pass

        for run in running:
            sig_note = f" ({len(pids)} process(es) signalled)" if pids else ""
            log_line(run.key, f"run stopped: Slipway shut down{sig_note}; press Continue when it is back")
            ticket_lock.release(run.key, f"ui:{run.id}")

        if pids and grace_seconds > 0:
            await asyncio.sleep(grace_seconds)
            for pid in pids:
                try:
                    os.kill(pid, 0)
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass

        for run in running:
            if run.task is not None:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await run.task

        return {"runs": len(running), "signalled": len(pids)}


def parse_ticket_processes(ps_output: str) -> list[dict[str, Any]]:
    """Parse `/bin/ps -Ao pid=,ppid=,args=` output into headless ticket process trees.

    Detects BOTH Python CLI invocations (`slipway run-agent`, `slipway review`, `python -m slipway ...`)
    and legacy shell scripts (`run-agent.sh`, `bundled-review.sh`).
    """
    rows: list[dict[str, Any]] = []
    for line in ps_output.splitlines():
        m = _PS_LINE_RE.match(line.strip())
        if m:
            rows.append({"pid": int(m.group(1)), "ppid": int(m.group(2)), "args": m.group(3)})

    kids: dict[int, list[int]] = {}
    for row in rows:
        kids.setdefault(row["ppid"], []).append(row["pid"])

    def _tree(pid: int, seen: set[int] | None = None) -> list[int]:
        visited = set() if seen is None else seen
        out: list[int] = []
        for child in kids.get(pid, []):
            if child in visited:
                continue
            visited.add(child)
            out.append(child)
            out.extend(_tree(child, visited))
        return out

    k_pat = key_src()
    legacy_re = re.compile(rf"(?:run-agent|bundled-review)\.sh\s+\S+\s+({k_pat})\s+\S+")
    cli_re = re.compile(
        rf"(?:\bslipway(?:\.py)?|\bpython3?(?:\.\d+)?\s+-m\s+slipway(?:\.cli\.main)?)\s+"
        rf"(?:run-agent|review)\s+\S+\s+({k_pat})(?:\s|$)"
    )

    matched: list[dict[str, Any]] = []
    for row in rows:
        args = row["args"]
        m_cli = cli_re.search(args)
        m_leg = legacy_re.search(args) if m_cli is None else None
        hit = m_cli or m_leg
        if hit is not None:
            matched.append(
                {
                    "pid": row["pid"],
                    "key": hit.group(1),
                    "descendants": _tree(row["pid"]),
                }
            )
    return matched


async def ticket_processes() -> list[dict[str, Any]]:
    """Inspect active OS processes for any ticket's headless agents and their descendants."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "/bin/ps",
            "-Ao",
            "pid=,ppid=,args=",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await proc.communicate()
        if proc.returncode != 0:
            return []
        return parse_ticket_processes(stdout.decode("utf-8", errors="replace"))
    except OSError:
        return []


# Default module-level conductor instance & convenience API (parity with conductor.mjs)
_default = Conductor()

set_runner = _default.set_runner
set_cursor_runner = _default.set_cursor_runner
set_provider_runner = _default.set_provider_runner
set_event_listener = _default.set_event_listener
add_event_listener = _default.add_event_listener
remove_event_listener = _default.remove_event_listener
start = _default.start
start_or_queue = _default.start_or_queue
answer = _default.answer
stop = _default.stop
resume = _default.resume
unblock = _default.unblock
status = _default.status
active_count = _default.active_count
shutdown = _default.shutdown
reset = _default.reset

# Legacy camelCase aliases for convenient callers
startOrQueue = start_or_queue
activeCount = active_count
isStopped = is_stopped
logLine = log_line
isAutoApprove = is_auto_approve
coordinatorCaps = coordinator_caps
cleanEnv = clean_env
ticketProcesses = ticket_processes
setRunner = set_runner
setCursorRunner = set_cursor_runner

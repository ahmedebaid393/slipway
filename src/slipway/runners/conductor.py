"""Async Slipway workflow conductor facade (Python `claude-agent-sdk`, Cursor, Ollama, Codex, Gemini)."""

from __future__ import annotations

import asyncio
import os
import secrets
from collections.abc import AsyncIterator, Callable, Iterable
from pathlib import Path
from typing import Any

from slipway import SlipwayError
from slipway import lock as ticket_lock
from slipway.config import raw_config, resolve_model, resolve_runtime
from slipway.keys import is_valid_key
from slipway.providers import VALID_RUNTIMES, provider_label
from slipway.runners import conductor_cards as _cards
from slipway.runners import conductor_exec as _exec
from slipway.runners import conductor_models as _models
from slipway.runners import conductor_procs as _procs
from slipway.runners.conductor_models import (
    HEARTBEAT_INTERVAL_SECONDS,
    MAX_PARALLEL,
    SHUTDOWN_GRACE_SECONDS,
    SUBS,
    PendingPrompt,
    RunRecord,
    clean_env,
    coordinator_caps,
    is_auto_approve,
    is_stopped,
    log_line,
)
from slipway.runners.conductor_procs import (
    ClaudeAgentOptions,
    PermissionResultAllow,
    PermissionResultDeny,
    _sdk_query,
    parse_ticket_processes,
    ticket_processes,
)
from slipway.state import read_state, update_state, utc_now


class Conductor:
    """Stateful async workflow conductor managing per-ticket runs, locks, cards, and telemetry events."""

    def __init__(self, *, on_event: Callable[[dict[str, Any]], Any] | None = None) -> None:
        self._runs: dict[str, RunRecord] = {}
        self._starter: Callable[..., AsyncIterator[Any]] | None = None
        self._cursor_starter: Callable[..., AsyncIterator[Any]] | None = None
        self._provider_starters: dict[str, Callable[..., AsyncIterator[Any]]] = {}
        self._runtime_of: Callable[[str], str] = resolve_runtime
        self._cursor_model: Callable[[str], str] = lambda key: resolve_model("reason", "cursor", key)
        self._listeners: list[Callable[[dict[str, Any]], Any]] = [on_event] if on_event is not None else []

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

    def set_provider_runner(self, provider: str, fn: Callable[..., AsyncIterator[Any]] | None) -> None:
        """Register a TRUSTED TEST-ONLY provider adapter (rejected outside temp HOME)."""
        from slipway.docs import is_test_home

        if fn is not None and not is_test_home():
            raise SlipwayError("set_provider_runner() is restricted to test environments", code=403)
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
        _exec.emit_event(self._listeners, event, key, run, extra=extra, one_shot=one_shot)

    @staticmethod
    async def _await_safely(awaitable: Any) -> None:
        await _exec._await_safely(awaitable)

    def _build_card(
        self, run: RunRecord, tool_name: str, tool_input: dict[str, Any], suggestions: Iterable[Any] | None = None
    ) -> dict[str, Any]:
        return _cards.build_card(run, tool_name, tool_input, suggestions)

    def _load_waiting(self, key: str) -> RunRecord | None:
        return _cards.load_waiting(self._runs, key, self._continue_cursor)

    def _cursor_card(
        self, run: RunRecord, msg: dict[str, Any], on_event: Callable[[dict[str, Any]], Any] | None = None
    ) -> None:
        _cards.create_cursor_card(run, msg, emit=self._emit, continue_cb=self._continue_cursor, on_event=on_event)

    def _continue_cursor(self, run: RunRecord, msg: dict[str, Any], decision: dict[str, Any]) -> None:
        _cards.continue_cursor(run, msg, decision, self.start)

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
            raise SlipwayError(f"at most {MAX_PARALLEL} runs at a time; wait for one to finish", code=429)
        cwd_str = str(cwd) if cwd is not None else ""
        if not cwd_str or not Path(cwd_str).exists():
            raise SlipwayError("no repo checkout found: add one to repos in ~/.claude/slipway.json", code=500)

        prev = existing or self._load_waiting(key)
        if prev is not None and prev.status == "waiting" and not resume:
            prev.pending.clear()
            _models._clear_waiting(key)
            log_line(key, "a new run replaces the one that was waiting for you")

        resolved_rt = self._runtime_of(key)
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
            id=run_id, key=key, sub=sub, prompt=f"{command} (continuing)" if follow_up else command,
            cwd=cwd_str, runtime=runtime, status="running", started_at=utc_now(),
            session_id=resume, reason=reason,
        )
        self._runs[key] = run
        rt_note = f", on {provider_label(runtime)}" if runtime != "claude" else ""
        log_line(key, f"run started: {'your answer, continuing the session' if follow_up else prompt} ({reason}{rt_note})")
        self._emit("run_started", key, run, one_shot=on_event)

        auto, caps = is_auto_approve(), coordinator_caps()
        env = {**clean_env(), "SLIPWAY_RUNTIME": runtime, "SLIPWAY_LOCK_OWNER": owner, "SLIPWAY_LOCK_PID": str(os.getpid())}
        can_use_tool = _exec.make_can_use_tool(
            run=run, key=key, runtime=runtime, auto=auto,
            has_starter=self._starter is not None, emit=self._emit, on_event=on_event,
        )

        def _stream_factory() -> AsyncIterator[Any]:
            return _procs.open_provider_stream(
                runtime=runtime, key=key, prompt=prompt, cwd_str=cwd_str, env=env, caps=caps,
                run=run, resume=resume, once=once, auto=auto, can_use_tool=can_use_tool,
                starter=self._starter, cursor_starter=self._cursor_starter,
                provider_starters=self._provider_starters, cursor_model_fn=self._cursor_model,
            )

        run.task = asyncio.create_task(_exec.drive_run(
            run=run, key=key, owner=owner, prompt=prompt, follow_up=follow_up, caps=caps,
            stream_factory=_stream_factory, emit=self._emit, cursor_card_fn=self._cursor_card,
            start_fn=self.start, on_event=on_event,
        ))
        return run.summary()

    def start_or_queue(self, key: str, sub: str = "", **opts: Any) -> dict[str, Any]:
        """Start the next run now, or queue it to run right after the ticket's active run finishes."""
        cur = self._runs.get(key)
        if cur is not None and cur.status == "running" and not is_stopped(key):
            cur.then = {"sub": sub, "opts": opts}
            log_line(key, f"will continue after the current run ({opts.get('reason') or 'queued'})")
            return {**cur.summary(), "queued": True}
        return self.start(key, sub, **opts)

    def answer(self, key: str, card_id: str, body: dict[str, Any] | None = None) -> dict[str, bool]:
        """Answer a pending question, plan approval, or permission card for `key`."""
        return _cards.answer_card(self._runs, self._load_waiting, key, card_id, body, self._emit)

    def stop(self, key: str, processes: Iterable[dict[str, Any]] = ()) -> dict[str, Any]:
        """Write `~/.slipway/<KEY>/STOP`, abort any active run, and SIGTERM headless agent processes."""
        run = (self._runs.get(key) or self._load_waiting(key)) if is_valid_key(key) else None
        return _procs.stop_ticket(key, processes, run=run, emit=self._emit)

    def resume(self, key: str, **opts: Any) -> dict[str, Any]:
        """Remove `~/.slipway/<KEY>/STOP` and start a resumed workflow run."""
        if not is_valid_key(key):
            raise SlipwayError("bad ticket key", code=400)
        _models._stop_file(key).unlink(missing_ok=True)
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
        if (_models._dir_of(key) / "state.json").exists():
            update_state(key, lambda s: {**s, "blocked": None})
        log_line(key, "unblocked in Slipway")
        return self.start(key, "", reason="unblocked by you in Slipway", **opts)

    def status(self, key: str) -> dict[str, Any]:
        """Return `{stopped: bool, run: dict | None}` for `key`."""
        run = self._runs.get(key) or self._load_waiting(key)
        return {"stopped": is_valid_key(key) and is_stopped(key), "run": run.summary() if run is not None else None}

    def active_count(self) -> int:
        """Return number of currently running ticket workflows."""
        return sum(1 for r in self._runs.values() if r.status == "running")

    async def shutdown(self, processes: Iterable[dict[str, Any]] = (), *, grace_seconds: float = SHUTDOWN_GRACE_SECONDS) -> dict[str, int]:
        """Abort every running workflow, SIGTERM/SIGKILL headless agents, and release locks."""
        return await _procs.shutdown_runs(self._runs, processes, grace_seconds=grace_seconds)


_default = Conductor()
set_runner, set_cursor_runner, set_provider_runner = _default.set_runner, _default.set_cursor_runner, _default.set_provider_runner
set_event_listener, add_event_listener, remove_event_listener = _default.set_event_listener, _default.add_event_listener, _default.remove_event_listener
start, start_or_queue, answer, stop = _default.start, _default.start_or_queue, _default.answer, _default.stop
resume, unblock, status, active_count, shutdown, reset = _default.resume, _default.unblock, _default.status, _default.active_count, _default.shutdown, _default.reset
startOrQueue, activeCount, isStopped, logLine = start_or_queue, active_count, is_stopped, log_line
isAutoApprove, coordinatorCaps, cleanEnv, ticketProcesses = is_auto_approve, coordinator_caps, clean_env, ticket_processes
setRunner, setCursorRunner = set_runner, set_cursor_runner

__all__ = [
    "HEARTBEAT_INTERVAL_SECONDS", "MAX_PARALLEL", "SHUTDOWN_GRACE_SECONDS", "SUBS",
    "ClaudeAgentOptions", "Conductor", "PendingPrompt", "PermissionResultAllow", "PermissionResultDeny",
    "RunRecord", "_default", "_sdk_query", "activeCount", "active_count", "add_event_listener",
    "answer", "cleanEnv", "clean_env", "coordinatorCaps", "coordinator_caps", "isAutoApprove",
    "isStopped", "is_auto_approve", "is_stopped", "logLine", "log_line", "parse_ticket_processes",
    "remove_event_listener", "reset", "resume", "setCursorRunner", "setRunner", "set_cursor_runner",
    "set_event_listener", "set_provider_runner", "set_runner", "shutdown", "start", "startOrQueue",
    "start_or_queue", "status", "stop", "ticketProcesses", "ticket_processes", "unblock",
]

"""Async run execution loop and `can_use_tool` permission callback for the conductor."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import re
from collections.abc import AsyncIterator, Callable
from typing import Any

from slipway import lock as ticket_lock
from slipway.readonly import read_only_shell
from slipway.runners.conductor_cards import build_card
from slipway.runners.conductor_models import (
    HEARTBEAT_INTERVAL_SECONDS,
    PendingPrompt,
    RunRecord,
    _cap_reason,
    _extract_init_session,
    _extract_result,
    _own_ticket_file,
    _register_session,
    is_stopped,
    log_line,
)
from slipway.runners.conductor_procs import (
    ClaudeAgentOptions,
    PermissionResultAllow,
    PermissionResultDeny,
    _sdk_query,
    open_provider_stream,
)
from slipway.state import utc_now


async def _await_safely(awaitable: Any) -> None:
    with contextlib.suppress(Exception):
        await awaitable


def emit_event(
    listeners: list[Callable[[dict[str, Any]], Any]],
    event: str,
    key: str,
    run: RunRecord | None = None,
    *,
    extra: dict[str, Any] | None = None,
    one_shot: Callable[[dict[str, Any]], Any] | None = None,
) -> None:
    """Broadcast a conductor lifecycle event to persistent and one-shot listeners."""
    payload: dict[str, Any] = {
        "type": "conductor",
        "event": event,
        "key": key,
        "run": run.summary() if run is not None else None,
        "ts": utc_now(),
    }
    if extra:
        payload.update(extra)
    callbacks = list(listeners)
    if one_shot is not None and one_shot not in callbacks:
        callbacks.append(one_shot)
    for cb in callbacks:
        try:
            res = cb(payload)
            if inspect.isawaitable(res):
                with contextlib.suppress(RuntimeError):
                    asyncio.get_running_loop().create_task(_await_safely(res))
        except Exception:  # noqa: BLE001, S110
            pass


def make_can_use_tool(
    *,
    run: RunRecord,
    key: str,
    runtime: str,
    auto: bool,
    has_starter: bool,
    emit: Callable[..., None],
    on_event: Callable[[dict[str, Any]], Any] | None,
) -> Callable[..., Any]:
    """Create the async `can_use_tool` callback gating tool calls through Slipway approval cards."""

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
            if runtime == "claude" and PermissionResultAllow is not None and not has_starter:
                return PermissionResultAllow(
                    updated_input=updated_input,
                    updated_permissions=updated_permissions,
                )
            res: dict[str, Any] = {"behavior": "allow", "updatedInput": updated_input}
            if updated_permissions:
                res["updatedPermissions"] = updated_permissions
            return res

        def _deny_result(message: str) -> Any:
            if runtime == "claude" and PermissionResultDeny is not None and not has_starter:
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

        c = build_card(run, tool_name, tool_input, suggestions)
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
        emit("card_created", key, run, extra={"card": c}, one_shot=on_event)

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

    return _can_use_tool


async def drive_run(
    *,
    run: RunRecord,
    key: str,
    owner: str,
    prompt: str,
    follow_up: str | None,
    caps: dict[str, float | int],
    stream_factory: Callable[[], AsyncIterator[Any]],
    emit: Callable[..., None],
    cursor_card_fn: Callable[..., None],
    start_fn: Callable[..., dict[str, Any]],
    on_event: Callable[[dict[str, Any]], Any] | None,
) -> None:
    """Drive a run stream with lock heartbeats, event emission, cleanup, and queued follow-up."""

    async def _heartbeat_loop() -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_INTERVAL_SECONDS)
            ticket_lock.heartbeat(key, owner)

    hb_task = asyncio.create_task(_heartbeat_loop())
    try:
        stream = stream_factory()
        async for msg in stream:
            if run.cancel_event.is_set():
                break
            sid = _extract_init_session(msg)
            if sid and not run.session_id:
                run.session_id = sid
                _register_session(key, sid)
                emit("session_init", key, run, one_shot=on_event)
            if isinstance(msg, dict) and msg.get("type") in ("ask", "blocked"):
                cursor_card_fn(run, msg, on_event=on_event)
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
                emit("run_result", key, run, one_shot=on_event)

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
        emit("run_ended", key, run, one_shot=on_event)

        nxt = run.then
        run.then = None
        if nxt and run.status == "done" and not is_stopped(key) and not run.shutting_down:
            loop = asyncio.get_running_loop()

            def _start_next() -> None:
                try:
                    start_fn(key, nxt["sub"], **nxt["opts"])
                except Exception as exc:  # noqa: BLE001
                    log_line(key, f"could not continue: {exc}")

            loop.call_soon(_start_next)
        elif nxt:
            log_line(key, f"not continuing after the run {run.status}: press Continue when ready")


__all__ = [
    "ClaudeAgentOptions",
    "PermissionResultAllow",
    "PermissionResultDeny",
    "_sdk_query",
    "drive_run",
    "emit_event",
    "make_can_use_tool",
    "open_provider_stream",
]

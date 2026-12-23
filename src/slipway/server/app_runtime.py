"""Runtime info, model discovery, test fakes, watcher callbacks, and lifespan for Slipway."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import signal
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI

from slipway import APP_NAME, SlipwayError
from slipway import notify as mac_notify
from slipway.config import get_config, raw_config, resolve_model, resolve_runtime, slipway_dir
from slipway.docs import is_test_home
from slipway.metrics import compute_metrics
from slipway.providers import (
    PROVIDER_ORDER,
    PROVIDERS,
    VALID_RUNTIMES,
    detect_available_providers,
    list_ollama_models,
    ollama_base_url,
    ollama_installed_models,
    serialize_providers,
)
from slipway.runners import conductor as default_conductor
from slipway.server import collect, watcher
from slipway.server.app_helpers import CLAUDE_MODELS, TIERS, ServerContext
from slipway.state import update_state, utc_now

_cursor_models_cache: dict[str, Any] = {"at": 0.0, "list": []}
_cursor_models_task: asyncio.Task[dict[str, list[str]]] | None = None


def _runtime_info() -> dict[str, Any]:
    raw = raw_config()
    configured = raw.get("models") if isinstance(raw.get("models"), dict) else {}
    auto_approve = default_conductor.is_auto_approve()
    base_url = ollama_base_url(raw)
    providers_meta = serialize_providers()
    models = {rt: {tier: resolve_model(tier, rt) for tier in TIERS} for rt in PROVIDER_ORDER}
    if is_test_home():
        explicit_rt = raw.get("runtime") if isinstance(raw.get("runtime"), str) else ""
        default_rt = explicit_rt if explicit_rt in VALID_RUNTIMES else "claude"
        return {
            "default": default_rt,
            "available": {rt: True for rt in PROVIDER_ORDER},
            "models": models,
            "configured": configured,
            "autoApprove": auto_approve,
            "providers": providers_meta,
            "ollamaBaseUrl": base_url,
            "ollamaInstalled": [],
        }
    return {
        "default": resolve_runtime(),
        "available": detect_available_providers(probe_ollama=True),
        "models": models,
        "configured": configured,
        "autoApprove": auto_approve,
        "providers": providers_meta,
        "ollamaBaseUrl": base_url,
        "ollamaInstalled": ollama_installed_models(base_url),
    }


async def _model_list() -> dict[str, list[str]]:
    global _cursor_models_task
    now = time.time()

    def _base_lists(cursor_list: list[str], ollama_live: list[str]) -> dict[str, list[str]]:
        return {
            "ollama": list(dict.fromkeys([*ollama_live, *PROVIDERS["ollama"].presets])),
            "claude": list(CLAUDE_MODELS),
            "cursor": list(cursor_list),
            "codex": list(PROVIDERS["codex"].presets),
            "gemini": list(PROVIDERS["gemini"].presets),
        }

    if is_test_home():
        return _base_lists(list(_cursor_models_cache["list"]), [])

    ollama_live = await list_ollama_models()
    if (now - _cursor_models_cache["at"]) < 3600:
        return _base_lists(list(_cursor_models_cache["list"]), ollama_live)

    if _cursor_models_task is None or _cursor_models_task.done():

        async def _fetch() -> dict[str, list[str]]:
            try:
                proc = await asyncio.create_subprocess_exec(
                    "agent", "models", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
                )
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=20.0)
                if proc.returncode == 0:
                    parsed = [
                        m.group(1)
                        for line in stdout.decode("utf-8", errors="replace").splitlines()
                        if (m := re.match(r"^([\w.-]+) - ", line))
                    ]
                    if parsed:
                        _cursor_models_cache["at"] = time.time()
                        _cursor_models_cache["list"] = parsed
            except (OSError, TimeoutError):
                pass
            return _base_lists(list(_cursor_models_cache["list"]), ollama_live)

        _cursor_models_task = asyncio.create_task(_fetch())
    return await _cursor_models_task


def _refresh_metrics(ctx: ServerContext, tickets: list[dict[str, Any]]) -> None:
    now_s = time.time()
    metrics_at: dict[str, float] = ctx.state_flags["metrics_at"]
    for t in tickets:
        if t.get("stage") not in ("in-review", "merged"):
            continue
        key = str(t.get("key") or "")
        if not key or (now_s - metrics_at.get(key, 0.0)) < 300.0:
            continue
        tdir = slipway_dir() / key
        try:
            fresh = (tdir / "metrics.json").stat().st_mtime >= (tdir / "log.md").stat().st_mtime
        except OSError:
            fresh = False
        metrics_at[key] = now_s
        if not fresh:
            with contextlib.suppress(SlipwayError, OSError):
                compute_metrics(key, write=True)


def _stop_watch(ctx: ServerContext, key: str, why: str) -> None:
    now_iso = utc_now()
    with contextlib.suppress(SlipwayError, OSError):
        update_state(key, lambda s: {**s, "watch": {**dict(s.get("watch") or {}), "cron": None, "stoppedAt": now_iso, "stopReason": why}})
    default_conductor.log_line(key, f"watch stopped: {why}")
    if ctx.mac_notify_enabled:
        mac_notify.show(f"{APP_NAME} · {key}", f"PR watch stopped: {why}")


def _main_closed(ctx: ServerContext, key: str, st: Any) -> None:
    merged = str(st) == "MERGED"
    target = get_config()["mergeTarget"]
    why = f"the PR to {target} is {str(st).lower()}"
    now_iso = utc_now()

    def _upd(s: dict[str, Any]) -> dict[str, Any]:
        w = {**dict(s.get("watch") or {}), "cron": None, "stoppedAt": now_iso, "stopReason": why}
        return {**s, "watch": w, **({"stage": "merged"} if merged else {})}

    with contextlib.suppress(SlipwayError, OSError):
        update_state(key, _upd)
    default_conductor.log_line(key, f"the PR to {target} is {str(st).lower()}; watch stopped")
    if ctx.mac_notify_enabled:
        msg = f"PR to {target} merged: any deployment and Done are yours" if merged else f"PR to {target} closed"
        mac_notify.show(f"{APP_NAME} · {key}", msg)


def build_lifespan(ctx: ServerContext, *, start_background: bool) -> Any:
    """Create the FastAPI lifespan context manager for background watchers and clean shutdown."""
    watch_deps = {
        "start_run": lambda k: ctx.cond.start(k, "watch-tick", cwd=ctx.run_cwd(), reason="PR watch tick"),
        "log": lambda k, txt: default_conductor.log_line(k, txt),
        "stop_watch": lambda key, why: _stop_watch(ctx, key, why),
        "main_closed": lambda key, st: _main_closed(ctx, key, st),
    }

    async def _background_tick() -> None:
        if ctx.state_flags["bg_busy"]:
            return
        ctx.state_flags["bg_busy"] = True
        try:
            ov = await asyncio.to_thread(ctx.overview_now)
            started = await watcher.run_pass(ov["tickets"], watch_deps, stop_all=bool(ov["stop"]))
            for key in started:
                print(f"{utc_now()} {key} watch tick started", flush=True)
            await asyncio.to_thread(_refresh_metrics, ctx, ov["tickets"])
            diff = mac_notify.diff_notifications(ctx.state_flags["seen_alerts"], ov["tickets"])
            ctx.state_flags["seen_alerts"] = diff["ids"]
            if ctx.mac_notify_enabled:
                for item in mac_notify.format_lines(diff["fresh"]):
                    mac_notify.show(item["title"], item["text"])
            if ctx.telemetry_hub.client_count > 0:
                await ctx.telemetry_hub.broadcast_overview(ov)
        except Exception as exc:  # noqa: BLE001
            print(f"Slipway background: {exc}", flush=True)
        finally:
            ctx.state_flags["bg_busy"] = False

    async def _on_conductor_event(_event: dict[str, Any]) -> None:
        await ctx.push_telemetry(force=True)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        bg_tasks: list[asyncio.Task[Any]] = []
        listener_added = False
        if start_background:
            if hasattr(ctx.cond, "add_event_listener"):
                ctx.cond.add_event_listener(_on_conductor_event)
                listener_added = True
            bg_tasks.append(asyncio.create_task(asyncio.to_thread(collect.overview)))
            bg_tasks.append(asyncio.create_task(asyncio.to_thread(ctx.whoami)))
            bg_tasks.append(asyncio.create_task(_model_list()))

            async def _watch_loop() -> None:
                await asyncio.sleep(5.0)
                while True:
                    await _background_tick()
                    await asyncio.sleep(30.0)

            async def _telemetry_loop() -> None:
                last_ping = time.monotonic()
                while True:
                    await asyncio.sleep(2.0)
                    if ctx.state_flags["restart_pending"] and ctx.cond.active_count() == 0:
                        os.kill(os.getpid(), signal.SIGTERM)
                        return
                    if ctx.telemetry_hub.client_count > 0:
                        await ctx.push_telemetry(force=False)
                        now_m = time.monotonic()
                        if now_m - last_ping >= 20.0:
                            await ctx.telemetry_hub.broadcast_ping()
                            last_ping = now_m

            bg_tasks.append(asyncio.create_task(_watch_loop()))
            bg_tasks.append(asyncio.create_task(_telemetry_loop()))
            if hasattr(signal, "SIGUSR2"):
                with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
                    asyncio.get_running_loop().add_signal_handler(
                        signal.SIGUSR2,
                        lambda: ctx.state_flags.__setitem__("restart_pending", True),
                    )
        try:
            yield
        finally:
            if listener_added and hasattr(ctx.cond, "remove_event_listener"):
                ctx.cond.remove_event_listener(_on_conductor_event)
            for task in bg_tasks:
                task.cancel()
            for task in bg_tasks:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            with contextlib.suppress(Exception):
                procs = await default_conductor.ticket_processes()
                await ctx.cond.shutdown(procs)
            ctx.term_mgr.kill_all()
            await ctx.telemetry_hub.close_all()

    return lifespan

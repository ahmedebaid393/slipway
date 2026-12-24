"""Background PR watcher for Slipway tickets with `state.watch.cron == "slipway-ui"`.

Every TICK_MS (10 min) per watched ticket, runs the read-only PR snapshot (no LLM cost).
Only when events occur (check failure, conflict, new review threads/comments, review decision)
does it start `/slipway <KEY> watch-tick` through the conductor.
Stop conditions (7-day limit, blocked ticket, merged/closed main PR) are enforced deterministically.
"""

from __future__ import annotations

import asyncio
import datetime
import inspect
import json
import os
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from slipway.config import slipway_dir
from slipway.keys import is_sandbox_key

TICK_MS = 10 * 60 * 1000
MAX_WATCH_MS = 7 * 24 * 3600 * 1000
NO_CHANGE_LOG_MS = 3600 * 1000

_mem: dict[str, dict[str, Any]] = {}


def _now_ms() -> float:
    return time.time() * 1000.0


def _iso_from_ms(ms: float) -> str:
    return (
        datetime.datetime.fromtimestamp(ms / 1000.0, tz=datetime.UTC)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _parse_iso_ms(ts: Any) -> float | None:
    if not isinstance(ts, str) or not ts:
        return None
    try:
        dt = datetime.datetime.fromisoformat(ts)
        return dt.timestamp() * 1000.0
    except ValueError:
        return None


def _tick_file(key: str) -> Path:
    return slipway_dir() / key / "watch-ticks.json"


def _load(key: str) -> dict[str, Any]:
    if key not in _mem:
        try:
            data = json.loads(_tick_file(key).read_text(encoding="utf-8"))
            _mem[key] = data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            _mem[key] = {}
    return _mem[key]


def _save(key: str, patch: dict[str, Any]) -> None:
    val = {**_load(key), **patch}
    _mem[key] = val
    tf = _tick_file(key)
    try:
        tf.parent.mkdir(parents=True, exist_ok=True)
        tmp = tf.with_name(f"{tf.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(val) + "\n", encoding="utf-8")
        os.replace(tmp, tf)
    except OSError:
        pass


def _is_sandbox(ticket: dict[str, Any] | None) -> bool:
    if not ticket:
        return False
    return bool(ticket.get("sandbox")) or is_sandbox_key(str(ticket.get("key") or ""))


CONSOLE_WATCH_MODES = frozenset({"console", "slipway", "slipway-ui"})


def slipway_ui_watch(ticket: dict[str, Any] | None) -> bool:
    if not ticket or _is_sandbox(ticket):
        return False
    watch = ticket.get("watch")
    return isinstance(watch, dict) and watch.get("cron") in CONSOLE_WATCH_MODES


is_watched = slipway_ui_watch


def watched(ticket: dict[str, Any] | None) -> bool:
    return slipway_ui_watch(ticket) and (ticket or {}).get("stage") == "in-review"


def _is_idle(ticket: dict[str, Any]) -> bool:
    ctrl = ticket.get("control") or {}
    if ctrl.get("stopped"):
        return False
    run = ctrl.get("run") or {}
    return run.get("status") != "running"


def due(
    tickets: list[dict[str, Any]],
    *,
    now: float | None = None,
    stop_all: bool = False,
) -> list[str]:
    """Return keys of watched tickets that are due for a PR snapshot tick."""
    if stop_all:
        return []
    cur_now = _now_ms() if now is None else now
    out: list[str] = []
    for t in tickets:
        key = str(t.get("key") or "")
        if not key:
            continue
        if (
            watched(t)
            and not t.get("blocked")
            and _is_idle(t)
            and cur_now - float(_load(key).get("at") or 0) >= TICK_MS
        ):
            out.append(key)
    return out


async def default_snapshot(key: str, repo: str) -> dict[str, Any]:
    """Run read-only PR snapshot for (repo, key) without saving baseline."""
    from slipway.git import pr as git_pr

    fn = getattr(git_pr, "pr_snapshot", None) or getattr(git_pr, "snapshot", None)
    if fn is None:
        raise RuntimeError("slipway.git.pr.pr_snapshot is unavailable")
    return await asyncio.to_thread(fn, repo, key, save=False)


SnapshotFn = Callable[[str, str], dict[str, Any] | Awaitable[dict[str, Any]]]


async def run_pass(
    tickets: list[dict[str, Any]],
    deps: dict[str, Callable[..., Any]],
    *,
    now: float | None = None,
    stop_all: bool = False,
) -> list[str]:
    """Execute one PR-watch pass across all tickets. Returns keys for which a run was started."""
    cur_now = _now_ms() if now is None else now
    snapshot_fn: SnapshotFn = deps.get("snapshot") or default_snapshot
    started: list[str] = []
    if stop_all:
        return started

    ended: set[str] = set()
    for t in tickets:
        if not (slipway_ui_watch(t) and _is_idle(t)):
            continue
        key = str(t.get("key") or "")
        watch = t.get("watch") or {}
        started_ms = _parse_iso_ms(watch.get("started"))
        if started_ms is not None and (cur_now - started_ms) > MAX_WATCH_MS:
            deps["stop_watch"](key, "the 7-day limit")
            ended.add(key)
            continue
        if t.get("blocked"):
            deps["stop_watch"](key, "the ticket is blocked")
            ended.add(key)
            continue

    by_key = {str(t.get("key") or ""): t for t in tickets}
    for key in due(tickets, now=cur_now, stop_all=stop_all):
        if key in ended:
            continue
        t = by_key.get(key)
        if not t:
            continue
        events: list[dict[str, Any]] = []
        try:
            for repo in t.get("repos") or []:
                res = snapshot_fn(key, repo)
                if inspect.isawaitable(res):
                    res = await res
                for ev in (res or {}).get("events") or []:
                    events.append({**ev, "repo": repo})
        except Exception as exc:  # noqa: BLE001
            _save(key, {"at": cur_now, "error": str(exc)})
            continue

        closed_events = [e for e in events if e.get("type") == "main_closed"]
        closed_repos = {str(e.get("repo") or "") for e in closed_events}
        ticket_repos = [str(r) for r in (t.get("repos") or []) if r]
        if closed_events and (not ticket_repos or closed_repos >= set(ticket_repos)):
            _save(key, {"at": cur_now, "error": None})
            all_merged = all(e.get("state") == "MERGED" for e in closed_events)
            deps["main_closed"](key, "MERGED" if all_merged else closed_events[0].get("state"))
            continue
        events = [e for e in events if e.get("type") != "main_closed"]

        if not events:
            prev = _load(key)
            logged_at = float(prev.get("loggedAt") or 0)
            patch: dict[str, Any] = {"at": cur_now, "error": None}
            should_log = (cur_now - logged_at) >= NO_CHANGE_LOG_MS
            if should_log:
                patch["loggedAt"] = cur_now
            _save(key, patch)
            if should_log and deps.get("log"):
                deps["log"](key, "watch: no change on the PRs (no agent run started)")
            continue

        try:
            res = deps["start_run"](key)
            if inspect.isawaitable(res):
                await res
            _save(key, {"at": cur_now, "error": None})
            started.append(key)
        except Exception as exc:  # noqa: BLE001
            code = getattr(exc, "code", None)
            if code in (429, 409):
                _save(key, {"at": cur_now - TICK_MS + 60_000})
                continue
            _save(key, {"at": cur_now, "error": str(exc)})

    return started


def status(ticket: dict[str, Any] | None, now: float | None = None) -> dict[str, Any] | None:
    """Return watch schedule status for a watched ticket, or None if not watched."""
    if not watched(ticket):
        return None
    cur_now = _now_ms() if now is None else now
    key = str((ticket or {}).get("key") or "")
    entry = _load(key)
    at = entry.get("at")
    last_tick = _iso_from_ms(float(at)) if at else None
    next_ms = max(cur_now, float(at or 0) + TICK_MS)
    return {
        "lastTickAt": last_tick,
        "nextTickAt": _iso_from_ms(next_ms),
        "error": entry.get("error") or None,
    }


def reset() -> None:
    """Clear in-memory tick cache (used by tests to simulate restarts)."""
    _mem.clear()

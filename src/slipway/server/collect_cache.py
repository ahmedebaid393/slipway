"""Shared constants, file/time helpers, and async TTL caches for the dashboard collector."""

from __future__ import annotations

import datetime
import hashlib
import json
import re
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

RECENT_MS = 14 * 24 * 3600 * 1000
LIVE_MS = 90 * 1000
BUSY_MAX_MS = 15 * 60 * 1000
WAITING_MAX_MS = 24 * 3600 * 1000
SEGMENT_GAP_MS = 5 * 60 * 1000

_cmd_cache: dict[str, dict[str, Any]] = {}
_cmd_lock = threading.Lock()
_agents_by_id: dict[str, str] = {}
_scan_cache: dict[str, Any] = {"at": 0.0, "root": "", "home": "", "sessions": [], "subagents": []}


def clear_caches() -> None:
    """Clear collector TTL caches (primarily for isolated tests)."""
    with _cmd_lock:
        _cmd_cache.clear()
    _agents_by_id.clear()
    _scan_cache.update({"at": 0.0, "root": "", "home": "", "sessions": [], "subagents": []})


def _now_ms() -> float:
    return time.time() * 1000.0


def _iso_now() -> str:
    return (
        datetime.datetime.now(datetime.UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _parse_iso_ms(ts: Any) -> float | None:
    if not isinstance(ts, str) or not ts:
        return None
    try:
        return datetime.datetime.fromisoformat(ts).timestamp() * 1000.0
    except ValueError:
        return None


def _slug(p: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", p)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _ls(directory: Path) -> list[str]:
    try:
        return [entry.name for entry in directory.iterdir()]
    except OSError:
        return []


def _mtime_ms(path: Path) -> float:
    try:
        return path.stat().st_mtime * 1000.0
    except OSError:
        return 0.0


def _id_of(path_str: str) -> str:
    return hashlib.sha1(path_str.encode("utf-8")).hexdigest()[:16]


def _run_bg_cache(cache_key: str, ttl_ms: float, run: Callable[[], Any]) -> dict[str, Any]:
    now = _now_ms()
    with _cmd_lock:
        entry = _cmd_cache.get(cache_key)
        if entry is None:
            entry = {"at": 0.0, "value": None, "error": None, "running": False}
            _cmd_cache[cache_key] = entry
        should_run = (not entry["running"]) and ((now - entry["at"]) > ttl_ms)
        if should_run:
            entry["running"] = True

    if should_run:

        def _worker() -> None:
            try:
                val = run()
                with _cmd_lock:
                    entry["value"] = val
                    entry["error"] = None
            except Exception as exc:  # noqa: BLE001
                with _cmd_lock:
                    entry["error"] = str(exc).splitlines()[0] if str(exc) else "call failed"
            finally:
                with _cmd_lock:
                    entry["at"] = _now_ms()
                    entry["running"] = False

        threading.Thread(target=_worker, daemon=True).start()

    with _cmd_lock:
        return {
            "value": entry["value"],
            "error": entry["error"],
            "loading": entry["value"] is None and not entry["error"],
        }


def _cached_cmd(
    cache_key: str,
    ttl_ms: float,
    argv: list[str],
    *,
    cwd: str | None = None,
    parse: Callable[[str], Any],
) -> dict[str, Any]:
    def _exec() -> Any:
        res = subprocess.run(
            argv,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=20,
            shell=False,
            check=False,
        )
        if res.returncode != 0:
            err_line = (res.stderr or res.stdout or f"exit {res.returncode}").splitlines()
            raise RuntimeError(err_line[0] if err_line else f"exit {res.returncode}")
        return parse(res.stdout)

    return _run_bg_cache(cache_key, ttl_ms, _exec)


def _cached_callable(cache_key: str, ttl_ms: float, fn: Callable[[], Any]) -> dict[str, Any]:
    return _run_bg_cache(cache_key, ttl_ms, fn)

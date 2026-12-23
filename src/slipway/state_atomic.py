"""Low-level atomic JSON persistence and directory-based lock primitives."""

from __future__ import annotations

import copy
import datetime
import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from slipway import SlipwayError

LOCK_STALE_SECONDS = 30.0
DEFAULT_LOCK_RETRIES = 50
LOCK_POLL_SECONDS = 0.1


def utc_now() -> str:
    """Return current UTC timestamp in ISO-8601 format without fractional seconds."""
    return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _acquire_dir_lock(lock_dir: Path, *, retries: int = DEFAULT_LOCK_RETRIES) -> None:
    lock_dir.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(retries + 1):
        try:
            os.mkdir(lock_dir)
            return
        except FileExistsError:
            try:
                mtime = lock_dir.stat().st_mtime
                if time.time() - mtime > LOCK_STALE_SECONDS:
                    os.rmdir(lock_dir)
                    continue
            except OSError:
                continue
            if attempt >= retries:
                raise SlipwayError(f"lock timeout on {lock_dir.parent}", code=500)
            time.sleep(LOCK_POLL_SECONDS)


def _release_dir_lock(lock_dir: Path) -> None:
    try:
        os.rmdir(lock_dir)
    except OSError:
        pass


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def update_json(
    file_path: str | Path,
    fn: Callable[[Any], Any],
    *,
    retries: int = DEFAULT_LOCK_RETRIES,
) -> Any:
    """Locked atomic read-modify-write for any JSON file (sessions.json, slipway.json, etc.)."""
    path = Path(file_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_dir = Path(f"{path}.lock")
    _acquire_dir_lock(lock_dir, retries=retries)
    try:
        try:
            cur = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cur = None
        nxt = fn(cur)
        tmp = path.parent / f"{path.name}.{os.getpid()}.{time.time_ns()}.tmp"
        try:
            tmp.write_text(json.dumps(nxt, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, path)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
        return nxt
    finally:
        _release_dir_lock(lock_dir)

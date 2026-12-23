"""Atomic, locked ticket state (~/.slipway/<KEY>/state.json), log.md, and generic JSON helpers.

Provides 100% behavioral parity with skills/slipway/scripts/slipway-state.sh and dashboard/state.mjs:
- Per-file mkdir lock with 30s stale timeout and 50x100ms retry loop
- Atomic write via sibling temp file + os.replace()
- Stage, type, blocked, and gate schema normalization & validation
- Automatic `state: stage→<new>` log line on stage transitions
"""

from __future__ import annotations

import copy
import datetime
import json
import os
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from slipway import SlipwayError
from slipway.config import REPO_NAME_RE, slipway_dir
from slipway.keys import is_valid_key

STAGES: tuple[str, ...] = (
    "intake",
    "refine",
    "plan",
    "implement",
    "review",
    "pr",
    "in-review",
    "merged",
    "blocked",
)
VALID_TYPES: tuple[str, ...] = ("fix", "feature")
_FEATURE_ALIASES = frozenset({"story", "task", "improvement", "epic"})
LOCK_STALE_SECONDS = 30.0
DEFAULT_LOCK_RETRIES = 50
LOCK_POLL_SECONDS = 0.1


def utc_now() -> str:
    """Return current UTC timestamp in ISO-8601 format without fractional seconds."""
    return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def ticket_dir(key: str) -> Path:
    if not is_valid_key(key):
        raise SlipwayError(f"invalid ticket key: {key!r}", code=400)
    return slipway_dir() / key


def state_file(key: str) -> Path:
    return ticket_dir(key) / "state.json"


def log_file(key: str) -> Path:
    return ticket_dir(key) / "log.md"


def read_state(key: str) -> dict[str, Any] | None:
    """Read ~/.slipway/<KEY>/state.json, returning None if missing or unreadable."""
    try:
        data = json.loads(state_file(key).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, SlipwayError):
        return None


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


def normalize_state(data: dict[str, Any], now: str | None = None) -> dict[str, Any]:
    """Normalize legacy Jira issue types and string-valued blocked fields."""
    ts = now or utc_now()
    out = copy.deepcopy(data)

    raw_type = out.get("type")
    if isinstance(raw_type, str):
        lower = raw_type.lower()
        if lower == "bug":
            out.setdefault("jiraType", raw_type)
            out["type"] = "fix"
        elif lower in _FEATURE_ALIASES:
            out.setdefault("jiraType", raw_type)
            out["type"] = "feature"

    blocked = out.get("blocked")
    if isinstance(blocked, str):
        out["blocked"] = {
            "stage": out.get("stage") or "unknown",
            "reason": blocked,
            "at": ts,
        }
    elif isinstance(blocked, dict):
        blocked.setdefault("at", ts)

    return out


def validate_state(data: dict[str, Any]) -> dict[str, Any]:
    """Validate state.json invariants; raises SlipwayError(400) on violation."""
    if not isinstance(data, dict):
        raise SlipwayError("state must be a JSON object", code=400)

    stage = data.get("stage")
    if stage is not None and stage not in STAGES:
        raise SlipwayError(f"invalid stage: {stage}", code=400)

    kind_type = data.get("type")
    if kind_type is not None and kind_type not in VALID_TYPES:
        raise SlipwayError(f"invalid type: {kind_type} (use fix or feature)", code=400)

    blocked = data.get("blocked")
    if blocked is not None and (
        not isinstance(blocked, dict) or not isinstance(blocked.get("reason"), str)
    ):
        raise SlipwayError("blocked must be null or an object with a reason", code=400)

    gates = data.get("gates")
    if gates is not None:
        if not isinstance(gates, dict):
            raise SlipwayError("gates must be an object", code=400)
        for gate_val in gates.values():
            if gate_val is not None and (
                not isinstance(gate_val, dict) or not isinstance(gate_val.get("approvedAt"), str)
            ):
                raise SlipwayError("every gate needs approvedAt", code=400)

    return data


def _oneline(text: str) -> str:
    flat = re.sub(r"[\r\n]+", " ", text)
    return re.sub(r" {2,}", " ", flat).strip()


def append_log(key: str, stage: str, text: str, *, now: str | None = None) -> str:
    """Append one `<UTC> <stage>: <text>` line to ~/.slipway/<KEY>/log.md."""
    d = ticket_dir(key)
    d.mkdir(parents=True, exist_ok=True)
    line = f"{now or utc_now()} {stage}: {_oneline(text)}\n"
    with (d / "log.md").open("a", encoding="utf-8") as f:
        f.write(line)
    return line


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def update_state(
    key: str,
    updater: Callable[[dict[str, Any]], dict[str, Any]] | dict[str, Any],
    *,
    retries: int = DEFAULT_LOCK_RETRIES,
) -> dict[str, Any]:
    """Atomically read-modify-write ~/.slipway/<KEY>/state.json with lock, validation, and stage logging."""
    d = ticket_dir(key)
    d.mkdir(parents=True, exist_ok=True)
    lock_dir = d / ".state.lock"
    target = d / "state.json"

    _acquire_dir_lock(lock_dir, retries=retries)
    try:
        try:
            old = json.loads(target.read_text(encoding="utf-8"))
            if not isinstance(old, dict):
                old = {}
        except (OSError, ValueError):
            old = {}

        old_stage = old.get("stage") if isinstance(old.get("stage"), str) else ""
        now = utc_now()

        if callable(updater):
            updated = updater(copy.deepcopy(old))
        elif isinstance(updater, dict):
            updated = _deep_merge(old, updater)
        else:
            raise SlipwayError("updater must be a callable or dict", code=400)

        normalized = normalize_state(updated, now=now)
        validate_state(normalized)

        tmp = d / f".state.{os.getpid()}.{time.time_ns()}.tmp"
        try:
            tmp.write_text(json.dumps(normalized, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, target)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise

        new_stage = normalized.get("stage") if isinstance(normalized.get("stage"), str) else ""
        if new_stage and new_stage != old_stage:
            append_log(key, "state", f"stage→{new_stage}", now=now)

        return normalized
    finally:
        _release_dir_lock(lock_dir)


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


def get_nested(data: dict[str, Any], dotted_path: str, default: Any = None) -> Any:
    """Retrieve a value from a nested dict via dot notation (e.g. '.work.api.rounds.review')."""
    cleaned = dotted_path.strip().lstrip(".")
    if not cleaned:
        return data
    cur: Any = data
    for part in cleaned.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return default
    return cur


def set_nested(data: dict[str, Any], dotted_path: str, value: Any) -> dict[str, Any]:
    """Set a value inside a nested dict via dot notation, creating intermediate dicts as needed."""
    cleaned = dotted_path.strip().lstrip(".")
    if not cleaned:
        if not isinstance(value, dict):
            raise SlipwayError("root state value must be a JSON object", code=400)
        return copy.deepcopy(value)
    out = copy.deepcopy(data)
    parts = cleaned.split(".")
    cur: dict[str, Any] = out
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = value
    return out


def result_path(key: str, mode: str, repo: str) -> Path:
    """Return ~/.slipway/<KEY>/result-<mode>-<repo>.json (mode: 'plan' | 'fixes')."""
    if mode not in ("plan", "fixes"):
        raise SlipwayError("mode must be 'plan' or 'fixes'", code=400)
    if not REPO_NAME_RE.fullmatch(repo):
        raise SlipwayError(f"invalid repo name: {repo!r}", code=400)
    return ticket_dir(key) / f"result-{mode}-{repo}.json"


def clear_result(key: str, mode: str, repo: str) -> None:
    """Remove any stale result file for the given ticket, mode, and repo."""
    result_path(key, mode, repo).unlink(missing_ok=True)

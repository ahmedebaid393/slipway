"""Allowlisted chat history aggregator and 0600-protected local cache (~/.slipway/chats-index.json).

Only agents present on both `settings/agents.json` AND `~/.claude/slipway.json` `chats.sources`
are read. Summaries are cached locally; individual messages are loaded on demand.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import os
import time
from pathlib import Path
from typing import Any

from slipway.chats import claude, cursor_ide
from slipway.config import expand_path, raw_config, repo_root, slipway_dir

ADAPTERS = {
    "claude": claude,
    "cursor-ide": cursor_ide,
}
REFRESH_SECONDS = 60.0

_state: dict[str, Any] | None = None
_refresh_task: asyncio.Task[dict[str, Any]] | None = None


def reset_cache() -> None:
    """Clear in-memory index state (primarily for tests)."""
    global _state, _refresh_task
    _state = None
    _refresh_task = None


def index_file() -> Path:
    return slipway_dir() / "chats-index.json"


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def allowlist() -> list[dict[str, Any]]:
    """Return all agents permitted by settings/agents.json."""
    agents_file = repo_root() / "settings" / "agents.json"
    data = _read_json(agents_file, {"agents": []})
    agents = data.get("agents") if isinstance(data, dict) else []
    return [a for a in agents if isinstance(a, dict)] if isinstance(agents, list) else []


def sources() -> list[dict[str, Any]]:
    """Return agents enabled in ~/.claude/slipway.json chats.sources that are allowlisted and have an adapter."""
    cfg = raw_config()
    chats_cfg = cfg.get("chats") if isinstance(cfg.get("chats"), dict) else {}
    chosen = chats_cfg.get("sources")
    if not isinstance(chosen, list):
        return []
    return [
        a
        for a in allowlist()
        if a.get("adapter") and a.get("id") in ADAPTERS and a.get("id") in chosen
    ]


def detected() -> list[dict[str, Any]]:
    """Return allowlisted agents whose detection paths exist on this machine."""
    found: list[dict[str, Any]] = []
    for a in allowlist():
        paths = a.get("detect") or []
        if isinstance(paths, list) and all(
            (exp := expand_path(p)) is not None and Path(exp).exists() for p in paths
        ):
            found.append(a)
    return found


def _when_ms(item: dict[str, Any] | None) -> float:
    if not isinstance(item, dict):
        return 0.0
    ts = item.get("updatedAt") or item.get("startedAt") or ""
    if not isinstance(ts, str) or not ts:
        return 0.0
    try:
        return datetime.datetime.fromisoformat(ts).timestamp() * 1000.0
    except ValueError:
        return 0.0


def _iso_now() -> str:
    return (
        datetime.datetime.now(datetime.UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _build_sync() -> dict[str, Any]:
    global _state
    cfg = raw_config()
    wt_raw = cfg.get("worktrees")
    worktrees = expand_path(wt_raw) if isinstance(wt_raw, str) else None
    groups: dict[str, Any] = {}

    for agent in sources():
        aid = str(agent["id"])
        adapter = ADAPTERS[aid]
        try:
            items = [x for x in adapter.list_chats(worktrees=worktrees) if isinstance(x, dict) and x.get("id")]
            items.sort(key=_when_ms, reverse=True)
            groups[aid] = {"name": agent["name"], "items": items, "error": None}
        except Exception as exc:  # noqa: BLE001
            prev_items = (
                (_state or {}).get("groups", {}).get(aid, {}).get("items", [])
                if isinstance(_state, dict)
                else []
            )
            groups[aid] = {
                "name": agent["name"],
                "items": prev_items,
                "error": f"couldn't read: {str(exc)[:160]}",
            }

    _state = {"at": _iso_now(), "groups": groups}
    try:
        idx_path = index_file()
        idx_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = idx_path.with_suffix(f".{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(_state, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, idx_path)
        os.chmod(idx_path, 0o600)
    except OSError:
        pass
    return _state


def refresh_sync() -> dict[str, Any]:
    """Synchronously rebuild the chat index."""
    return _build_sync()


async def refresh() -> dict[str, Any]:
    """Asynchronously rebuild the chat index, deduplicating concurrent refreshes."""
    global _refresh_task
    if _refresh_task is None or _refresh_task.done():
        _refresh_task = asyncio.create_task(asyncio.to_thread(_build_sync))
    try:
        return await _refresh_task
    finally:
        if _refresh_task is not None and _refresh_task.done():
            _refresh_task = None


async def list_all() -> dict[str, Any]:
    """Return grouped chat summaries newest-first, triggering background refresh when stale."""
    global _state
    active_sources = sources()
    if _state is None:
        saved = _read_json(index_file(), None)
        ids = {a["id"] for a in active_sources}
        if isinstance(saved, dict) and isinstance(saved.get("groups"), dict):
            _state = {
                **saved,
                "groups": {k: v for k, v in saved["groups"].items() if k in ids},
            }

    if _state is None:
        await refresh()
    else:
        at_ms = _when_ms({"updatedAt": _state.get("at")})
        if (
            (time.time() * 1000.0 - at_ms) > REFRESH_SECONDS * 1000.0
            and (_refresh_task is None or _refresh_task.done())
        ):
            # Fire-and-forget refresh in background
            asyncio.create_task(refresh())

    cur = _state or {"at": _iso_now(), "groups": {}}
    groups_out: list[dict[str, Any]] = []
    for agent in active_sources:
        aid = str(agent["id"])
        g = cur.get("groups", {}).get(aid) or {
            "name": agent["name"],
            "items": [],
            "error": "not read yet",
        }
        public_items = [
            {k: v for k, v in item.items() if k != "file"}
            for item in (g.get("items") or [])
            if isinstance(item, dict)
        ]
        public_items.sort(key=_when_ms, reverse=True)
        groups_out.append(
            {
                "source": aid,
                "name": agent["name"],
                "count": len(public_items),
                "error": g.get("error"),
                "items": public_items,
            }
        )

    groups_out.sort(
        key=lambda grp: _when_ms(grp["items"][0] if grp["items"] else None),
        reverse=True,
    )
    return {"at": cur.get("at"), "groups": groups_out}


async def chat(source: str, chat_id: str) -> dict[str, Any] | None:
    """Return a single chat's metadata and last 400 truncated messages, or None if not allowed/found."""
    if not any(a.get("id") == source for a in sources()):
        return None

    item = None
    if isinstance(_state, dict):
        items = _state.get("groups", {}).get(source, {}).get("items") or []
        item = next((x for x in items if x.get("id") == chat_id), None)

    if item is None:
        refreshed = await refresh()
        items = refreshed.get("groups", {}).get(source, {}).get("items") or []
        item = next((x for x in items if x.get("id") == chat_id), None)

    if item is None:
        return None

    adapter = ADAPTERS[source]
    all_msgs = await asyncio.to_thread(adapter.get_messages, item)
    trimmed = all_msgs[-400:]
    public_msgs: list[dict[str, Any]] = []
    for m in trimmed:
        entry = {**m, "text": str(m.get("text") or "")[:12000]}
        if m.get("detail"):
            entry["detail"] = str(m["detail"])[:12000]
        public_msgs.append(entry)

    pub_item = {k: v for k, v in item.items() if k != "file"}
    return {
        "item": pub_item,
        "messages": public_msgs,
        "truncated": len(all_msgs) > len(public_msgs),
    }


# Aliases matching legacy JS exports
listAll = list_all

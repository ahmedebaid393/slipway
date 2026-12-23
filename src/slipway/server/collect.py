"""Read-only dashboard state collector with async TTL command caches.

Builds the dashboard's overview of every /slipway ticket from local files:
- ~/.slipway/<KEY>/{state.json,log.md,<role>-<repo>-<ts>.json,metrics.json,override.json}
- ~/.slipway/guard.log
- Claude Code (.jsonl) and Cursor (.ndjson) transcripts
- Background-refreshed TTL caches for `ps`, `git log/status`, `gh pr view`, and review threads
"""

from __future__ import annotations

from typing import Any

from slipway.config import home_dir
from slipway.server.collect_cache import (
    BUSY_MAX_MS,
    LIVE_MS,
    RECENT_MS,
    SEGMENT_GAP_MS,
    WAITING_MAX_MS,
    _agents_by_id,
    clear_caches,
)
from slipway.server.collect_overview import overview
from slipway.transcript import read_transcript

__all__ = [
    "BUSY_MAX_MS",
    "LIVE_MS",
    "RECENT_MS",
    "SEGMENT_GAP_MS",
    "WAITING_MAX_MS",
    "agent",
    "clear_caches",
    "overview",
]


def agent(agent_id: str, since_index: int = 0) -> dict[str, Any] | None:
    """Return full parsed transcript for a discovered agent ID."""
    path_str = _agents_by_id.get(agent_id)
    if not path_str:
        return None
    t = read_transcript(path_str)
    if not t:
        return None
    events = [{"i": idx, **ev} for idx, ev in enumerate(t.get("events") or [])]
    start = max(since_index, len(events) - 1500)
    home_str = str(home_dir())
    disp_path = path_str.replace(home_str, "~", 1) if path_str.startswith(home_str) else path_str
    return {
        "id": agent_id,
        "path": disp_path,
        "sessionId": t.get("sessionId"),
        "cwd": t.get("cwd"),
        "title": t.get("title"),
        "model": t.get("model"),
        "prompt": t.get("prompt"),
        "startedAt": t.get("firstTs"),
        "lastAt": t.get("lastTs"),
        "counts": t.get("counts"),
        "tokens": t.get("tokens"),
        "todos": t.get("todos"),
        "total": len(events),
        "events": events[max(0, start) :],
    }

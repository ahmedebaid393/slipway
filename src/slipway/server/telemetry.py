"""Real-time WebSocket telemetry hub (WS /api/ws/telemetry).

Pushes overview updates whenever ticket, conductor, or gate state changes,
emits periodic ping heartbeats, and responds immediately to {"type": "refresh"}.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

OverviewProvider = Callable[[], dict[str, Any] | Awaitable[dict[str, Any]]]


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _overview_digest(overview: dict[str, Any]) -> str:
    """Stable hash of overview content ignoring volatile top-level timestamp."""
    copy = {k: v for k, v in overview.items() if k != "now"}
    raw = json.dumps(copy, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()


class TelemetryHub:
    """Manages WebSocket subscribers for live dashboard telemetry."""

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._last_digest: str | None = None
        self._lock = asyncio.Lock()

    @property
    def client_count(self) -> int:
        return len(self._clients)

    async def _resolve(self, provider: OverviewProvider) -> dict[str, Any]:
        result = provider()
        if inspect.isawaitable(result):
            return await result
        return result

    async def _send_json(self, ws: WebSocket, payload: dict[str, Any]) -> bool:
        try:
            await ws.send_text(json.dumps(payload, default=str))
            return True
        except Exception:  # noqa: BLE001
            return False

    async def broadcast_overview(self, overview: dict[str, Any], *, force: bool = False) -> bool:
        """Broadcast overview payload to all connected clients if changed (or forced)."""
        if not self._clients:
            return False
        digest = _overview_digest(overview)
        if not force and digest == self._last_digest:
            return False
        self._last_digest = digest
        payload = {"type": "overview", "data": overview, "ts": _utc_now()}
        await self._broadcast(payload)
        return True

    async def broadcast_ping(self) -> None:
        if not self._clients:
            return
        await self._broadcast({"type": "ping", "ts": _utc_now()})

    async def _broadcast(self, payload: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for ws in list(self._clients):
            ok = await self._send_json(ws, payload)
            if not ok:
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)

    async def serve(self, ws: WebSocket, get_overview: OverviewProvider) -> None:
        """Attach a validated WebSocket client, push initial snapshot, and handle refresh requests."""
        await ws.accept()
        self._clients.add(ws)
        try:
            initial = await self._resolve(get_overview)
            self._last_digest = _overview_digest(initial)
            await self._send_json(ws, {"type": "overview", "data": initial, "ts": _utc_now()})

            while True:
                raw = await ws.receive_text()
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if isinstance(msg, dict) and msg.get("type") == "refresh":
                    ov = await self._resolve(get_overview)
                    self._last_digest = _overview_digest(ov)
                    await self._send_json(ws, {"type": "overview", "data": ov, "ts": _utc_now()})
        except WebSocketDisconnect:
            pass
        finally:
            self._clients.discard(ws)

    async def close_all(self) -> None:
        for ws in list(self._clients):
            try:
                await ws.close(code=1001, reason="server shutting down")
            except Exception:  # noqa: BLE001, S110
                pass
        self._clients.clear()

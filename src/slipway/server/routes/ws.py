"""WebSocket routes for live telemetry broadcasts and authenticated PTY terminals."""

from __future__ import annotations

import asyncio

from fastapi import FastAPI, WebSocket

from slipway.server.app_helpers import ServerContext


def register(app: FastAPI, ctx: ServerContext) -> None:
    @app.websocket("/api/ws/telemetry")
    async def ws_telemetry(ws: WebSocket) -> None:
        host = ws.headers.get("host", "")
        origin = ws.headers.get("origin", "")
        if host not in ctx.allowed_hosts or (origin and origin not in ctx.allowed_origins):
            await ws.close(code=1008)
            return
        if not origin:
            # Browser WS connections always send Origin; reject missing Origin for strict parity
            await ws.close(code=1008)
            return
        await ctx.telemetry_hub.serve(ws, lambda: asyncio.to_thread(ctx.overview_now))

    @app.websocket("/api/term")
    async def ws_term(ws: WebSocket) -> None:
        host = ws.headers.get("host", "")
        origin = ws.headers.get("origin", "")
        if host not in ctx.allowed_hosts or origin not in ctx.allowed_origins:
            await ws.close(code=1008)
            return
        if not ctx.can_write_ws(ws):
            await ws.close(code=1008)
            return
        raw_proto = ws.headers.get("sec-websocket-protocol", "")
        header_protos = [p.strip() for p in raw_proto.split(",") if p.strip()]
        scope_protos = [str(p).strip() for p in (ws.scope.get("subprotocols") or [])]
        if "slipway-term" not in header_protos and "slipway-term" not in scope_protos:
            await ws.close(code=1008)
            return
        await ws.accept(subprotocol="slipway-term")
        await ctx.term_mgr.attach(ws)

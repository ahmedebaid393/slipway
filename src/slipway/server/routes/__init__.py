"""Route registration aggregator for the Slipway FastAPI server."""

from __future__ import annotations

from fastapi import FastAPI

from slipway.server.app_helpers import ServerContext
from slipway.server.routes import pages, read, review, runs, settings, ws


def register_routes(app: FastAPI, ctx: ServerContext) -> None:
    """Register all HTTP and WebSocket route groups on the FastAPI app."""
    read.register(app, ctx)
    runs.register(app, ctx)
    review.register(app, ctx)
    settings.register(app, ctx)
    ws.register(app, ctx)
    pages.register(app, ctx)

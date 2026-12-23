"""Slipway local FastAPI console server, security middleware, REST API, and WebSockets.

Security invariants:
- Intended to bind strictly to 127.0.0.1.
- Rejects foreign Host headers (DNS rebinding defense).
- GET endpoints are read-only; private reads (transcripts, chats, screenshots, terminals, model list)
  and ALL write POST endpoints require the timing-safe HttpOnly SameSite=Strict `slipway_ui` cookie
  swapped from `GET /?t=<token>` (stored in `~/.slipway/.ui-token` with mode 0600).
- Every write POST requires: same Origin, matching `X-Slipway-Action` header, JSON body (or validated
  image MIME for `/api/attach`), and the launch-token cookie.
- Strict Content-Security-Policy with per-request nonce injected into `dashboard/dist/index.html` and
  `connect-src 'self' ws://127.0.0.1:<port> ws://localhost:<port>`.
- ETag / 304 Not Modified on `/api/doc` and `/api/agent`.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse

from slipway import APP_NAME, SlipwayError
from slipway.config import repo_root
from slipway.docs import is_test_home, whoami
from slipway.runners import conductor as default_conductor
from slipway.runners import jira
from slipway.server import collect, watcher
from slipway.server.app_helpers import (
    CLAUDE_MODELS,
    COOKIE_NAME,
    IMAGE_CT_RE,
    MODEL_ID_RE,
    NONCE_META_RE,
    NOT_BUILT_HTML,
    STATIC_MIME,
    TIERS,
    TOKEN_RE,
    ServerContext,
    _compute_build_hash,
    _dist_file,
    _find_cursor_bin,
    load_or_create_token,
)
from slipway.server.app_runtime import (
    _model_list,
    _runtime_info,
    build_lifespan,
)
from slipway.server.routes import register_routes
from slipway.server.telemetry import TelemetryHub
from slipway.server.terminal import TerminalManager

__all__ = [
    "CLAUDE_MODELS",
    "COOKIE_NAME",
    "IMAGE_CT_RE",
    "MODEL_ID_RE",
    "NONCE_META_RE",
    "NOT_BUILT_HTML",
    "STATIC_MIME",
    "TIERS",
    "TOKEN_RE",
    "TelemetryHub",
    "TerminalManager",
    "_compute_build_hash",
    "_configure_test_fake_runs",
    "_dist_file",
    "_find_cursor_bin",
    "_model_list",
    "_runtime_info",
    "collect",
    "create_app",
    "default_conductor",
    "jira",
    "load_or_create_token",
    "watcher",
    "whoami",
]


def _configure_test_fake_runs(cond: Any) -> None:
    """Install fake conductor/jira runners when running inside a temporary HOME with SLIPWAY_UI_FAKE_RUNS."""
    fake_mode = os.environ.get("SLIPWAY_UI_FAKE_RUNS", "")
    if not (is_test_home() and fake_mode):
        return

    async def _fake_claude(prompt: str, options: Any) -> AsyncIterator[dict[str, Any]]:
        yield {"type": "system", "subtype": "init", "session_id": f"fake-{int(time.time() * 1000)}"}
        if fake_mode == "ask" and getattr(options, "can_use_tool", None) is not None:
            decision = await options.can_use_tool(
                "AskUserQuestion",
                {
                    "questions": [
                        {
                            "question": "Which response format?",
                            "header": "Format",
                            "options": [{"label": "JSON", "description": "version only"}, {"label": "JSON + env"}],
                        }
                    ]
                },
                {},
            )
            updated = getattr(decision, "updated_input", None) or (
                decision.get("updatedInput") if isinstance(decision, dict) else None
            )
            answers = updated.get("answers") if isinstance(updated, dict) else None
            msg = getattr(decision, "message", None) or (
                decision.get("message") if isinstance(decision, dict) else None
            )
            yield {
                "type": "result",
                "subtype": "success",
                "total_cost_usd": 0,
                "result": f"fake run answered: {json.dumps(answers or msg)}",
            }
            return
        yield {"type": "result", "subtype": "success", "total_cost_usd": 0, "result": f"fake run of {prompt}"}

    async def _fake_cursor(prompt: str = "", **_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        yield {"type": "system", "subtype": "init", "session_id": f"fake-cursor-{int(time.time() * 1000)}"}
        yield {"type": "result", "subtype": "success", "total_cost_usd": None, "result": f"fake Cursor run of {prompt}"}

    async def _fake_jira(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        yield {
            "type": "result",
            "subtype": "success",
            "result": (
                "PROJ-9001\tStory\tTo Do\tDemo: a made-up ticket\n"
                "not a ticket line\n"
                "PROJ-9002\tBug\tIn Progress\tDemo: another one"
            ),
        }

    cond.set_runner(_fake_claude)
    cond.set_cursor_runner(_fake_cursor, model=lambda _k: "fake-model")
    jira.set_cursor(runtime=lambda: "claude")
    jira.set_runner(_fake_jira)


def create_app(
    *,
    port: int = 4370,
    notify: bool | None = None,
    new_link: bool = False,
    dist_dir: Path | None = None,
    start_background: bool = True,
    conductor_instance: Any | None = None,
    extra_hosts: set[str] | None = None,
) -> FastAPI:
    """Create and configure a Slipway FastAPI application instance."""
    resolved_dist = dist_dir or (repo_root() / "dashboard" / "dist")
    token = load_or_create_token(new_link=new_link)
    build_hash = _compute_build_hash(resolved_dist)
    mac_notify_enabled = (not is_test_home()) if notify is None else (notify and not is_test_home())

    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    if extra_hosts:
        allowed_hosts |= set(extra_hosts)
    allowed_origins = {f"http://{h}" for h in allowed_hosts}

    base_csp = (
        "default-src 'none'; script-src 'self'; style-src 'self'; "
        f"connect-src 'self' ws://127.0.0.1:{port} ws://localhost:{port}; "
        "img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )
    base_headers = {
        "Content-Security-Policy": base_csp,
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-store",
        "X-Frame-Options": "DENY",
    }

    cond = conductor_instance or default_conductor
    _configure_test_fake_runs(cond)

    ctx = ServerContext(
        token=token,
        port=port,
        resolved_dist=resolved_dist,
        build_hash=build_hash,
        mac_notify_enabled=mac_notify_enabled,
        allowed_hosts=allowed_hosts,
        allowed_origins=allowed_origins,
        base_csp=base_csp,
        base_headers=base_headers,
        cond=cond,
        term_mgr=TerminalManager(),
        telemetry_hub=TelemetryHub(),
        whoami_fn=lambda: whoami(),
    )

    app = FastAPI(
        title=APP_NAME,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=build_lifespan(ctx, start_background=start_background),
    )
    app.state.token = token
    app.state.port = port
    app.state.terminal_manager = ctx.term_mgr
    app.state.telemetry_hub = ctx.telemetry_hub
    app.state.conductor = cond

    @app.middleware("http")
    async def security_middleware(request: Request, call_next: Any) -> Response:
        host = request.headers.get("host", "")
        if host not in allowed_hosts:
            return PlainTextResponse("forbidden host", status_code=403, headers=base_headers)
        if request.method not in ("GET", "POST"):
            return PlainTextResponse("not allowed", status_code=405, headers=base_headers)
        try:
            response = await call_next(request)
        except SlipwayError as exc:
            status = exc.code if 400 <= exc.code < 600 else 500
            response = JSONResponse({"error": exc.message}, status_code=status)
        except Exception as exc:  # noqa: BLE001
            code = getattr(exc, "code", 500)
            status = code if isinstance(code, int) and 400 <= code < 600 else 500
            response = JSONResponse({"error": str(exc)}, status_code=status)

        for hdr, val in base_headers.items():
            if hdr not in response.headers:
                response.headers[hdr] = val
        return response

    @app.exception_handler(SlipwayError)
    async def slipway_error_handler(_request: Request, exc: SlipwayError) -> JSONResponse:
        status = exc.code if 400 <= exc.code < 600 else 500
        return JSONResponse({"error": exc.message}, status_code=status, headers=base_headers)

    register_routes(app, ctx)
    return app

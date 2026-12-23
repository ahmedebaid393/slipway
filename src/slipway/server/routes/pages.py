"""HTML entry point (token swap + nonce CSP) and static dashboard asset routes."""

from __future__ import annotations

import re
import secrets

from fastapi import FastAPI, Request, Response
from fastapi.responses import PlainTextResponse, RedirectResponse

from slipway.keys import key_src
from slipway.server.app_helpers import (
    COOKIE_NAME,
    NONCE_META_RE,
    NOT_BUILT_HTML,
    ServerContext,
    _dist_file,
)


def register(app: FastAPI, ctx: ServerContext) -> None:
    @app.get("/")
    async def root_page(request: Request, t: str | None = None, r: str | None = None) -> Response:
        if t is not None:
            if not ctx.same_token(t):
                return PlainTextResponse(
                    "This link is from an earlier slipway-dashboard run. "
                    "Use the link it printed this time.",
                    status_code=403,
                )
            route_re = re.compile(rf"^#/({key_src()}(/[\w-]+){{0,2}})?$")
            back = r if (r and route_re.fullmatch(r)) else ""
            resp = RedirectResponse(url=f"/{back}", status_code=302)
            resp.set_cookie(
                key=COOKIE_NAME,
                value=ctx.token,
                httponly=True,
                samesite="strict",
                path="/",
            )
            return resp

        index_file = ctx.resolved_dist / "index.html"
        if not index_file.is_file():
            return Response(content=NOT_BUILT_HTML, status_code=503, media_type="text/html; charset=utf-8")

        nonce = secrets.token_urlsafe(16)
        html_text = index_file.read_text(encoding="utf-8")
        html_text = NONCE_META_RE.sub(f'<meta name="slipway-nonce" content="{nonce}">', html_text, count=1)
        csp = ctx.base_csp.replace("style-src 'self'", f"style-src 'self' 'nonce-{nonce}'")
        return Response(
            content=html_text,
            status_code=200,
            media_type="text/html; charset=utf-8",
            headers={**ctx.base_headers, "Content-Security-Policy": csp},
        )

    @app.get("/{asset_path:path}")
    async def static_asset(asset_path: str) -> Response:
        found = _dist_file(ctx.resolved_dist, f"/{asset_path}")
        if not found:
            return PlainTextResponse("not found", status_code=404)
        file_path, mime = found
        return Response(content=file_path.read_bytes(), media_type=mime)

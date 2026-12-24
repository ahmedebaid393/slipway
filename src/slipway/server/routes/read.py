"""Read-only GET API routes for the Slipway FastAPI server."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse

from slipway import SlipwayError
from slipway.ai.triage import assess_diff_risk
from slipway.chats import index as chats
from slipway.config import get_config
from slipway.diff import get_ticket_diff
from slipway.docs import get_doc, image_file, review_summary
from slipway.keys import project
from slipway.policy import get_policy_status
from slipway.server import collect
from slipway.server.app_helpers import ServerContext
from slipway.server.app_runtime import _model_list, _runtime_info


def register(app: FastAPI, ctx: ServerContext) -> None:
    @app.get("/api/session")
    async def api_session(request: Request) -> JSONResponse:
        cfg = get_config()
        writable = ctx.can_write_request(request)
        login = await asyncio.to_thread(ctx.whoami) if writable else None
        return JSONResponse(
            {
                "canWrite": writable,
                "login": login,
                "macNotify": ctx.mac_notify_enabled,
                "runtime": await asyncio.to_thread(_runtime_info),
                "restartPending": ctx.state_flags["restart_pending"],
                "project": project(),
                "tracker": cfg["tracker"],
                "targets": cfg["targets"],
                "mergeTarget": cfg["mergeTarget"],
                "repos": [r["name"] for r in cfg["repos"]],
            }
        )

    @app.get("/api/overview")
    async def api_overview() -> JSONResponse:
        ov = await asyncio.to_thread(ctx.overview_now)
        return JSONResponse(ov)

    @app.get("/api/docs")
    async def api_docs(key: str = "") -> JSONResponse:
        return JSONResponse(review_summary(key))

    @app.get("/api/doc")
    async def api_doc(
        request: Request,
        key: str = "",
        doc: str = "",
        v: str | None = None,
        compare: str = "0",
    ) -> Response:
        data = get_doc(key, doc, v, compare == "1")
        body_bytes = json.dumps(data, separators=(",", ":")).encode("utf-8")
        etag = f'"{hashlib.sha1(body_bytes).hexdigest()[:20]}"'
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={**ctx.base_headers, "ETag": etag})
        return Response(
            content=body_bytes,
            media_type="application/json; charset=utf-8",
            headers={"ETag": etag},
        )

    @app.get("/api/agent")
    async def api_agent(request: Request, id: str = "") -> Response:
        if not ctx.can_write_request(request):
            return JSONResponse(
                {"error": "Open the launch link to read agent transcripts."}, status_code=401
            )
        data = collect.agent(id)
        if data is None:
            return JSONResponse({"error": "unknown agent"}, status_code=404)
        counts = data.get("counts") or {}
        etag = f'"{data.get("total")}-{data.get("lastAt")}-{counts.get("errors")}-{counts.get("tools")}"'
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={**ctx.base_headers, "ETag": etag})
        return JSONResponse(data, headers={"ETag": etag})

    @app.get("/api/attachment")
    async def api_attachment(request: Request, key: str = "", id: str = "") -> Response:
        if not ctx.can_write_request(request):
            return JSONResponse(
                {"error": "Open the launch link to see screenshots."}, status_code=401
            )
        img = None
        with contextlib.suppress(SlipwayError):
            img = image_file(key, id)
        if not img:
            return PlainTextResponse("not found", status_code=404)
        return Response(
            content=Path(img["file"]).read_bytes(),
            media_type=img["type"],
            headers={
                "Cache-Control": "private, max-age=86400, immutable",
                "Content-Disposition": "inline",
            },
        )

    @app.get("/api/chats")
    async def api_chats(request: Request) -> JSONResponse:
        if not ctx.can_write_request(request):
            return JSONResponse(
                {"error": "Open the launch link to see your chats."}, status_code=401
            )
        return JSONResponse(await chats.list_all())

    @app.get("/api/chat")
    async def api_chat(request: Request, source: str = "", id: str = "") -> JSONResponse:
        if not ctx.can_write_request(request):
            return JSONResponse(
                {"error": "Open the launch link to see your chats."}, status_code=401
            )
        item = await chats.chat(source, id)
        if item is None:
            return JSONResponse({"error": "no such chat"}, status_code=404)
        return JSONResponse(item)

    @app.get("/api/model-list")
    async def api_model_list(request: Request) -> JSONResponse:
        if not ctx.can_write_request(request):
            return JSONResponse(
                {"error": "Open the launch link to change models."}, status_code=401
            )
        return JSONResponse(await _model_list())

    @app.get("/api/terms")
    async def api_terms(request: Request) -> JSONResponse:
        if not ctx.can_write_request(request):
            return JSONResponse(
                {"error": "Open the launch link to use terminals."}, status_code=401
            )
        return JSONResponse({"terms": ctx.term_mgr.list(), "max": ctx.term_mgr.max_terms})

    @app.get("/api/diff")
    async def api_diff(
        request: Request,
        key: str = "",
        repo: str = "",
        mode: str = "branch",
        explain: str = "0",
    ) -> JSONResponse:
        if not ctx.can_write_request(request):
            return JSONResponse(
                {"error": "Open the launch link to inspect diffs."}, status_code=401
            )
        diff_data = await asyncio.to_thread(get_ticket_diff, key, repo, mode)
        if explain.lower() in ("1", "true", "yes"):
            assessment = await assess_diff_risk(diff_data)
            diff_data["riskTier"] = assessment.tier
            diff_data["riskSummary"] = assessment.summary
        return JSONResponse(diff_data)

    @app.get("/api/policy")
    async def api_policy() -> JSONResponse:
        return JSONResponse(await asyncio.to_thread(get_policy_status))

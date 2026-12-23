"""POST routes for review comments, gate decisions, editor opening, and image attachments."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse

from slipway.chats import index as chats
from slipway.config import get_config, home_dir, slipway_dir
from slipway.docs import (
    IMAGE_MAX,
    add_comment,
    decide,
    edit_comment,
    is_test_home,
    review_summary,
    save_image,
)
from slipway.keys import is_valid_key
from slipway.server.app_helpers import IMAGE_CT_RE, ServerContext, _find_cursor_bin
from slipway.state import read_state


def register(app: FastAPI, ctx: ServerContext) -> None:
    @app.post("/api/comment")
    async def api_comment(request: Request) -> Response:
        body, err = await ctx.read_write(request, "comment")
        if err or body is None:
            return err or PlainTextResponse("forbidden", status_code=403)
        by = await asyncio.to_thread(ctx.whoami)
        if not by:
            return JSONResponse(
                {"error": "cannot read your GitHub login (gh api user); is gh logged in?"},
                status_code=503,
            )
        op = str(body.get("op") or "")
        key = str(body.get("key") or "")
        doc = str(body.get("doc") or "")
        if op == "add":
            res = add_comment(key, doc, body, by)
            ctx.schedule_telemetry_push(force=True)
            return JSONResponse(res)
        if op in ("edit", "delete"):
            res = edit_comment(key, doc, str(body.get("id") or ""), body, by, remove=(op == "delete"))
            ctx.schedule_telemetry_push(force=True)
            return JSONResponse(res)
        return JSONResponse({"error": "op must be add, edit or delete"}, status_code=400)

    @app.post("/api/gate")
    async def api_gate(request: Request) -> Response:
        body, err = await ctx.read_write(request, "gate")
        if err or body is None:
            return err or PlainTextResponse("forbidden", status_code=403)
        key = str(body.get("key") or "")
        gate = str(body.get("gate") or "")
        decision = str(body.get("decision") or "")
        seen = body.get("seen")
        note = body.get("note")
        by = await asyncio.to_thread(ctx.whoami)
        entry = decide(key, gate, decision, seen, by, note)
        print(f"{entry['at']} {key} {gate} gate: {entry['decision']} by {entry['by']}", flush=True)
        continued: Any = None
        try:
            gate_num = "gate 1" if gate == "ticket" else "gate 2"
            continued = ctx.cond.start_or_queue(
                key, "", cwd=ctx.run_cwd(), reason=f"after your {gate_num} decision"
            )
        except Exception as exc:  # noqa: BLE001
            continued = {"error": str(exc)}
        ctx.schedule_telemetry_push(force=True)
        return JSONResponse({**entry, "continued": continued})

    @app.post("/api/open")
    async def api_open(request: Request) -> Response:
        body, err = await ctx.read_write(request, "open")
        if err or body is None:
            return err or PlainTextResponse("forbidden", status_code=403)
        what = str(body.get("what") or "")
        home_str = str(home_dir())
        if what == "chat":
            c = await chats.chat(str(body.get("source") or ""), str(body.get("id") or ""))
            if not c:
                return JSONResponse({"error": "no such chat"}, status_code=404)
            folder = (c["item"].get("open") or {}).get("folder") or c["item"].get("cwd")
            if is_test_home():
                return JSONResponse({"opened": folder or "Cursor", "test": True})
            cursor_bin = _find_cursor_bin()
            if folder and Path(folder).exists():
                cmd = [cursor_bin, folder] if cursor_bin else ["open", "-a", "Cursor", folder]
                await asyncio.create_subprocess_exec(
                    *cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
                )
                return JSONResponse({"opened": str(folder).replace(home_str, "~", 1)})
            await asyncio.create_subprocess_exec(
                "open", "-a", "Cursor", stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
            )
            return JSONResponse(
                {"opened": "Cursor (this chat has no folder: find it in Cursor's chat history)"}
            )

        key = str(body.get("key") or "")
        if not is_valid_key(key):
            return JSONResponse({"error": "bad ticket key"}, status_code=400)
        tdir = slipway_dir() / key
        target: Path | None = None
        if what == "folder":
            target = tdir
        elif what == "doc":
            doc_name = str(body.get("doc") or "")
            if any(d.get("doc") == doc_name for d in (review_summary(key).get("docs") or [])):
                target = tdir / f"{doc_name}.md"
        elif what == "worktree":
            st = read_state(key) or {}
            wt = ((st.get("work") or {}).get(str(body.get("repo") or "")) or {}).get("worktree")
            wt_root = Path(get_config()["worktrees"]).resolve()
            if wt:
                cand = Path(wt).resolve()
                try:
                    cand.relative_to(wt_root)
                    target = cand
                except ValueError:
                    target = None

        if target is None or not target.exists():
            return JSONResponse({"error": "nothing to open there"}, status_code=404)
        if is_test_home():
            return JSONResponse({"opened": str(target), "test": True})
        cursor_bin = _find_cursor_bin()
        if not cursor_bin:
            return JSONResponse(
                {
                    "error": (
                        "the cursor command is not installed "
                        "(Cursor → Command Palette → Install 'cursor' command)"
                    )
                },
                status_code=503,
            )
        argv = [cursor_bin, "-r", str(target)] if what == "doc" else [cursor_bin, str(target)]
        await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
        )
        return JSONResponse({"opened": str(target).replace(home_str, "~", 1)})

    @app.post("/api/attach")
    async def api_attach(request: Request, key: str = "") -> Response:
        origin = request.headers.get("origin", "")
        hdr_action = request.headers.get("x-slipway-action", "")
        content_type = request.headers.get("content-type", "")
        if (
            origin not in ctx.allowed_origins
            or hdr_action != "attach"
            or not IMAGE_CT_RE.match(content_type)
        ):
            return PlainTextResponse("forbidden", status_code=403)
        if not ctx.can_write_request(request):
            return JSONResponse(
                {
                    "error": (
                        "Open Slipway from the Slipway app, or the link slipway-dashboard printed, "
                        "to enable actions."
                    )
                },
                status_code=401,
            )
        raw = await request.body()
        if len(raw) > IMAGE_MAX:
            return JSONResponse(
                {"error": f"an image must be at most {IMAGE_MAX // (1024 * 1024)} MB"},
                status_code=413,
            )
        return JSONResponse(save_image(key, raw))

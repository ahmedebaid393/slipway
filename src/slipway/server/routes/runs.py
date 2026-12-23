"""POST routes controlling runs, answers, locks, round overrides, and tracker tickets."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse

from slipway import APP_NAME
from slipway import lock as run_lock
from slipway.config import slipway_dir
from slipway.keys import is_sandbox_key, is_valid_key
from slipway.rounds import ROUND_KINDS
from slipway.runners import conductor as default_conductor
from slipway.runners import jira
from slipway.server.app_helpers import ServerContext
from slipway.state import update_json


def register(app: FastAPI, ctx: ServerContext) -> None:
    @app.post("/api/run")
    async def api_run(request: Request) -> Response:
        body, err = await ctx.read_write(request, "run")
        if err or body is None:
            return err or PlainTextResponse("forbidden", status_code=403)
        key = str(body.get("key") or "")
        op = str(body.get("op") or "")
        sub = str(body.get("sub") or "")
        if is_sandbox_key(key) and not (slipway_dir() / key / "state.json").exists():
            return JSONResponse(
                {"error": "sandbox tickets are created with `slipway sandbox`"}, status_code=400
            )
        if is_sandbox_key(key) and op == "start" and sub not in ("", "status"):
            return JSONResponse(
                {"error": "sandbox tickets end after gate 2: they have no PRs to fix, watch or merge"},
                status_code=400,
            )
        cwd = ctx.run_cwd()
        if op == "start":
            res = ctx.cond.start(
                key,
                sub,
                cwd=cwd,
                reason=f"{sub} from {APP_NAME}" if sub else f"started by you in {APP_NAME}",
            )
            ctx.schedule_telemetry_push(force=True)
            return JSONResponse(res)
        if op == "stop":
            procs = await default_conductor.ticket_processes()
            res = ctx.cond.stop(key, procs)
            ctx.schedule_telemetry_push(force=True)
            return JSONResponse(res)
        if op == "resume":
            res = ctx.cond.resume(key, cwd=cwd)
            ctx.schedule_telemetry_push(force=True)
            return JSONResponse(res)
        if op == "unblock":
            if is_sandbox_key(key):
                return JSONResponse({"error": "sandbox tickets end after gate 2"}, status_code=400)
            res = ctx.cond.unblock(key, cwd=cwd)
            ctx.schedule_telemetry_push(force=True)
            return JSONResponse(res)
        return JSONResponse({"error": "op must be start, stop, resume or unblock"}, status_code=400)

    @app.post("/api/answer")
    async def api_answer(request: Request) -> Response:
        body, err = await ctx.read_write(request, "answer")
        if err or body is None:
            return err or PlainTextResponse("forbidden", status_code=403)
        res = ctx.cond.answer(str(body.get("key") or ""), str(body.get("id") or ""), body)
        ctx.schedule_telemetry_push(force=True)
        return JSONResponse(res)

    @app.post("/api/lock-takeover")
    async def api_lock_takeover(request: Request) -> Response:
        body, err = await ctx.read_write(request, "lock-takeover")
        if err or body is None:
            return err or PlainTextResponse("forbidden", status_code=403)
        key = str(body.get("key") or "")
        if not is_valid_key(key):
            return JSONResponse({"error": "bad ticket key"}, status_code=400)
        if (ctx.cond.status(key).get("run") or {}).get("status") == "running":
            return JSONResponse(
                {"error": f"{key} has a {APP_NAME} run going: stop it first"}, status_code=409
            )
        was = run_lock.take_over(key)
        default_conductor.log_line(
            key,
            f"took over the run lock from {was['owner']}"
            if was
            else "took over the run lock (nobody held it)",
        )
        ctx.schedule_telemetry_push(force=True)
        return JSONResponse({"key": key, "was": was["owner"] if was else None})

    @app.post("/api/override")
    async def api_override(request: Request) -> Response:
        body, err = await ctx.read_write(request, "override")
        if err or body is None:
            return err or PlainTextResponse("forbidden", status_code=403)
        key = str(body.get("key") or "")
        kind = str(body.get("kind") or "")
        if not is_valid_key(key):
            return JSONResponse({"error": "bad ticket key"}, status_code=400)
        if kind not in ROUND_KINDS:
            return JSONResponse(
                {"error": f"kind must be one of {', '.join(ROUND_KINDS)}"}, status_code=400
            )
        override_path = slipway_dir() / key / "override.json"

        def _inc(cur: Any) -> dict[str, Any]:
            base = dict(cur) if isinstance(cur, dict) else {}
            base[kind] = int(base.get(kind) or 0) + 1
            return base

        nxt = update_json(override_path, _inc)
        default_conductor.log_line(key, f"allowed one more {kind} round ({nxt[kind]} extra in total)")
        ctx.schedule_telemetry_push(force=True)
        return JSONResponse({"key": key, "override": nxt})

    @app.post("/api/my-tickets")
    async def api_my_tickets(request: Request) -> Response:
        body, err = await ctx.read_write(request, "tickets")
        if err or body is None:
            return err or PlainTextResponse("forbidden", status_code=403)
        try:
            tickets = await jira.my_tickets(refresh=bool(body.get("refresh")))
            return JSONResponse({"tickets": tickets, "jql": jira.query_description()})
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": f"Couldn't read your tickets: {exc}"}, status_code=502)

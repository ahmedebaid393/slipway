"""POST routes for runtime provider selection and model tier configuration."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse

from slipway import SlipwayError
from slipway.config import config_path, is_anthropic_model
from slipway.keys import is_valid_key
from slipway.providers import PROVIDER_ORDER, VALID_RUNTIMES
from slipway.providers_ollama import validate_ollama_base_url
from slipway.runners import conductor as default_conductor
from slipway.server.app_helpers import MODEL_ID_RE, TIERS, ServerContext
from slipway.server.app_runtime import _runtime_info
from slipway.state import read_state, update_json, update_state, utc_now


def _apply_ollama_url(base: dict[str, Any], raw_url: str) -> dict[str, Any]:
    provs = dict(base.get("providers")) if isinstance(base.get("providers"), dict) else {}
    ol = dict(provs.get("ollama")) if isinstance(provs.get("ollama"), dict) else {}
    if raw_url:
        ol["baseUrl"] = raw_url.rstrip("/")
        provs["ollama"] = ol
        base["providers"] = provs
    else:
        ol.pop("baseUrl", None)
        if ol:
            provs["ollama"] = ol
        else:
            provs.pop("ollama", None)
        if provs:
            base["providers"] = provs
        else:
            base.pop("providers", None)
    return base


def _merge_models(body: dict[str, Any], cur: Any) -> dict[str, Any] | None:
    if body.get("reset") is True:
        return None
    out: dict[str, dict[str, str]] = (
        json.loads(json.dumps(cur)) if isinstance(cur, dict) else {}
    )
    incoming = body.get("models") if isinstance(body.get("models"), dict) else {}
    for rt in PROVIDER_ORDER:
        rt_in = incoming.get(rt)
        if not isinstance(rt_in, dict):
            continue
        for tier in TIERS:
            if tier not in rt_in:
                continue
            v = str("" if rt_in[tier] is None else rt_in[tier]).strip()
            if v and not MODEL_ID_RE.fullmatch(v):
                raise SlipwayError(f"not a model id: {v[:60]}", code=400)
            if v and rt == "claude" and not is_anthropic_model(v):
                raise SlipwayError(
                    f"Claude runs on Anthropic models only: {v[:60]} is not an Anthropic "
                    "model (use opus, sonnet, haiku or a claude-... id, optionally [1m])",
                    code=400,
                )
            out.setdefault(rt, {})
            if v:
                out[rt][tier] = v
            else:
                out[rt].pop(tier, None)
        if rt in out and not out[rt]:
            out.pop(rt, None)
    return out if out else None


def register(app: FastAPI, ctx: ServerContext) -> None:
    @app.post("/api/runtime")
    async def api_runtime(request: Request) -> Response:
        body, err = await ctx.read_write(request, "runtime")
        if err or body is None:
            return err or PlainTextResponse("forbidden", status_code=403)
        cfg_file = config_path()
        scope = body.get("scope")
        if scope == "global" and isinstance(body.get("autoApprove"), bool) and "runtime" not in body:
            auto_val = body["autoApprove"]
            update_json(cfg_file, lambda cur: {**(cur if isinstance(cur, dict) else {}), "autoApprove": auto_val})
            print(f"{utc_now()} auto-approve mode: {'on' if auto_val else 'off'}", flush=True)
            return JSONResponse(await asyncio.to_thread(_runtime_info))

        if scope == "global" and isinstance(body.get("ollamaBaseUrl"), str) and "runtime" not in body:
            raw_url = body["ollamaBaseUrl"].strip()
            if raw_url:
                try:
                    raw_url = validate_ollama_base_url(raw_url)
                except ValueError as exc:
                    return JSONResponse({"error": str(exc)}, status_code=400)
            update_json(cfg_file, lambda cur: _apply_ollama_url(dict(cur) if isinstance(cur, dict) else {}, raw_url))
            return JSONResponse(await asyncio.to_thread(_runtime_info))

        valid_str = ", ".join(PROVIDER_ORDER)
        rt = None if body.get("runtime") is None else str(body.get("runtime"))
        if rt is not None and rt not in VALID_RUNTIMES:
            return JSONResponse({"error": f"runtime must be one of: {valid_str}"}, status_code=400)
        if scope == "global":
            if not rt:
                return JSONResponse(
                    {"error": f"the default runtime must be one of: {valid_str}"}, status_code=400
                )
            validated_ollama_url: str | None = None
            if isinstance(body.get("ollamaBaseUrl"), str):
                raw_url = body["ollamaBaseUrl"].strip()
                if raw_url:
                    try:
                        validated_ollama_url = validate_ollama_base_url(raw_url)
                    except ValueError as exc:
                        return JSONResponse({"error": str(exc)}, status_code=400)
                else:
                    validated_ollama_url = ""

            def _upd_rt_global(cur: Any) -> dict[str, Any]:
                base = dict(cur) if isinstance(cur, dict) else {}
                base["runtime"] = rt
                if validated_ollama_url is not None:
                    _apply_ollama_url(base, validated_ollama_url)
                return base

            update_json(cfg_file, _upd_rt_global)
            print(f"{utc_now()} default runtime: {rt}", flush=True)
            return JSONResponse(await asyncio.to_thread(_runtime_info))

        key = str(body.get("key") or "")
        if not is_valid_key(key):
            return JSONResponse({"error": "bad ticket key"}, status_code=400)
        if (ctx.cond.status(key).get("run") or {}).get("status") == "running":
            return JSONResponse(
                {"error": f"{key} has a run going: change its runtime when it has stopped"},
                status_code=409,
            )
        if not read_state(key):
            return JSONResponse(
                {"error": f"{key} has no state.json yet: it uses the default"}, status_code=404
            )

        def _upd(s: dict[str, Any]) -> dict[str, Any]:
            nxt = dict(s)
            if rt:
                nxt["runtime"] = rt
            else:
                nxt.pop("runtime", None)
            return nxt

        update_state(key, _upd)
        default_conductor.log_line(key, f"runtime {rt or 'back to the default'} for this ticket")
        ctx.schedule_telemetry_push(force=True)
        return JSONResponse({"key": key, "runtime": rt})

    @app.post("/api/models")
    async def api_models(request: Request) -> Response:
        body, err = await ctx.read_write(request, "models")
        if err or body is None:
            return err or PlainTextResponse("forbidden", status_code=403)
        if body.get("scope") == "global":
            merged_holder: dict[str, Any] = {"models": None}

            def _upd_global(cur: Any) -> dict[str, Any]:
                base = dict(cur) if isinstance(cur, dict) else {}
                models = _merge_models(body, base.get("models"))
                merged_holder["models"] = models
                if models:
                    base["models"] = models
                else:
                    base.pop("models", None)
                return base

            update_json(config_path(), _upd_global)
            print(
                f"{utc_now()} models for every ticket: {json.dumps(merged_holder['models'] or 'the defaults')}",
                flush=True,
            )
            return JSONResponse(await asyncio.to_thread(_runtime_info))

        key = str(body.get("key") or "")
        if not is_valid_key(key):
            return JSONResponse({"error": "bad ticket key"}, status_code=400)
        if (ctx.cond.status(key).get("run") or {}).get("status") == "running":
            return JSONResponse(
                {"error": f"{key} has a run going: change its models when it has stopped"},
                status_code=409,
            )
        st = read_state(key)
        if not st:
            return JSONResponse(
                {"error": f"{key} has no state.json yet: it uses the models of every ticket"},
                status_code=404,
            )
        models = _merge_models(body, st.get("models"))

        def _upd_ticket(s: dict[str, Any]) -> dict[str, Any]:
            nxt = dict(s)
            if models:
                nxt["models"] = models
            else:
                nxt.pop("models", None)
            return nxt

        update_state(key, _upd_ticket)
        default_conductor.log_line(
            key,
            f"models for this ticket: {json.dumps(models) if models else 'the ones of every ticket'}",
        )
        ctx.schedule_telemetry_push(force=True)
        return JSONResponse({"key": key, "models": models})

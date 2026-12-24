"""Built-in Ollama agent runner powered by PydanticAI + Slipway's guarded engineering tools.

Because Ollama is a local LLM server (OpenAI-compatible ``/v1/chat/completions``) rather
than a standalone coding CLI, Slipway executes Ollama runs through a native async
PydanticAI agent loop equipped with Slipway's own tools (``read_file``, ``write_file``,
``edit_file``, ``list_files``, ``grep_files``, ``run_shell``, ``ask_user``).

Every tool call:
1. Passes through ``hooks/slipway-guard.py`` (fail-closed) before execution.
2. Routes ``ask_user`` and non-auto-approved mutations through ``can_use_tool`` so
   interactive approval cards in the Slipway console work identically to Claude Code.
3. Stamps NDJSON transcript lines to ``~/.slipway/<KEY>/transcripts/ollama-<session>.ndjson``
   with exact token counts and ``$0.00`` free cost.
"""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from slipway.config import slipway_dir
from slipway.providers import ollama_base_url
from slipway.runners.ollama_guard import (
    CanUseToolFn,
    OllamaDeps,
    _append_ndjson,
    _authorize_tool,
    _check_guard,
    _resolve_path,
)
from slipway.runners.ollama_tools import _SYSTEM_PROMPT, _build_ollama_agent


def _create_ollama_model(model_name: str, base_url: str) -> OpenAIChatModel:
    provider = OpenAIProvider(base_url=f"{base_url.rstrip('/')}/v1", api_key="ollama")
    return OpenAIChatModel(model_name, provider=provider)


async def run_ollama(
    *,
    key: str,
    prompt: str,
    model: str,
    cwd: str | Path,
    env: dict[str, str] | None = None,
    can_use_tool: CanUseToolFn | None = None,
    abort_event: asyncio.Event | None = None,
    base_url: str | None = None,
    model_override: Any = None,
    timeout_seconds: float | None = None,
    read_only: bool = False,
) -> AsyncIterator[dict[str, Any]]:
    """Run an Ollama agent session and yield unified Conductor stream messages."""
    session_id = f"ollama-{secrets.token_hex(6)}"
    tdir = slipway_dir() / key / "transcripts"
    tdir.mkdir(parents=True, exist_ok=True)
    tfile = tdir / f"{session_id}.ndjson"

    resolved_url = (base_url or ollama_base_url()).rstrip("/")
    _append_ndjson(
        tfile,
        {
            "type": "system",
            "subtype": "init",
            "session_id": session_id,
            "runtime": "ollama",
            "model": model,
            "base_url": resolved_url,
        },
    )
    yield {"type": "system", "subtype": "init", "session_id": session_id}

    if abort_event is not None and abort_event.is_set():
        raise asyncio.CancelledError("aborted")

    deps = OllamaDeps(
        key=key,
        cwd=Path(cwd).resolve(),
        session_id=session_id,
        transcript_path=tfile,
        can_use_tool=can_use_tool,
        env=dict(env or {}),
        read_only=read_only,
    )
    model_obj = model_override if model_override is not None else _create_ollama_model(model, resolved_url)
    agent = _build_ollama_agent(model_obj)

    limit = float(timeout_seconds if timeout_seconds is not None else 1800.0)
    run_task = asyncio.create_task(agent.run(prompt, deps=deps))
    abort_task: asyncio.Task[bool] | None = None
    if abort_event is not None:
        abort_task = asyncio.create_task(abort_event.wait())

    try:
        if abort_task is not None:
            done, pending = await asyncio.wait(
                {run_task, abort_task},
                timeout=limit,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for p in pending:
                p.cancel()
            if abort_task in done and not run_task.done():
                run_task.cancel()
                raise asyncio.CancelledError("aborted")
            if run_task not in done:
                run_task.cancel()
                msg = f"Ollama run timed out after {int(limit)}s"
                _append_ndjson(tfile, {"type": "result", "subtype": "error", "is_error": True, "result": msg})
                yield {
                    "type": "result",
                    "subtype": "error",
                    "is_error": True,
                    "result": msg,
                    "total_cost_usd": 0.0,
                }
                return
            result = run_task.result()
        else:
            result = await asyncio.wait_for(run_task, timeout=limit)
    except asyncio.CancelledError:
        raise
    except TimeoutError:
        msg = f"Ollama run timed out after {int(limit)}s"
        _append_ndjson(tfile, {"type": "result", "subtype": "error", "is_error": True, "result": msg})
        yield {
            "type": "result",
            "subtype": "error",
            "is_error": True,
            "result": msg,
            "total_cost_usd": 0.0,
        }
        return
    except Exception as exc:  # noqa: BLE001
        raw_err = str(exc)
        low_err = raw_err.lower()
        if "not found" in low_err or "404" in low_err:
            err_msg = (
                f"Model '{model}' is not pulled in Ollama yet ({resolved_url}). "
                f"Run: ollama pull {model}"
            )
        else:
            err_msg = f"Ollama error ({resolved_url}, model={model}): {raw_err}"
        _append_ndjson(
            tfile,
            {"type": "result", "subtype": "error", "is_error": True, "result": err_msg},
        )
        yield {
            "type": "result",
            "subtype": "error",
            "is_error": True,
            "result": err_msg,
            "total_cost_usd": 0.0,
        }
        return

    usage_obj = result.usage
    in_tok = int(getattr(usage_obj, "input_tokens", 0) or getattr(usage_obj, "request_tokens", 0) or 0)
    out_tok = int(getattr(usage_obj, "output_tokens", 0) or getattr(usage_obj, "response_tokens", 0) or 0)
    output_text = str(result.output or "")

    _append_ndjson(
        tfile,
        {
            "type": "assistant",
            "message": {
                "model": model,
                "content": [{"type": "text", "text": output_text[:6000]}],
                "usage": {
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                    "cache_read_input_tokens": 0,
                    "cache_creation_input_tokens": 0,
                },
            },
        },
    )
    _append_ndjson(
        tfile,
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": output_text[:6000],
            "total_cost_usd": 0.0,
        },
    )
    yield {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": output_text[:6000],
        "total_cost_usd": 0.0,
        "usage": {"input_tokens": in_tok, "output_tokens": out_tok},
    }


__all__ = [
    "_SYSTEM_PROMPT",
    "CanUseToolFn",
    "OllamaDeps",
    "_append_ndjson",
    "_authorize_tool",
    "_build_ollama_agent",
    "_check_guard",
    "_create_ollama_model",
    "_resolve_path",
    "run_ollama",
]

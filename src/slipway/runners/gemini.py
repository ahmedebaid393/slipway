"""Google Gemini CLI async streaming adapter (``gemini -p ... --output-format stream-json``).

Spawns ``gemini`` as an async subprocess inside the ticket's working directory,
stamps NDJSON transcripts into ``~/.slipway/<KEY>/transcripts/gemini-<session>.ndjson``,
and translates Gemini CLI stream events into Conductor's unified message stream.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import secrets
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from slipway.config import raw_config, slipway_dir
from slipway.runners.proc_group import async_terminate_process_group, is_pgroup_alive
from slipway.sandbox_exec import SandboxUnavailableError, wrap_command
from slipway.state import utc_now

_SAFE_SESSION_RE = re.compile(r"[^\w-]")


def translate_gemini_event(msg: dict[str, Any]) -> dict[str, Any] | None:
    """Translate a Gemini CLI stream-json event into Conductor's unified stream shape."""
    if not isinstance(msg, dict):
        return None
    mtype = msg.get("type")
    if mtype in ("init", "system"):
        sid = msg.get("session_id")
        if sid:
            return {"type": "system", "subtype": "init", "session_id": str(sid)}
    if mtype == "result":
        status = str(msg.get("status") or msg.get("subtype") or "success")
        is_err = bool(msg.get("is_error")) or status in ("error", "failed")
        return {
            "type": "result",
            "subtype": "error" if is_err else "success",
            "is_error": is_err,
            "result": str(msg.get("response") or msg.get("result") or ""),
            "total_cost_usd": msg.get("total_cost_usd"),
            "usage": msg.get("stats") or msg.get("usage"),
        }
    if mtype == "error":
        return {
            "type": "result",
            "subtype": "error",
            "is_error": True,
            "result": str(msg.get("message") or msg.get("error") or "Gemini CLI failed"),
            "total_cost_usd": None,
        }
    return None


async def run_gemini(
    *,
    key: str,
    prompt: str,
    model: str,
    cwd: str | Path,
    env: dict[str, str] | None = None,
    abort_event: asyncio.Event | None = None,
    bin_path: str = "gemini",
    timeout_seconds: float | None = None,
    seatbelt_profile: str | Path | None = None,
    allow_unsandboxed: bool = False,
) -> AsyncIterator[dict[str, Any]]:
    """Run Google Gemini CLI headlessly and yield unified Conductor messages."""
    cfg = raw_config()
    limits = cfg.get("limits") if isinstance(cfg.get("limits"), dict) else {}
    limit_s = (
        float(timeout_seconds)
        if timeout_seconds is not None
        else float(limits.get("geminiRunMinutes") or 60) * 60.0
    )

    argv = [bin_path, "-p", prompt, "--model", model, "--output-format", "stream-json"]
    if seatbelt_profile is None and not allow_unsandboxed:
        yield {
            "type": "result",
            "subtype": "error",
            "is_error": True,
            "result": "sandbox unavailable (fail-closed): run_gemini requires seatbelt_profile",
            "total_cost_usd": None,
        }
        return
    if seatbelt_profile is not None:
        try:
            argv = wrap_command(argv, seatbelt_profile)
        except SandboxUnavailableError as exc:
            yield {
                "type": "result",
                "subtype": "error",
                "is_error": True,
                "result": f"sandbox unavailable (fail-closed): {exc}",
                "total_cost_usd": None,
            }
            return
    run_env = dict(os.environ) if env is None else dict(env)

    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=str(cwd),
            env=run_env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
    except OSError as exc:
        yield {
            "type": "result",
            "subtype": "error",
            "is_error": True,
            "result": f"Failed to start Gemini CLI ({bin_path}): {exc}",
            "total_cost_usd": None,
        }
        return

    pgid = proc.pid
    stderr_chunks: list[str] = []

    async def _drain_stderr() -> None:
        assert proc.stderr is not None
        while True:
            chunk = await proc.stderr.read(4096)
            if not chunk:
                break
            stderr_chunks.append(chunk.decode("utf-8", errors="replace"))
            joined = "".join(stderr_chunks)
            if len(joined) > 4000:
                stderr_chunks[:] = [joined[-4000:]]

    stderr_task = asyncio.create_task(_drain_stderr())
    timed_out = False
    cancelled = False
    deadline = asyncio.get_running_loop().time() + limit_s

    tdir = slipway_dir() / key / "transcripts"
    tdir.mkdir(parents=True, exist_ok=True)
    session_id = f"gemini-{secrets.token_hex(6)}"
    tfile = tdir / f"{session_id}.ndjson"
    emitted_init = False
    done = False
    last_text = ""

    from slipway.runners.cursor import _readline_with_deadline

    try:
        assert proc.stdout is not None
        while True:
            raw_line, status = await _readline_with_deadline(proc.stdout, deadline, abort_event)
            if status == "timeout":
                timed_out = True
                break
            if status == "cancelled":
                cancelled = True
                break
            if not raw_line:
                break
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                last_text = line
                continue
            if not isinstance(msg, dict):
                continue

            sid = msg.get("session_id")
            if sid and not emitted_init:
                safe = _SAFE_SESSION_RE.sub("", str(sid))
                session_id = f"gemini-{safe}" if safe else session_id
                tfile = tdir / f"{session_id}.ndjson"

            with contextlib.suppress(OSError), tfile.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({**msg, "timestamp": utc_now()}, ensure_ascii=False) + "\n")

            if msg.get("type") == "message" and msg.get("role") == "assistant" and msg.get("content"):
                last_text += str(msg["content"])

            translated = translate_gemini_event(msg)
            if not translated:
                continue
            if translated["type"] == "system" and translated.get("subtype") == "init":
                emitted_init = True
                yield translated
                continue
            if translated["type"] == "result":
                if not emitted_init:
                    emitted_init = True
                    yield {"type": "system", "subtype": "init", "session_id": session_id}
                if not translated.get("result") and last_text:
                    translated["result"] = last_text[:6000]
                done = True
                yield translated
                break
    finally:
        if timed_out or cancelled or done or is_pgroup_alive(pgid) or proc.returncode is None:
            await async_terminate_process_group(proc, pgid=pgid)
        else:
            with contextlib.suppress(TimeoutError, OSError):
                await asyncio.wait_for(proc.wait(), timeout=2.0)
        stderr_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, OSError):
            await stderr_task

    rc = proc.returncode
    if cancelled or (abort_event is not None and abort_event.is_set()):
        raise asyncio.CancelledError("aborted")

    if not emitted_init:
        yield {"type": "system", "subtype": "init", "session_id": session_id}

    if not done:
        err_msg = (
            f"Gemini run timed out after {round(limit_s / 60)} min"
            if timed_out
            else ("".join(stderr_chunks).strip() or last_text or f"gemini exited with code {rc}")
        )
        yield {
            "type": "result",
            "subtype": "success" if rc == 0 and not timed_out else "error",
            "is_error": rc != 0 or timed_out,
            "result": err_msg[:6000],
            "total_cost_usd": None,
        }

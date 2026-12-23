"""Async Cursor CLI subprocess adapter (`agent -p --output-format stream-json`).

Translates `skills/*/SKILL.md` `allowed-tools` into `~/.slipway/coordinator/.cursor/cli.json`,
stamps NDJSON transcripts into `~/.slipway/<KEY>/transcripts/cursor-<session>.ndjson`,
emits `ask` / `blocked` cards, and supports `--resume`.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import json
import os
import re
from collections.abc import AsyncIterator, Iterable
from pathlib import Path
from typing import Any

from slipway.config import get_config, raw_config, slipway_dir
from slipway.runners.cursor_perms import (
    _read_json,
    allow_always,
    always_allowed,
    always_file,
    refused,
    skill_permissions,
    translate,
    workspace,
    write_permissions,
)

_SESSION_SAFE_RE = re.compile(r"[^\w-]")


def _utc_iso() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


async def run_cursor(
    *,
    key: str,
    prompt: str,
    model: str,
    env: dict[str, str] | None = None,
    cancel_event: asyncio.Event | None = None,
    resume: str | None = None,
    once: Iterable[str] = (),
    auto_approve: bool = False,
    bin_path: str = "agent",
    timeout_seconds: float | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Run `agent -p` in `~/.slipway/coordinator`, streaming translated SDK-shaped events.

    Stamps every raw NDJSON event with `timestamp` into `~/.slipway/<KEY>/transcripts/cursor-<session>.ndjson`.
    Stops the subprocess immediately upon emitting `ask` or `blocked` so the conductor can resume later.
    """
    ws = workspace()
    ws.mkdir(parents=True, exist_ok=True)
    write_permissions(once)

    raw_cfg = raw_config()
    sc = get_config()
    dirs = [
        str(slipway_dir()),
        *(str(r["path"]) for r in sc.get("repos", []) if r.get("path")),
        str(sc.get("worktrees") or ""),
    ]
    existing_dirs = [d for d in dirs if d and Path(d).exists()]

    argv = [
        bin_path,
        "-p",
        prompt,
        "--model",
        model,
        "--output-format",
        "stream-json",
        "--trust",
        "--approve-mcps",
    ]
    if auto_approve:
        argv.append("--force")
    argv.extend(["--sandbox", "disabled", "--workspace", str(ws)])
    for d in existing_dirs:
        argv.extend(["--add-dir", d])
    if resume:
        argv.extend(["--resume", resume])

    limits = raw_cfg.get("limits") if isinstance(raw_cfg.get("limits"), dict) else {}
    default_minutes = float(limits.get("cursorRunMinutes") or 60)
    limit_s = timeout_seconds if timeout_seconds is not None else default_minutes * 60.0

    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(ws),
        env=env if env is not None else dict(os.environ),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    def _terminate() -> None:
        with contextlib.suppress(ProcessLookupError, OSError):
            proc.terminate()

    timed_out = False
    stderr_chunks: list[str] = []

    async def _drain_stderr() -> None:
        if proc.stderr is None:
            return
        while True:
            chunk = await proc.stderr.read(4096)
            if not chunk:
                break
            stderr_chunks.append(chunk.decode("utf-8", errors="replace"))
            joined = "".join(stderr_chunks)
            if len(joined) > 4000:
                stderr_chunks[:] = [joined[-4000:]]

    async def _watch_cancel() -> None:
        if cancel_event is None:
            return
        await cancel_event.wait()
        _terminate()

    async def _watch_timeout() -> None:
        nonlocal timed_out
        await asyncio.sleep(limit_s)
        timed_out = True
        _terminate()

    stderr_task = asyncio.create_task(_drain_stderr())
    cancel_task = asyncio.create_task(_watch_cancel()) if cancel_event is not None else None
    timeout_task = asyncio.create_task(_watch_timeout())

    tdir = slipway_dir() / key / "transcripts"
    tdir.mkdir(parents=True, exist_ok=True)
    tfile: Path | None = None
    done = False

    try:
        assert proc.stdout is not None
        while True:
            raw_line = await proc.stdout.readline()
            if not raw_line:
                break
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue

            if tfile is None and msg.get("session_id"):
                safe_sid = _SESSION_SAFE_RE.sub("", str(msg["session_id"]))
                if safe_sid:
                    tfile = tdir / f"cursor-{safe_sid}.ndjson"
            if tfile is not None:
                stamped = {**msg, "timestamp": _utc_iso()}
                with tfile.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(stamped) + "\n")

            out = translate(msg)
            if out is None:
                continue
            yield out
            if out["type"] == "result":
                done = True
            elif out["type"] in ("ask", "blocked"):
                done = True
                _terminate()
                break
    finally:
        timeout_task.cancel()
        if cancel_task is not None:
            cancel_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await timeout_task
        if cancel_task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await cancel_task

    code = await proc.wait()
    await stderr_task

    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeError("aborted")

    if not done:
        stderr_text = "".join(stderr_chunks).strip()
        if timed_out:
            reason = (
                f"the Cursor run hit its time limit ({round(limit_s / 60.0)} min); "
                "press Continue to go on"
            )
        else:
            reason = stderr_text or f"agent exited with code {code}"
        yield {
            "type": "result",
            "subtype": "error",
            "is_error": True,
            "result": reason,
            "total_cost_usd": None,
        }


__all__ = [
    "_read_json",
    "_utc_iso",
    "allow_always",
    "always_allowed",
    "always_file",
    "refused",
    "run_cursor",
    "skill_permissions",
    "translate",
    "workspace",
    "write_permissions",
]

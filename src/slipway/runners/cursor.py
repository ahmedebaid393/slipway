"""Async Cursor CLI subprocess adapter (`agent -p --output-format stream-json`).

Enforces provider sandboxing (`--sandbox enabled`) with a rendered coordinator
`.cursor/sandbox.json` and verifies the global Cursor `slipway-guard.py` hook is
installed and active before launch (fail-closed). Runs the CLI in a dedicated
process group so cancellation or timeout terminates the entire process tree.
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
from slipway.config_sandbox import write_coordinator_cursor_sandbox
from slipway.runners.cursor_perms import (
    _read_json,
    allow_always,
    always_allowed,
    always_file,
    has_active_cursor_guard_hook,
    refused,
    skill_permissions,
    translate,
    workspace,
    write_permissions,
)
from slipway.runners.proc_group import async_terminate_process_group, is_pgroup_alive

_SESSION_SAFE_RE = re.compile(r"[^\w-]")


def _utc_iso() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


async def _readline_with_deadline(
    stream: asyncio.StreamReader,
    deadline: float,
    cancel_event: asyncio.Event | None,
) -> tuple[bytes | None, str]:
    """Read one line bounded by ``deadline`` and ``cancel_event``.

    Returns ``(data, "ok" | "timeout" | "cancelled")``.
    """
    remaining = deadline - asyncio.get_running_loop().time()
    if remaining <= 0:
        return None, "timeout"
    read_task = asyncio.create_task(stream.readline())
    wait_tasks: set[asyncio.Task[Any]] = {read_task}
    cancel_task = asyncio.create_task(cancel_event.wait()) if cancel_event is not None else None
    if cancel_task is not None:
        wait_tasks.add(cancel_task)
    try:
        done, pending = await asyncio.wait(
            wait_tasks, timeout=remaining, return_when=asyncio.FIRST_COMPLETED
        )
        for p in pending:
            p.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        if cancel_task is not None and cancel_task in done:
            return None, "cancelled"
        if read_task not in done:
            return None, "timeout"
        return read_task.result(), "ok"
    except asyncio.CancelledError:
        for t in wait_tasks:
            t.cancel()
        raise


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
    require_guard_hook: bool = True,
) -> AsyncIterator[dict[str, Any]]:
    """Run sandboxed `agent -p` in `~/.slipway/coordinator`, streaming translated SDK-shaped events."""
    if require_guard_hook and not has_active_cursor_guard_hook():
        yield {
            "type": "result",
            "subtype": "error",
            "is_error": True,
            "result": (
                "cursor sandbox/guard unavailable (fail-closed): global ~/.cursor/hooks.json "
                "must have an active slipway-guard.py preToolUse hook with failClosed enabled"
            ),
            "total_cost_usd": None,
        }
        return

    ws = workspace()
    ws.mkdir(parents=True, exist_ok=True)
    try:
        sandbox_file = write_coordinator_cursor_sandbox(key, ws)
        if not sandbox_file.is_file():
            raise OSError(f"missing rendered sandbox policy: {sandbox_file}")
        write_permissions(once, ticket_key=key)
    except Exception as exc:  # noqa: BLE001
        yield {
            "type": "result",
            "subtype": "error",
            "is_error": True,
            "result": f"cursor sandbox unavailable (fail-closed): {exc}",
            "total_cost_usd": None,
        }
        return

    raw_cfg = raw_config()
    sc = get_config()
    # Grant only this ticket's directory, configured repos, and worktrees root (never ~/.slipway root).
    dirs = [
        str(slipway_dir() / key),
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
    argv.extend(["--sandbox", "enabled", "--workspace", str(ws)])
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
        start_new_session=True,
    )
    pgid = proc.pid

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

    stderr_task = asyncio.create_task(_drain_stderr())
    tdir = slipway_dir() / key / "transcripts"
    tdir.mkdir(parents=True, exist_ok=True)
    tfile: Path | None = None
    done = False
    timed_out = False
    cancelled = False
    deadline = asyncio.get_running_loop().time() + limit_s

    try:
        assert proc.stdout is not None
        while True:
            raw_line, status = await _readline_with_deadline(proc.stdout, deadline, cancel_event)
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

    if cancelled or (cancel_event is not None and cancel_event.is_set()):
        raise RuntimeError("aborted")

    if not done:
        stderr_text = "".join(stderr_chunks).strip()
        if timed_out:
            reason = (
                f"the Cursor run hit its time limit ({round(limit_s / 60.0)} min); "
                "press Continue to go on"
            )
        else:
            reason = stderr_text or f"agent exited with code {proc.returncode}"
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
    "has_active_cursor_guard_hook",
    "refused",
    "run_cursor",
    "skill_permissions",
    "translate",
    "workspace",
    "write_permissions",
]

"""Shared environment, confinement, `.env*` backup/restore, and subprocess helpers for headless runs."""

from __future__ import annotations

import asyncio
import datetime
import json
import os
import selectors
import subprocess
import time
from pathlib import Path
from typing import Any

from slipway import SlipwayError
from slipway.config import get_config, slipway_dir
from slipway.runners import codex as codex_runner
from slipway.runners import gemini as gemini_runner
from slipway.runners import ollama as ollama_runner
from slipway.runners.proc_group import is_pgroup_alive, terminate_process_group
from slipway.runners.sandbox_launch import run_proxied_sandboxed_provider


class HeadlessError(SlipwayError):
    """Error raised by headless agent or review runners with a CLI-compatible exit code."""

    def __init__(self, message: str, *, exit_code: int = 2, code: int = 400) -> None:
        super().__init__(message, code=code)
        self.exit_code = exit_code


def _utc_stamp() -> str:
    return datetime.datetime.now(datetime.UTC).strftime("%Y%m%d-%H%M%S")


def _utc_iso() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


def _run_async_provider_headless(
    *, runtime: str, key: str, prompt: str, model: str, cwd: Path,
    env: dict[str, str], out_path: Path, timeout_seconds: int, read_only: bool = False,
) -> int:
    """Execute an async multi-provider runner (ollama/codex/gemini) and write its result JSON."""

    async def _drive() -> dict[str, Any]:
        if runtime == "ollama":
            stream = ollama_runner.run_ollama(
                key=key, prompt=prompt, model=model, cwd=cwd, env=env,
                timeout_seconds=float(timeout_seconds), read_only=read_only,
            )
        else:
            fn = codex_runner.run_codex if runtime == "codex" else gemini_runner.run_gemini
            stream = run_proxied_sandboxed_provider(
                runtime=runtime, key=key, prompt=prompt, model=model, cwd=cwd,
                env=env, runner_fn=fn, timeout_seconds=float(timeout_seconds), read_only=read_only,
            )
        last_result: dict[str, Any] = {
            "type": "result", "subtype": "error", "is_error": True,
            "result": f"{runtime} runner ended without a result",
            "total_cost_usd": 0.0 if runtime == "ollama" else None,
        }
        async for msg in stream:
            if isinstance(msg, dict) and msg.get("type") == "result":
                last_result = msg
        return last_result

    result = asyncio.run(_drive())
    out_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return 1 if result.get("is_error") else 0


def _ensure_in_worktrees(worktree: Path, caller: str) -> Path:
    cfg = get_config()
    wt_root = Path(cfg["worktrees"]).resolve()
    resolved = worktree.resolve()
    try:
        resolved.relative_to(wt_root)
    except ValueError:
        raise HeadlessError(f"{caller}: refusing to run outside {wt_root}: {worktree}", exit_code=2, code=400) from None
    if resolved == wt_root:
        raise HeadlessError(f"{caller}: refusing to run at worktrees root {wt_root}", exit_code=2, code=400)
    if not resolved.is_dir():
        raise HeadlessError(f"{caller}: worktree directory does not exist: {worktree}", exit_code=2, code=400)
    return resolved


def _check_kill_switch(caller: str) -> None:
    if (slipway_dir() / "STOP").exists():
        raise HeadlessError(f"{caller}: kill switch present", exit_code=9, code=409)


def _backup_env_files(worktree: Path) -> dict[Path, tuple[bytes, int]]:
    """Snapshot `.env*` files (depth <= 3, excluding node_modules) in memory (no $TMPDIR leaks)."""
    snapshots: dict[Path, tuple[bytes, int]] = {}
    for root, dirs, files in os.walk(worktree):
        depth = len(Path(root).relative_to(worktree).parts)
        dirs[:] = [d for d in dirs if d != "node_modules" and depth < 3]
        if depth > 3:
            continue
        for filename in files:
            if not filename.lower().startswith(".env"):
                continue
            src = Path(root) / filename
            if src.is_symlink() or not src.is_file():
                continue
            try:
                st = src.stat()
                if st.st_size > 0:
                    snapshots[src.relative_to(worktree)] = (src.read_bytes(), st.st_mode & 0o777)
            except OSError:
                continue
    return snapshots


def _has_symlink_component(root: Path, rel: Path) -> bool:
    cur = root
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            return True
    return False


def _restore_env_files(worktree: Path, backup: dict[Path, tuple[bytes, int]] | Path) -> list[str]:
    """Restore any non-empty backed-up `.env*` file safely without following symlinks."""
    entries: list[tuple[Path, bytes, int]] = []
    if isinstance(backup, dict):
        entries = [(rel, data, mode) for rel, (data, mode) in backup.items() if data]
    else:
        for root, _, files in os.walk(backup):
            for filename in files:
                bak = Path(root) / filename
                if bak.is_file() and bak.stat().st_size > 0:
                    entries.append((bak.relative_to(backup), bak.read_bytes(), bak.stat().st_mode & 0o777))
    restored: list[str] = []
    wt_real = worktree.resolve()
    for rel, data, mode in entries:
        if _has_symlink_component(wt_real, rel.parent):
            continue
        target = wt_real / rel
        if target.is_symlink():
            target.unlink(missing_ok=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.parent.resolve().is_relative_to(wt_real):
            continue
        if target.exists() and not (target.is_file() and target.stat().st_size == 0):
            continue
        tmp = target.parent / f".slipway-restore-{os.getpid()}-{rel.name}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), mode or 0o600)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.replace(tmp, target)
            restored.append(str(rel))
        except OSError:
            tmp.unlink(missing_ok=True)
    return sorted(restored)


def _record_env_restored(result_file: Path, restored: list[str]) -> None:
    if not restored:
        return
    try:
        data = json.loads(result_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    data["envRestored"] = restored
    tmp = result_file.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, result_file)


def _run_cursor_stream(
    argv: list[str], *, cwd: Path, env: dict[str, str], transcript_file: Path,
    result_file: Path, stderr_file: Path, timeout_seconds: int,
) -> int:
    """Spawn Cursor CLI in a dedicated process group with hard deadline on stdout reads."""
    transcript_file.parent.mkdir(parents=True, exist_ok=True)
    result_file.parent.mkdir(parents=True, exist_ok=True)
    last_result: dict[str, Any] | None = None
    timed_out = False
    deadline = time.monotonic() + float(timeout_seconds)
    buf = b""
    sel = selectors.DefaultSelector()

    def _consume_line(raw: bytes, tr_fh: Any) -> None:
        nonlocal last_result
        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            return
        try:
            obj = json.loads(line)
        except ValueError:
            return
        if not isinstance(obj, dict):
            return
        obj["timestamp"] = _utc_iso()
        tr_fh.write(json.dumps(obj) + "\n")
        tr_fh.flush()
        if obj.get("type") == "result":
            last_result = obj

    with stderr_file.open("wb") as err_fh, transcript_file.open("w", encoding="utf-8") as tr_fh:
        proc = subprocess.Popen(
            argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=err_fh, shell=False, start_new_session=True,
        )
        pgid = proc.pid
        assert proc.stdout is not None
        fd = proc.stdout.fileno()
        sel.register(fd, selectors.EVENT_READ)
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    break
                events = sel.select(timeout=remaining)
                if not events:
                    timed_out = True
                    break
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    raw_line, buf = buf.split(b"\n", 1)
                    _consume_line(raw_line, tr_fh)
            if buf:
                _consume_line(buf, tr_fh)
        finally:
            sel.close()
            terminate_process_group(proc, pgid=pgid)
            proc.stdout.close()

    rc = 124 if timed_out else (proc.returncode if proc.returncode is not None else 1)
    if last_result is not None:
        result_file.write_text(json.dumps(last_result) + "\n", encoding="utf-8")
    elif not result_file.exists():
        result_file.write_text("", encoding="utf-8")
    return rc


def _run_claude_json(
    argv: list[str], *, cwd: Path, env: dict[str, str],
    result_file: Path, stderr_file: Path, timeout_seconds: int,
) -> int:
    """Spawn sandboxed Claude CLI in a dedicated process group with `--output-format json`."""
    result_file.parent.mkdir(parents=True, exist_ok=True)
    with result_file.open("wb") as out_fh, stderr_file.open("wb") as err_fh:
        proc = subprocess.Popen(
            argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
            stdout=out_fh, stderr=err_fh, shell=False, start_new_session=True,
        )
        pgid = proc.pid
        try:
            return proc.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            return 124
        finally:
            if is_pgroup_alive(pgid) or proc.poll() is None:
                terminate_process_group(proc, pgid=pgid)

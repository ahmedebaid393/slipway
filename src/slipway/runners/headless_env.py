"""Shared environment, confinement, `.env*` backup/restore, and subprocess helpers for headless runs."""

from __future__ import annotations

import asyncio
import datetime
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from slipway import SlipwayError
from slipway.config import get_config, slipway_dir
from slipway.runners import codex as codex_runner
from slipway.runners import gemini as gemini_runner
from slipway.runners import ollama as ollama_runner
from slipway.sandbox_exec import (
    SandboxUnavailableError,
    build_seatbelt_profile,
    write_temp_profile,
)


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
    *,
    runtime: str,
    key: str,
    prompt: str,
    model: str,
    cwd: Path,
    env: dict[str, str],
    out_path: Path,
    timeout_seconds: int,
) -> int:
    """Execute an async multi-provider runner (ollama/codex/gemini) and write its result JSON."""

    async def _drive() -> dict[str, Any]:
        sb_profile: Path | None = None
        try:
            if runtime == "ollama":
                stream = ollama_runner.run_ollama(
                    key=key,
                    prompt=prompt,
                    model=model,
                    cwd=cwd,
                    env=env,
                    timeout_seconds=float(timeout_seconds),
                )
            else:
                ticket_dir = slipway_dir() / key
                sb_text = build_seatbelt_profile(
                    worktree=cwd,
                    ticket_dir=ticket_dir,
                    allow_network=True,
                )
                sb_profile = write_temp_profile(sb_text)
                if runtime == "codex":
                    stream = codex_runner.run_codex(
                        key=key,
                        prompt=prompt,
                        model=model,
                        cwd=cwd,
                        env=env,
                        timeout_seconds=float(timeout_seconds),
                        seatbelt_profile=sb_profile,
                    )
                else:
                    stream = gemini_runner.run_gemini(
                        key=key,
                        prompt=prompt,
                        model=model,
                        cwd=cwd,
                        env=env,
                        timeout_seconds=float(timeout_seconds),
                        seatbelt_profile=sb_profile,
                    )

            last_result: dict[str, Any] = {
                "type": "result",
                "subtype": "error",
                "is_error": True,
                "result": f"{runtime} runner ended without a result",
                "total_cost_usd": 0.0 if runtime == "ollama" else None,
            }
            async for msg in stream:
                if isinstance(msg, dict) and msg.get("type") == "result":
                    last_result = msg
            return last_result
        except SandboxUnavailableError as exc:
            return {
                "type": "result",
                "subtype": "error",
                "is_error": True,
                "result": f"sandbox unavailable (fail-closed): {exc}",
                "total_cost_usd": 0.0 if runtime == "ollama" else None,
            }
        finally:
            if sb_profile is not None:
                sb_profile.unlink(missing_ok=True)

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
        raise HeadlessError(
            f"{caller}: refusing to run outside {wt_root}: {worktree}",
            exit_code=2,
            code=400,
        ) from None
    if resolved == wt_root:
        raise HeadlessError(
            f"{caller}: refusing to run at worktrees root {wt_root}",
            exit_code=2,
            code=400,
        )
    if not resolved.is_dir():
        raise HeadlessError(
            f"{caller}: worktree directory does not exist: {worktree}",
            exit_code=2,
            code=400,
        )
    return resolved


def _check_kill_switch(caller: str) -> None:
    if (slipway_dir() / "STOP").exists():
        raise HeadlessError(f"{caller}: kill switch present", exit_code=9, code=409)


def _backup_env_files(worktree: Path) -> Path:
    """Copy `.env*` files (depth <= 3, excluding node_modules) into a temporary backup directory."""
    backup_dir = Path(tempfile.mkdtemp(prefix="slipway-envbak-"))
    for root, dirs, files in os.walk(worktree):
        rel_root = Path(root).relative_to(worktree)
        depth = len(rel_root.parts)
        dirs[:] = [d for d in dirs if d != "node_modules" and depth < 3]
        if depth > 3:
            continue
        for filename in files:
            if not filename.startswith(".env"):
                continue
            src = Path(root) / filename
            if not src.is_file() or src.is_symlink():
                continue
            rel = src.relative_to(worktree)
            dst = backup_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    return backup_dir


def _restore_env_files(worktree: Path, backup_dir: Path) -> list[str]:
    """Restore any non-empty backed-up `.env*` file that became missing or 0-byte after the run."""
    restored: list[str] = []
    for root, _, files in os.walk(backup_dir):
        for filename in files:
            bak = Path(root) / filename
            if not bak.is_file() or bak.stat().st_size == 0:
                continue
            rel = bak.relative_to(backup_dir)
            target = worktree / rel
            if not target.exists() or target.stat().st_size == 0:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(bak, target)
                restored.append(str(rel))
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
    argv: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    transcript_file: Path,
    result_file: Path,
    stderr_file: Path,
    timeout_seconds: int,
) -> int:
    """Spawn Cursor CLI, stamp stream-json lines into transcript NDJSON, and write final result JSON."""
    transcript_file.parent.mkdir(parents=True, exist_ok=True)
    result_file.parent.mkdir(parents=True, exist_ok=True)

    last_result: dict[str, Any] | None = None
    with stderr_file.open("wb") as err_fh, transcript_file.open("w", encoding="utf-8") as tr_fh:
        proc = subprocess.Popen(
            argv,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=err_fh,
            shell=False,
        )
        try:
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                obj["timestamp"] = _utc_iso()
                tr_fh.write(json.dumps(obj) + "\n")
                tr_fh.flush()
                if obj.get("type") == "result":
                    last_result = obj
            rc = proc.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            rc = 124

    if last_result is not None:
        result_file.write_text(json.dumps(last_result) + "\n", encoding="utf-8")
    elif not result_file.exists():
        result_file.write_text("", encoding="utf-8")
    return rc


def _run_claude_json(
    argv: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    result_file: Path,
    stderr_file: Path,
    timeout_seconds: int,
) -> int:
    """Spawn sandboxed Claude CLI with `--output-format json`, writing stdout and stderr to files."""
    result_file.parent.mkdir(parents=True, exist_ok=True)
    with result_file.open("wb") as out_fh, stderr_file.open("wb") as err_fh:
        try:
            res = subprocess.run(
                argv,
                cwd=str(cwd),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=out_fh,
                stderr=err_fh,
                timeout=timeout_seconds,
                shell=False,
                check=False,
            )
            return res.returncode
        except subprocess.TimeoutExpired:
            return 124

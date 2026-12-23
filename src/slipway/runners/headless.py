"""Sandboxed headless agent and read-only code/security review runners.

Replaces legacy `skills/slipway/scripts/run-agent.sh` and `bundled-review.sh`:
- Enforces global kill switch (`~/.slipway/STOP`) and strict worktree confinement.
- Counts fix rounds atomically via `slipway.rounds.take_round` (exit code 7 when exhausted).
- Renders `worktree-sandbox.json` (Claude) or `.cursor/sandbox.json` + `.cursor/cli.json` (Cursor).
- Backs up and restores `.env*` files masked/emptied by OS sandboxing, recording `envRestored`.
- Normalizes result JSONs with `runtime`, `model`, `num_turns`, and `total_cost_usd`.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from slipway import SlipwayError
from slipway.config import (
    get_config,
    normalize_result_file,
    repo_of_worktree,
    repo_root,
    resolve_effort,
    resolve_model,
    resolve_runtime,
    slipway_dir,
    write_cursor_sandbox,
    write_sandbox_settings,
)
from slipway.keys import is_valid_key
from slipway.providers import VALID_RUNTIMES
from slipway.rounds import ROUND_KINDS, RoundLimitError, take_round
from slipway.runners import codex as codex_runner
from slipway.runners import gemini as gemini_runner
from slipway.runners import ollama as ollama_runner
from slipway.sandbox_exec import (
    SandboxUnavailableError,
    build_seatbelt_profile,
    write_temp_profile,
)

VALID_REVIEW_KINDS = ("code-review", "security-review")
VALID_REVIEW_EFFORTS = ("low", "medium", "high", "xhigh", "max")

_MODE_FIXES_RE = re.compile(r"^mode:\s*fixes\b", re.IGNORECASE | re.MULTILINE)
_CONTINUATION_YES_RE = re.compile(r"^continuation:\s*yes\b", re.IGNORECASE | re.MULTILINE)


class HeadlessError(SlipwayError):
    """Error raised by headless agent or review runners with a CLI-compatible exit code."""

    def __init__(self, message: str, *, exit_code: int = 2, code: int = 400) -> None:
        super().__init__(message, code=code)
        self.exit_code = exit_code


def _utc_stamp() -> str:
    return datetime.datetime.now(datetime.UTC).strftime("%Y%m%d-%H%M%S")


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


def _utc_iso() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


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


def run_headless_agent(
    worktree: str | Path,
    key: str,
    role: str,
    model: str,
    task_file: str | Path,
    *,
    max_turns: int = 80,
    round_kind: str | None = None,
    timeout_seconds: int = 3600,
    runtime_override: str | None = None,
    claude_bin: str = "claude",
    cursor_bin: str = "agent",
) -> dict[str, Any]:
    """Run a sandboxed headless implementer/fixer agent inside a ticket worktree.

    Returns a dict containing `result_path`, `exit_code`, `runtime`, `model`, and `env_restored`.
    Raises `HeadlessError` with exit codes matching legacy `run-agent.sh` (9=STOP, 7=round limit, 2=usage).
    """
    _check_kill_switch("run-agent")
    if not is_valid_key(key):
        raise HeadlessError(f"run-agent: invalid ticket key: {key!r}", exit_code=2, code=400)
    wt = _ensure_in_worktrees(Path(worktree), "run-agent")

    task_path = Path(task_file)
    if not task_path.is_file():
        raise HeadlessError(f"run-agent: task file not found: {task_path}", exit_code=2, code=400)
    task_text = task_path.read_text(encoding="utf-8")

    # Enforce round limits on fix runs unless this is a continuation after hitting a turn cap
    if _MODE_FIXES_RE.search(task_text) and not _CONTINUATION_YES_RE.search(task_text):
        kind = (round_kind or os.environ.get("SLIPWAY_ROUND_KIND") or "").strip()
        if kind not in ROUND_KINDS:
            raise HeadlessError(
                "run-agent: a fixes run needs SLIPWAY_ROUND_KIND=review|fixReview|ci|conflict",
                exit_code=2,
                code=400,
            )
        round_repo = repo_of_worktree(wt)
        if not round_repo:
            raise HeadlessError(
                f"run-agent: {wt} is not <worktrees>/<repo>/<KEY> for a repo in slipway.json",
                exit_code=2,
                code=400,
            )
        try:
            take_round(key, round_repo, kind)
        except RoundLimitError as exc:
            raise HeadlessError(str(exc), exit_code=7, code=409) from exc

    runtime = runtime_override if runtime_override in VALID_RUNTIMES else resolve_runtime(key)
    resolved_model = resolve_model(model, runtime, key)
    effort = resolve_effort(model)

    prompt_file = repo_root() / "skills" / "slipway" / "prompts" / f"{role}.md"
    if not prompt_file.is_file():
        raise HeadlessError(f"run-agent: role prompt not found: {prompt_file}", exit_code=2, code=400)
    role_prompt = prompt_file.read_text(encoding="utf-8")

    ticket_dir = slipway_dir() / key
    ticket_dir.mkdir(parents=True, exist_ok=True)
    repo_name = wt.parent.name
    out_path = ticket_dir / f"{role}-{repo_name}-{_utc_stamp()}.json"
    stderr_path = Path(f"{out_path}.stderr")

    env = {**os.environ, "SLIPWAY_SANDBOXED": "1"}
    env_backup = _backup_env_files(wt)
    sandbox_tmp: Path | None = None

    try:
        if runtime in ("ollama", "codex", "gemini"):
            full_prompt = f"{role_prompt}\n\n---\n\n{task_text}"
            rc = _run_async_provider_headless(
                runtime=runtime,
                key=key,
                prompt=full_prompt,
                model=resolved_model,
                cwd=wt,
                env=env,
                out_path=out_path,
                timeout_seconds=timeout_seconds,
            )
        elif runtime == "cursor":
            try:
                write_cursor_sandbox(wt)
            except Exception as exc:
                raise HeadlessError(
                    f"run-agent: cannot write the Cursor sandbox file: {exc}",
                    exit_code=2,
                    code=500,
                ) from exc

            full_prompt = (
                f"{role_prompt}\n\n---\n\n"
                f"Runtime: Cursor ({resolved_model}). Commits get Cursor's own trailer: add no Co-Authored-By line.\n\n"
                f"{task_text}"
            )
            tr_path = ticket_dir / "transcripts" / f"{out_path.stem}.ndjson"
            argv = [
                cursor_bin,
                "-p",
                full_prompt,
                "--model",
                resolved_model,
                "--sandbox",
                "enabled",
                "--trust",
                "--workspace",
                str(wt),
                "--add-dir",
                str(ticket_dir),
                "--output-format",
                "stream-json",
            ]
            rc = _run_cursor_stream(
                argv,
                cwd=wt,
                env=env,
                transcript_file=tr_path,
                result_file=out_path,
                stderr_file=stderr_path,
                timeout_seconds=timeout_seconds,
            )
        else:
            try:
                sandbox_tmp = write_sandbox_settings(key)
            except Exception as exc:
                raise HeadlessError(
                    f"run-agent: cannot render the sandbox settings: {exc}",
                    exit_code=2,
                    code=500,
                ) from exc

            argv = [
                claude_bin,
                "-p",
                task_text,
                "--model",
                resolved_model,
            ]
            if effort:
                argv.extend(["--effort", effort])
            argv.extend(
                [
                    "--max-turns",
                    str(max_turns),
                    "--permission-mode",
                    "acceptEdits",
                    "--settings",
                    str(sandbox_tmp),
                    "--add-dir",
                    str(ticket_dir),
                    "--append-system-prompt",
                    role_prompt,
                    "--output-format",
                    "json",
                ]
            )
            rc = _run_claude_json(
                argv,
                cwd=wt,
                env=env,
                result_file=out_path,
                stderr_file=stderr_path,
                timeout_seconds=timeout_seconds,
            )

        normalize_result_file(out_path, runtime, resolved_model)
        restored = _restore_env_files(wt, env_backup)
        if restored:
            print(
                f"run-agent: restored .env files the run had emptied: {' '.join(restored)}",
                file=sys.stderr,
            )
            _record_env_restored(out_path, restored)
    finally:
        shutil.rmtree(env_backup, ignore_errors=True)
        if sandbox_tmp is not None:
            sandbox_tmp.unlink(missing_ok=True)

    return {
        "result_path": str(out_path),
        "exit_code": rc,
        "runtime": runtime,
        "model": resolved_model,
        "env_restored": restored,
    }


def run_bundled_review(
    worktree: str | Path,
    key: str,
    kind: str,
    *,
    effort: str = "high",
    timeout_seconds: int = 2400,
    runtime_override: str | None = None,
    claude_bin: str = "claude",
    cursor_bin: str = "agent",
    skip_fetch: bool = False,
) -> dict[str, Any]:
    """Run a sandboxed read-only code-review or security-review inside a ticket worktree.

    Returns `{"result_path": str, "exit_code": int, "runtime": str, "model": str}`.
    Raises `HeadlessError` with exit codes matching legacy `bundled-review.sh` (9=STOP, 2=usage, 3=git error).
    """
    _check_kill_switch("bundled-review")
    if not is_valid_key(key):
        raise HeadlessError(f"bundled-review: invalid ticket key: {key!r}", exit_code=2, code=400)
    wt = _ensure_in_worktrees(Path(worktree), "bundled-review")

    if kind not in VALID_REVIEW_KINDS:
        raise HeadlessError(
            "bundled-review: kind must be code-review or security-review",
            exit_code=2,
            code=400,
        )
    if effort not in VALID_REVIEW_EFFORTS:
        raise HeadlessError(f"bundled-review: bad effort {effort}", exit_code=2, code=400)

    cfg = get_config()
    merge_target = str(cfg.get("mergeTarget") or "main")

    if not skip_fetch:
        fetch_res = subprocess.run(
            ["git", "-C", str(wt), "fetch", "-q", "origin", merge_target],
            capture_output=True,
            text=True,
            shell=False,
            check=False,
        )
        if fetch_res.returncode != 0:
            raise HeadlessError(
                f"bundled-review: git fetch failed: {fetch_res.stderr.strip()}",
                exit_code=3,
                code=500,
            )

    runtime = runtime_override if runtime_override in VALID_RUNTIMES else resolve_runtime(key)
    model = resolve_model("reason", runtime, key)
    ticket_dir = slipway_dir() / key
    ticket_dir.mkdir(parents=True, exist_ok=True)
    stamp = f"{wt.parent.name}-{_utc_stamp()}"
    out_path = ticket_dir / f"{kind}-{stamp}.json"
    stderr_path = Path(f"{out_path}.stderr")

    env = dict(os.environ)
    sandbox_tmp: Path | None = None

    try:
        if runtime in ("ollama", "codex", "gemini"):
            root = repo_root()
            prompt_file = root / "skills" / "slipway" / "prompts" / f"{kind}.md"
            if not prompt_file.is_file():
                raise HeadlessError(
                    f"bundled-review: review prompt not found: {prompt_file}",
                    exit_code=2,
                    code=500,
                )
            diff_res = subprocess.run(
                [
                    "git",
                    "-C",
                    str(wt),
                    "diff",
                    f"origin/{merge_target}...HEAD",
                    "--",
                    ".",
                    ":(exclude)intents/",
                ],
                capture_output=True,
                shell=False,
                check=False,
            )
            diff_text = diff_res.stdout.decode("utf-8", errors="replace")[:80_000]
            task = f"{prompt_file.read_text(encoding='utf-8')}\n\n---\n\n```diff\n{diff_text}\n```"
            rc = _run_async_provider_headless(
                runtime=runtime,
                key=key,
                prompt=task,
                model=model,
                cwd=wt,
                env=env,
                out_path=out_path,
                timeout_seconds=timeout_seconds,
            )
        elif runtime == "cursor":
            try:
                write_cursor_sandbox(wt)
            except Exception as exc:
                raise HeadlessError(
                    f"bundled-review: cannot write the Cursor sandbox file: {exc}",
                    exit_code=2,
                    code=500,
                ) from exc

            diff_path = ticket_dir / f"{kind}-{stamp}.patch"
            diff_res = subprocess.run(
                [
                    "git",
                    "-C",
                    str(wt),
                    "diff",
                    f"origin/{merge_target}...HEAD",
                    "--",
                    ".",
                    ":(exclude)intents/",
                ],
                capture_output=True,
                shell=False,
                check=False,
            )
            if diff_res.returncode != 0:
                raise HeadlessError(
                    f"bundled-review: git diff failed: {diff_res.stderr.decode('utf-8', errors='replace').strip()}",
                    exit_code=3,
                    code=500,
                )
            diff_path.write_bytes(diff_res.stdout)

            root = repo_root()
            prompt_file = root / "skills" / "slipway" / "prompts" / f"{kind}.md"
            if not prompt_file.is_file():
                raise HeadlessError(
                    f"bundled-review: review prompt not found: {prompt_file}",
                    exit_code=2,
                    code=500,
                )
            guidance = root / "security" / "claude-security-guidance.md"
            task = (
                f"{prompt_file.read_text(encoding='utf-8')}\n\n---\n\n"
                f"Diff: {diff_path}\n"
                f"Security guidance: {guidance}\n"
            )
            tr_path = ticket_dir / "transcripts" / f"{kind}-{stamp}.ndjson"
            argv = [
                cursor_bin,
                "-p",
                task,
                "--model",
                model,
                "--mode",
                "plan",
                "--sandbox",
                "enabled",
                "--trust",
                "--workspace",
                str(wt),
                "--add-dir",
                str(ticket_dir),
                "--output-format",
                "stream-json",
            ]
            rc = _run_cursor_stream(
                argv,
                cwd=wt,
                env=env,
                transcript_file=tr_path,
                result_file=out_path,
                stderr_file=stderr_path,
                timeout_seconds=timeout_seconds,
            )
        else:
            try:
                sandbox_tmp = write_sandbox_settings(key)
            except Exception as exc:
                raise HeadlessError(
                    f"bundled-review: cannot render the sandbox settings: {exc}",
                    exit_code=2,
                    code=500,
                ) from exc

            review_prompt = (
                f"/code-review {effort} origin/{merge_target}...HEAD"
                if kind == "code-review"
                else "/security-review"
            )
            reason_effort = resolve_effort("reason")
            argv = [
                claude_bin,
                "-p",
                review_prompt,
                "--model",
                model,
            ]
            if reason_effort:
                argv.extend(["--effort", reason_effort])
            argv.extend(
                [
                    "--max-turns",
                    "120",
                    "--permission-mode",
                    "default",
                    "--disallowedTools",
                    "Edit,Write,NotebookEdit",
                    "--settings",
                    str(sandbox_tmp),
                    "--output-format",
                    "json",
                ]
            )
            rc = _run_claude_json(
                argv,
                cwd=wt,
                env=env,
                result_file=out_path,
                stderr_file=stderr_path,
                timeout_seconds=timeout_seconds,
            )

        normalize_result_file(out_path, runtime, model)
    finally:
        if sandbox_tmp is not None:
            sandbox_tmp.unlink(missing_ok=True)

    return {
        "result_path": str(out_path),
        "exit_code": rc,
        "runtime": runtime,
        "model": model,
    }


async def run_headless_agent_async(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Async wrapper around `run_headless_agent` executing in a worker thread."""
    return await asyncio.to_thread(run_headless_agent, *args, **kwargs)


async def run_bundled_review_async(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Async wrapper around `run_bundled_review` executing in a worker thread."""
    return await asyncio.to_thread(run_bundled_review, *args, **kwargs)

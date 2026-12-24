"""Sandboxed headless implementer/fixer agent runner (`run_headless_agent`)."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any

from slipway.config import (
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
from slipway.runners.headless_env import (
    HeadlessError,
    _backup_env_files,
    _check_kill_switch,
    _ensure_in_worktrees,
    _record_env_restored,
    _restore_env_files,
    _run_async_provider_headless,
    _run_claude_json,
    _run_cursor_stream,
    _utc_stamp,
)

_MODE_FIXES_RE = re.compile(r"^mode:\s*fixes\b", re.IGNORECASE | re.MULTILINE)
_CONTINUATION_YES_RE = re.compile(r"^continuation:\s*yes\b", re.IGNORECASE | re.MULTILINE)
_SAFE_ROLE_RE = re.compile(r"^[a-z][a-z0-9-]{0,40}$")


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

    if not isinstance(role, str) or not _SAFE_ROLE_RE.fullmatch(role):
        raise HeadlessError(f"run-agent: invalid role: {role!r}", exit_code=2, code=400)
    prompts_dir = (repo_root() / "skills" / "slipway" / "prompts").resolve()
    prompt_file = (prompts_dir / f"{role}.md").resolve()
    if not prompt_file.is_relative_to(prompts_dir) or not prompt_file.is_file():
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
    restored: list[str] = []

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
    finally:
        restored = _restore_env_files(wt, env_backup)
        if restored:
            print(
                f"run-agent: restored .env files the run had emptied: {' '.join(restored)}",
                file=sys.stderr,
            )
            _record_env_restored(out_path, restored)
        if sandbox_tmp is not None:
            sandbox_tmp.unlink(missing_ok=True)

    return {
        "result_path": str(out_path),
        "exit_code": rc,
        "runtime": runtime,
        "model": resolved_model,
        "env_restored": restored,
    }

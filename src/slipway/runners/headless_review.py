"""Sandboxed read-only code-review and security-review runner (`run_bundled_review`)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

from slipway.config import (
    get_config,
    normalize_result_file,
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
from slipway.runners.headless_env import (
    HeadlessError,
    _check_kill_switch,
    _ensure_in_worktrees,
    _run_async_provider_headless,
    _run_claude_json,
    _run_cursor_stream,
    _utc_stamp,
)

VALID_REVIEW_KINDS = ("code-review", "security-review")
VALID_REVIEW_EFFORTS = ("low", "medium", "high", "xhigh", "max")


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
                read_only=True,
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
                    "Edit,Write,MultiEdit,NotebookEdit,Bash",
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

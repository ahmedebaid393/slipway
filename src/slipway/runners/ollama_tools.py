"""PydanticAI tool definitions for Slipway's guarded local Ollama agent runner."""

from __future__ import annotations

import asyncio
import contextlib
import fnmatch
import json
import os
import re
from pathlib import Path
from typing import Any

from pydantic_ai import Agent, RunContext

from slipway.config import slipway_dir
from slipway.runners.ollama_guard import (
    OllamaDeps,
    _append_ndjson,
    _authorize_tool,
    _resolve_path,
    is_confined_path,
    is_secret_path,
)
from slipway.sandbox_exec import (
    SandboxUnavailableError,
    build_seatbelt_profile,
    wrap_command,
    write_temp_profile,
)

_SYSTEM_PROMPT = (
    "You are Slipway's local autonomous engineering agent running on Ollama. "
    "Use the provided file, search, shell, and user-question tools to inspect the "
    "repository, plan carefully, make minimal well-tested changes, and summarize "
    "your results concisely. Never bypass safety rules or modify human-only files."
)


def _build_ollama_agent(model_obj: Any) -> Agent[OllamaDeps, str]:
    """Create a PydanticAI Agent with Slipway's guarded engineering tools."""
    agent: Agent[OllamaDeps, str] = Agent(
        model_obj,
        deps_type=OllamaDeps,
        system_prompt=_SYSTEM_PROMPT,
    )

    @agent.tool
    async def read_file(
        ctx: RunContext[OllamaDeps],
        file_path: str,
        start_line: int = 1,
        end_line: int = 400,
    ) -> str:
        """Read lines from a file on disk."""
        raw_p = Path(file_path).expanduser()
        raw_target = raw_p if raw_p.is_absolute() else ctx.deps.cwd / raw_p
        resolved = str(_resolve_path(ctx.deps.cwd, file_path))
        if is_secret_path(raw_target) or is_secret_path(resolved):
            return f"ERROR: reading secret file is denied: {file_path}"
        if not is_confined_path(resolved, ctx.deps.cwd, ctx.deps.key, write=False):
            return f"ERROR: path outside ticket workspace is denied: {file_path}"
        ok, _, err = await _authorize_tool(ctx.deps, "Read", {"file_path": resolved})
        _append_ndjson(
            ctx.deps.transcript_path,
            {"type": "tool_use", "name": "Read", "input": {"file_path": resolved}, "allowed": ok},
        )
        if not ok:
            return f"ERROR: {err}"
        try:
            lines = Path(resolved).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as exc:
            return f"ERROR: {exc}"
        lo = max(1, start_line) - 1
        hi = max(lo, end_line)
        snippet = "\n".join(f"{i + 1}: {line}" for i, line in enumerate(lines[lo:hi], start=lo))
        return snippet[: ctx.deps.max_file_bytes]

    @agent.tool
    async def write_file(ctx: RunContext[OllamaDeps], file_path: str, content: str) -> str:
        """Write full text content to a file, creating parent directories if needed."""
        if ctx.deps.read_only:
            return "ERROR: write_file is disabled in read-only review mode"
        raw_p = Path(file_path).expanduser()
        raw_target = raw_p if raw_p.is_absolute() else ctx.deps.cwd / raw_p
        resolved = str(_resolve_path(ctx.deps.cwd, file_path))
        if is_secret_path(raw_target) or is_secret_path(resolved):
            return f"ERROR: modifying secret file is denied: {file_path}"
        if not is_confined_path(resolved, ctx.deps.cwd, ctx.deps.key, write=True):
            return f"ERROR: writing outside ticket workspace is denied: {file_path}"
        ok, _, err = await _authorize_tool(
            ctx.deps, "Write", {"file_path": resolved, "content": content}
        )
        _append_ndjson(
            ctx.deps.transcript_path,
            {"type": "tool_use", "name": "Write", "input": {"file_path": resolved}, "allowed": ok},
        )
        if not ok:
            return f"ERROR: {err}"
        try:
            target = Path(resolved)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            return f"Wrote {len(content)} bytes to {resolved}"
        except OSError as exc:
            return f"ERROR: {exc}"

    @agent.tool
    async def edit_file(
        ctx: RunContext[OllamaDeps], file_path: str, old_string: str, new_string: str
    ) -> str:
        """Replace an exact substring in an existing file."""
        if ctx.deps.read_only:
            return "ERROR: edit_file is disabled in read-only review mode"
        raw_p = Path(file_path).expanduser()
        raw_target = raw_p if raw_p.is_absolute() else ctx.deps.cwd / raw_p
        resolved = str(_resolve_path(ctx.deps.cwd, file_path))
        if is_secret_path(raw_target) or is_secret_path(resolved):
            return f"ERROR: modifying secret file is denied: {file_path}"
        if not is_confined_path(resolved, ctx.deps.cwd, ctx.deps.key, write=True):
            return f"ERROR: editing outside ticket workspace is denied: {file_path}"
        ok, _, err = await _authorize_tool(
            ctx.deps,
            "Edit",
            {"file_path": resolved, "old_string": old_string, "new_string": new_string},
        )
        _append_ndjson(
            ctx.deps.transcript_path,
            {"type": "tool_use", "name": "Edit", "input": {"file_path": resolved}, "allowed": ok},
        )
        if not ok:
            return f"ERROR: {err}"
        try:
            target = Path(resolved)
            text = target.read_text(encoding="utf-8")
            if old_string not in text:
                return "ERROR: old_string not found in file"
            target.write_text(text.replace(old_string, new_string, 1), encoding="utf-8")
            return f"Updated {resolved}"
        except OSError as exc:
            return f"ERROR: {exc}"

    @agent.tool
    async def list_files(
        ctx: RunContext[OllamaDeps], directory: str = ".", pattern: str = "*"
    ) -> str:
        """List files under a directory matching a glob pattern."""
        root = _resolve_path(ctx.deps.cwd, directory)
        if not is_confined_path(root, ctx.deps.cwd, ctx.deps.key, write=False):
            return f"ERROR: directory outside ticket workspace is denied: {directory}"
        ok, _, err = await _authorize_tool(
            ctx.deps, "Glob", {"path": str(root), "pattern": pattern}
        )
        if not ok:
            return f"ERROR: {err}"
        matches: list[str] = []
        skip = {".git", "node_modules", ".venv", "__pycache__", "dist"}
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in sorted(dirnames) if d not in skip]
            for fn in sorted(filenames):
                if fnmatch.fnmatch(fn, pattern):
                    rel = os.path.relpath(os.path.join(dirpath, fn), root)
                    matches.append(rel)
                    if len(matches) >= 200:
                        return "\n".join(matches) + "\n... (truncated)"
        return "\n".join(matches) or "(no matching files)"

    @agent.tool
    async def grep_files(
        ctx: RunContext[OllamaDeps], pattern: str, directory: str = "."
    ) -> str:
        """Search files for a regex pattern."""
        root = _resolve_path(ctx.deps.cwd, directory)
        if not is_confined_path(root, ctx.deps.cwd, ctx.deps.key, write=False):
            return f"ERROR: directory outside ticket workspace is denied: {directory}"
        ok, _, err = await _authorize_tool(
            ctx.deps, "Grep", {"path": str(root), "pattern": pattern}
        )
        if not ok:
            return f"ERROR: {err}"
        try:
            rx = re.compile(pattern)
        except re.error as exc:
            return f"ERROR: invalid regex: {exc}"
        hits: list[str] = []
        skip = {".git", "node_modules", ".venv", "__pycache__", "dist"}
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in sorted(dirnames) if d not in skip]
            for fn in sorted(filenames):
                full = Path(dirpath) / fn
                if is_secret_path(full):
                    continue
                try:
                    if full.stat().st_size > 256_000:
                        continue
                    for idx, line in enumerate(
                        full.read_text(encoding="utf-8", errors="replace").splitlines(), start=1
                    ):
                        if rx.search(line):
                            rel = os.path.relpath(full, root)
                            hits.append(f"{rel}:{idx}: {line[:200]}")
                            if len(hits) >= 100:
                                return "\n".join(hits) + "\n... (truncated)"
                except OSError:
                    continue
        return "\n".join(hits) or "(no matches)"

    @agent.tool
    async def run_shell(ctx: RunContext[OllamaDeps], command: str) -> str:
        """Execute a shell command inside the ticket working directory under OS Seatbelt."""
        if ctx.deps.read_only:
            return "ERROR: run_shell is disabled in read-only review mode"
        ok, _, err = await _authorize_tool(ctx.deps, "Bash", {"command": command})
        _append_ndjson(
            ctx.deps.transcript_path,
            {"type": "tool_use", "name": "Bash", "input": {"command": command}, "allowed": ok},
        )
        if not ok:
            return f"ERROR: {err}"
        profile_path: Path | None = None
        proc: asyncio.subprocess.Process | None = None
        try:
            tdir = slipway_dir() / ctx.deps.key
            profile_text = build_seatbelt_profile(
                worktree=ctx.deps.cwd,
                ticket_dir=tdir,
                network_mode="disabled",
            )
            profile_path = write_temp_profile(profile_text)
            argv = wrap_command(["/bin/bash", "-c", command], profile_path)
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=str(ctx.deps.cwd),
                env={**os.environ, **ctx.deps.env},
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=120.0)
        except SandboxUnavailableError as exc:
            return f"ERROR: sandbox unavailable (fail-closed): {exc}"
        except TimeoutError:
            if proc is not None and proc.returncode is None:
                with contextlib.suppress(ProcessLookupError, OSError):
                    proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except TimeoutError:
                    with contextlib.suppress(ProcessLookupError, OSError):
                        proc.kill()
                    with contextlib.suppress(OSError):
                        await proc.wait()
            return "ERROR: command timed out after 120s"
        except OSError as exc:
            return f"ERROR: {exc}"
        finally:
            if profile_path is not None:
                profile_path.unlink(missing_ok=True)
        out = stdout.decode("utf-8", errors="replace")
        err_text = stderr.decode("utf-8", errors="replace")
        combined = f"exit={proc.returncode}\n{out}"
        if err_text:
            combined += f"\nSTDERR:\n{err_text}"
        return combined[:16_000]

    @agent.tool
    async def ask_user(
        ctx: RunContext[OllamaDeps],
        question: str,
        options: list[str] | None = None,
    ) -> str:
        """Ask the human operator a question via the Slipway approval card."""
        tool_input = {
            "questions": [
                {
                    "question": question,
                    "header": "Ollama Agent",
                    "multiSelect": False,
                    "options": [{"label": o, "description": ""} for o in (options or [])],
                }
            ]
        }
        ok, updated, err = await _authorize_tool(ctx.deps, "AskUserQuestion", tool_input)
        if not ok:
            return f"User declined: {err}"
        answers = updated.get("answers") if isinstance(updated, dict) else None
        if isinstance(answers, dict):
            return json.dumps(answers)
        return "Approved"

    return agent

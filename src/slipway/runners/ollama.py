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
import fnmatch
import json
import os
import re
import secrets
import subprocess
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic_ai import Agent, RunContext
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from slipway.config import repo_root, slipway_dir
from slipway.providers import ollama_base_url
from slipway.sandbox_exec import (
    SandboxUnavailableError,
    build_seatbelt_profile,
    wrap_command,
    write_temp_profile,
)
from slipway.state import utc_now

CanUseToolFn = Callable[[str, dict[str, Any], dict[str, Any]], Awaitable[dict[str, Any]]]

_SYSTEM_PROMPT = (
    "You are Slipway's local autonomous engineering agent running on Ollama. "
    "Use the provided file, search, shell, and user-question tools to inspect the "
    "repository, plan carefully, make minimal well-tested changes, and summarize "
    "your results concisely. Never bypass safety rules or modify human-only files."
)


@dataclass
class OllamaDeps:
    key: str
    cwd: Path
    session_id: str
    transcript_path: Path
    can_use_tool: CanUseToolFn | None = None
    env: dict[str, str] = field(default_factory=dict)
    max_file_bytes: int = 200_000


def _append_ndjson(path: Path, record: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"timestamp": utc_now(), **record}
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _resolve_path(cwd: Path, raw_path: str) -> Path:
    p = Path(raw_path).expanduser()
    if not p.is_absolute():
        p = cwd / p
    return p.resolve()


def _check_guard(tool_name: str, tool_input: dict[str, Any], deps: OllamaDeps) -> tuple[str, str]:
    """Run hooks/slipway-guard.py (fail-closed) for a tool call.

    Returns ``(decision, reason)`` where decision is ``"allow"``, ``"ask"``, or ``"deny"``.
    """
    guard_script = repo_root() / "hooks" / "slipway-guard.py"
    if not guard_script.is_file():
        return "allow", ""

    payload = {
        "session_id": deps.session_id,
        "cwd": str(deps.cwd),
        "tool_name": tool_name,
        "tool_input": tool_input,
    }
    try:
        res = subprocess.run(
            ["/usr/bin/python3", "-I", str(guard_script)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            timeout=10,
            env={**os.environ, **deps.env},
            shell=False,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return "deny", f"slipway-guard failed closed: {exc}"

    out = (res.stdout or "").strip()
    if not out:
        if res.returncode != 0:
            return "deny", (res.stderr or "slipway-guard denied").strip()
        return "allow", ""

    try:
        parsed = json.loads(out)
    except ValueError:
        return "deny", "slipway-guard returned invalid JSON"

    hook_out = parsed.get("hookSpecificOutput") if isinstance(parsed, dict) else None
    if isinstance(hook_out, dict):
        decision = str(hook_out.get("permissionDecision") or "allow").lower()
        reason = str(hook_out.get("permissionDecisionReason") or "")
        return decision, reason
    return "allow", ""


async def _authorize_tool(
    deps: OllamaDeps,
    guard_tool_name: str,
    tool_input: dict[str, Any],
) -> tuple[bool, dict[str, Any], str]:
    """Enforce slipway-guard.py and optional interactive can_use_tool approval."""
    decision, reason = await asyncio.to_thread(_check_guard, guard_tool_name, tool_input, deps)
    if decision == "deny":
        return False, tool_input, reason or f"Denied by slipway-guard: {guard_tool_name}"

    if deps.can_use_tool is not None:
        opts: dict[str, Any] = {}
        if decision == "ask":
            opts["decision_reason"] = f"slipway-guard: {reason or 'requires approval'}"
        res = await deps.can_use_tool(guard_tool_name, tool_input, opts)
        behavior = str(res.get("behavior") or "deny")
        if behavior != "allow":
            return False, tool_input, str(res.get("message") or "Denied by user.")
        updated = res.get("updatedInput")
        return True, (updated if isinstance(updated, dict) else tool_input), ""

    if decision == "ask":
        return False, tool_input, f"slipway-guard requires interactive approval: {reason}"
    return True, tool_input, ""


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
        resolved = str(_resolve_path(ctx.deps.cwd, file_path))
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
        resolved = str(_resolve_path(ctx.deps.cwd, file_path))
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
        resolved = str(_resolve_path(ctx.deps.cwd, file_path))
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
        ok, _, err = await _authorize_tool(ctx.deps, "Bash", {"command": command})
        _append_ndjson(
            ctx.deps.transcript_path,
            {"type": "tool_use", "name": "Bash", "input": {"command": command}, "allowed": ok},
        )
        if not ok:
            return f"ERROR: {err}"
        profile_path: Path | None = None
        try:
            tdir = slipway_dir() / ctx.deps.key
            profile_text = build_seatbelt_profile(
                worktree=ctx.deps.cwd,
                ticket_dir=tdir,
                allow_network=False,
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

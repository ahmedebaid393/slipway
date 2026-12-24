"""Process-tree inspection, ticket stop signalling, graceful shutdown, and stream spawning."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import signal
from collections.abc import AsyncIterator, Callable, Iterable
from typing import Any

from slipway import SlipwayError
from slipway import lock as ticket_lock
from slipway.config import get_config, resolve_model, write_sandbox_settings
from slipway.keys import is_valid_key, key_src
from slipway.runners import codex as codex_runner
from slipway.runners import cursor as cursor_runner
from slipway.runners import gemini as gemini_runner
from slipway.runners import ollama as ollama_runner
from slipway.runners.conductor_models import (
    SHUTDOWN_GRACE_SECONDS,
    RunRecord,
    _claude_always,
    _clear_waiting,
    _dir_of,
    _stop_file,
    log_line,
)
from slipway.runners.sandbox_launch import run_proxied_sandboxed_provider
from slipway.state import utc_now

_PS_LINE_RE = re.compile(r"^(\d+)\s+(\d+)\s+(.*)$")

try:
    from claude_agent_sdk import (
        ClaudeAgentOptions,
        PermissionResultAllow,
        PermissionResultDeny,
    )
    from claude_agent_sdk import query as _sdk_query
except ImportError:  # pragma: no cover - optional runtime fallback
    ClaudeAgentOptions = None  # type: ignore[assignment,misc]
    PermissionResultAllow = None  # type: ignore[assignment,misc]
    PermissionResultDeny = None  # type: ignore[assignment,misc]
    _sdk_query = None


async def _run_with_temp_settings(
    settings_path: Any,
    stream: AsyncIterator[Any],
) -> AsyncIterator[Any]:
    try:
        async for msg in stream:
            yield msg
    finally:
        settings_path.unlink(missing_ok=True)


def open_provider_stream(
    *,
    runtime: str,
    key: str,
    prompt: str,
    cwd_str: str,
    env: dict[str, str],
    caps: dict[str, float | int],
    run: RunRecord,
    resume: str | None,
    once: Iterable[str],
    auto: bool,
    can_use_tool: Callable[..., Any],
    starter: Callable[..., AsyncIterator[Any]] | None,
    cursor_starter: Callable[..., AsyncIterator[Any]] | None,
    provider_starters: dict[str, Callable[..., AsyncIterator[Any]]],
    cursor_model_fn: Callable[[str], str],
) -> AsyncIterator[Any]:
    """Select and open the async event stream for the resolved runtime provider."""
    if runtime == "cursor":
        fn = provider_starters.get("cursor") or cursor_starter or cursor_runner.run_cursor
        return fn(
            key=key, prompt=prompt, model=cursor_model_fn(key), env=env,
            cancel_event=run.cancel_event, resume=resume, once=list(once), auto_approve=auto,
        )
    if runtime == "ollama":
        fn = provider_starters.get("ollama") or ollama_runner.run_ollama
        return fn(
            key=key, prompt=prompt, model=resolve_model("reason", "ollama", key),
            cwd=cwd_str, env=env, can_use_tool=can_use_tool, abort_event=run.cancel_event,
        )
    if runtime in ("codex", "gemini"):
        default_fn = codex_runner.run_codex if runtime == "codex" else gemini_runner.run_gemini
        fn = provider_starters.get(runtime) or default_fn
        wt_root = os.path.realpath(get_config()["worktrees"])
        real_cwd = os.path.realpath(cwd_str)
        in_worktree = real_cwd.startswith(wt_root + os.sep)
        return run_proxied_sandboxed_provider(
            runtime=runtime,
            key=key,
            prompt=prompt,
            model=resolve_model("reason", runtime, key),
            cwd=cwd_str,
            env=env,
            runner_fn=fn,
            abort_event=run.cancel_event,
            read_only=not in_worktree,
        )
    always_tools = _claude_always()
    try:
        sandbox_settings_path = write_sandbox_settings(key)
    except Exception as exc:  # noqa: BLE001
        err_msg = str(exc)

        async def _fail() -> AsyncIterator[dict[str, Any]]:
            yield {
                "type": "result",
                "subtype": "error",
                "is_error": True,
                "result": f"claude sandbox settings unavailable (fail-closed): {err_msg}",
                "total_cost_usd": None,
            }
        return _fail()
    if starter is not None:
        opts_dict: dict[str, Any] = {
            "cwd": cwd_str, "additional_directories": [str(_dir_of(key))],
            "setting_sources": ["user"], "settings": str(sandbox_settings_path),
            "can_use_tool": can_use_tool,
            "env": env, "max_turns": int(caps["turns"]), "max_budget_usd": float(caps["budget"]),
            "cancel_event": run.cancel_event,
        }
        if always_tools:
            opts_dict["allowed_tools"] = always_tools
        return _run_with_temp_settings(sandbox_settings_path, starter(prompt=prompt, options=opts_dict))
    if _sdk_query is None or ClaudeAgentOptions is None:
        sandbox_settings_path.unlink(missing_ok=True)
        raise RuntimeError("claude-agent-sdk is not installed")
    sdk_opts = ClaudeAgentOptions(
        cwd=cwd_str, add_dirs=[str(_dir_of(key))], setting_sources=["user"],
        settings=str(sandbox_settings_path),
        can_use_tool=can_use_tool, env=env, max_turns=int(caps["turns"]),
        max_budget_usd=float(caps["budget"]), allowed_tools=always_tools if always_tools else [],
    )
    return _run_with_temp_settings(sandbox_settings_path, _sdk_query(prompt=prompt, options=sdk_opts))


def stop_ticket(
    key: str,
    processes: Iterable[dict[str, Any]],
    *,
    run: RunRecord | None,
    emit: Callable[..., None],
) -> dict[str, Any]:
    """Write `~/.slipway/<KEY>/STOP`, abort any active run, and SIGTERM headless agent processes."""
    if not is_valid_key(key):
        raise SlipwayError("bad ticket key", code=400)
    d = _dir_of(key)
    d.mkdir(parents=True, exist_ok=True)
    _stop_file(key).write_text(f"stopped in Slipway at {utc_now()}\n", encoding="utf-8")

    _clear_waiting(key)
    if run is not None:
        if run.status == "running":
            run.cancel_event.set()
            if run.task is not None and not run.task.done():
                run.task.cancel()
        elif run.status == "waiting":
            run.pending.clear()
            run.waiting = False
            run.status = "stopped"

    killed = 0
    my_pid = os.getpid()
    for proc in processes:
        if proc.get("key") != key:
            continue
        for pid in [*(proc.get("descendants") or []), proc.get("pid")]:
            if isinstance(pid, int) and pid > 1 and pid != my_pid:
                try:
                    os.kill(pid, signal.SIGTERM)
                    killed += 1
                except OSError:
                    pass

    plural = "s" if killed > 1 else ""
    killed_note = f" ({killed} headless agent{plural} signalled)" if killed else ""
    log_line(key, f"ticket stopped{killed_note}")
    emit("ticket_stopped", key, run, extra={"killed": killed})
    return {"stopped": True, "killed": killed}


async def shutdown_runs(
    runs: dict[str, RunRecord],
    processes: Iterable[dict[str, Any]] = (),
    *,
    grace_seconds: float = SHUTDOWN_GRACE_SECONDS,
) -> dict[str, int]:
    """Abort every running workflow, SIGTERM/SIGKILL headless agents, and release locks."""
    running = [r for r in runs.values() if r.status == "running"]
    keys = {r.key for r in running}
    for run in running:
        run.shutting_down = True
        run.cancel_event.set()
        if run.task is not None and not run.task.done():
            run.task.cancel()

    pids: list[int] = []
    my_pid = os.getpid()
    for proc in processes:
        if proc.get("key") not in keys:
            continue
        for pid in [*(proc.get("descendants") or []), proc.get("pid")]:
            if isinstance(pid, int) and pid > 1 and pid != my_pid:
                try:
                    os.kill(pid, signal.SIGTERM)
                    pids.append(pid)
                except OSError:
                    pass

    for run in running:
        sig_note = f" ({len(pids)} process(es) signalled)" if pids else ""
        log_line(run.key, f"run stopped: Slipway shut down{sig_note}; press Continue when it is back")
        ticket_lock.release(run.key, f"ui:{run.id}")

    if pids and grace_seconds > 0:
        await asyncio.sleep(grace_seconds)
        for pid in pids:
            try:
                os.kill(pid, 0)
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    for run in running:
        if run.task is not None:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await run.task

    return {"runs": len(running), "signalled": len(pids)}


def parse_ticket_processes(ps_output: str) -> list[dict[str, Any]]:
    """Parse `/bin/ps -Ao pid=,ppid=,args=` output into headless ticket process trees.

    Detects BOTH Python CLI invocations (`slipway run-agent`, `slipway review`, `python -m slipway ...`)
    and legacy shell scripts (`run-agent.sh`, `bundled-review.sh`).
    """
    rows: list[dict[str, Any]] = []
    for line in ps_output.splitlines():
        m = _PS_LINE_RE.match(line.strip())
        if m:
            rows.append({"pid": int(m.group(1)), "ppid": int(m.group(2)), "args": m.group(3)})

    kids: dict[int, list[int]] = {}
    for row in rows:
        kids.setdefault(row["ppid"], []).append(row["pid"])

    def _tree(pid: int, seen: set[int] | None = None) -> list[int]:
        visited = set() if seen is None else seen
        out: list[int] = []
        for child in kids.get(pid, []):
            if child in visited:
                continue
            visited.add(child)
            out.append(child)
            out.extend(_tree(child, visited))
        return out

    k_pat = key_src()
    legacy_re = re.compile(rf"(?:run-agent|bundled-review)\.sh\s+\S+\s+({k_pat})\s+\S+")
    cli_re = re.compile(
        rf"(?:\bslipway(?:\.py)?|\bpython3?(?:\.\d+)?\s+-m\s+slipway(?:\.cli\.main)?)\s+"
        rf"(?:run-agent|review)\s+\S+\s+({k_pat})(?:\s|$)"
    )

    matched: list[dict[str, Any]] = []
    for row in rows:
        args = row["args"]
        m_cli = cli_re.search(args)
        m_leg = legacy_re.search(args) if m_cli is None else None
        hit = m_cli or m_leg
        if hit is not None:
            matched.append({"pid": row["pid"], "key": hit.group(1), "descendants": _tree(row["pid"])})
    return matched


async def ticket_processes() -> list[dict[str, Any]]:
    """Inspect active OS processes for any ticket's headless agents and their descendants."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "/bin/ps", "-Ao", "pid=,ppid=,args=",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await proc.communicate()
        if proc.returncode != 0:
            return []
        return parse_ticket_processes(stdout.decode("utf-8", errors="replace"))
    except OSError:
        return []

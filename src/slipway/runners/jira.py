"""Read-only tracker ticket fetcher (GitHub Issues & Jira via Atlassian MCP) with 10-min cache.

- GitHub Issues (`tracker.type == "github"`): executes `gh issue list --assignee @me` directly.
- Jira (`tracker.type == "jira"`): runs a read-only `claude-agent-sdk` query using Anthropic Haiku
  (`models.claude.fast` or `claude-3-5-haiku-latest`) with `tools=[]` and an in-process PreToolUse
  hook that forces the exact JQL query, or falls back to a locked-down Cursor CLI workspace.
- Structures results via `slipway.ai.triage.triage_tickets` (PydanticAI with deterministic fallback).
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

from slipway.ai.triage import triage_tickets
from slipway.config import get_config, resolve_runtime
from slipway.runners.jira_parse import (
    CURSOR_PERMISSIONS,
    TOOL,
    _clean_env,
    _forced_input,
    jql,
    lookup_dir,
    only_the_search,
    parse,
    parse_gh,
    parse_gh_issues,
    parse_jira_lines,
    query_,
    query_description,
)
from slipway.runners.jira_providers import (
    DEFAULT_FAST_CLAUDE_MODEL,
    ClaudeAgentOptions,
    HookMatcher,
    PermissionResultAllow,
    PermissionResultDeny,
    _extract_msg_field,
    _fast_claude_model,
    _is_result_msg,
    _sdk_query,
    claude_lookup,
    cursor_lookup,
    gh_lookup,
)

TTL_SECONDS = 600.0

_runner: Callable[..., AsyncIterator[Any]] | None = None
_runtime_override: Callable[[], str] | None = None
_cursor_bin: str = "agent"
_gh_bin: str = "gh"
_cache: dict[str, Any] | None = None  # {"at": float, "task": asyncio.Task}
_UNSET: Any = object()


def clear_cache() -> None:
    """Invalidate the 10-minute ticket cache."""
    global _cache
    _cache = None


def set_runner(fn: Callable[..., AsyncIterator[Any]] | None) -> None:
    """Inject a custom async iterator runner for Claude Jira lookups (used in tests)."""
    global _runner
    _runner = fn
    clear_cache()


def set_cursor(
    *,
    runtime: Callable[[], str] | None | Any = _UNSET,
    bin_path: str | None | Any = _UNSET,
) -> None:
    """Override runtime detection or Cursor binary path (used in tests). Pass `runtime=None` to reset."""
    global _runtime_override, _cursor_bin
    if runtime is not _UNSET:
        _runtime_override = runtime
    if bin_path is not _UNSET:
        _cursor_bin = bin_path or "agent"
    clear_cache()


def set_gh(bin_path: str) -> None:
    """Override the `gh` binary path (used in tests)."""
    global _gh_bin
    _gh_bin = bin_path
    clear_cache()


async def _gh_lookup(repo: str | None) -> str:
    return await gh_lookup(repo, gh_bin=_gh_bin)


async def _cursor_lookup(proj: str) -> str:
    return await cursor_lookup(proj, cursor_bin=_cursor_bin)


async def _claude_lookup(proj: str) -> str:
    return await claude_lookup(proj, runner=_runner)


async def _fetch_tickets(*, triage_model: Any = None) -> list[dict[str, str]]:
    tracker = get_config()["tracker"]
    if tracker["type"] == "github":
        raw_json = await _gh_lookup(tracker.get("repo"))
        parsed = parse_gh_issues(raw_json)
        triaged = await triage_tickets(parsed, project="GH", model=triage_model)
        return [item.model_dump() for item in triaged.tickets]

    proj = str(tracker.get("project") or "PROJ")
    runtime = _runtime_override() if _runtime_override is not None else resolve_runtime()
    if runtime == "cursor":
        raw_text = await _cursor_lookup(proj)
    elif runtime in ("ollama", "codex", "gemini") and _runner is None:
        raise RuntimeError(
            f"Jira MCP lookup is not available on {runtime}; use GitHub Issues or enter the ticket key directly."
        )
    else:
        raw_text = await _claude_lookup(proj)
    parsed = parse_jira_lines(raw_text, proj=proj)
    if (
        not parsed
        and raw_text.strip()
        and not re.search(r"no (issues|tickets)", raw_text, re.IGNORECASE)
    ):
        raise RuntimeError("could not read the Jira answer")
    if not parsed:
        return []
    triaged = await triage_tickets(raw_text, project=proj, model=triage_model)
    return [item.model_dump() for item in triaged.tickets]


async def my_tickets(
    *,
    refresh: bool = False,
    now: float | None = None,
    triage_model: Any = None,
) -> list[dict[str, str]]:
    """Fetch open tickets assigned to the current user with a 10-minute in-memory cache."""
    global _cache
    ts = now if now is not None else time.time()
    if (
        not refresh
        and _cache is not None
        and (ts - _cache["at"]) < TTL_SECONDS
        and triage_model is None
    ):
        return await _cache["task"]

    task = asyncio.create_task(_fetch_tickets(triage_model=triage_model))
    entry = {"at": ts, "task": task}
    if triage_model is None:
        _cache = entry
    try:
        return await task
    except Exception:
        if _cache is entry:
            _cache = None
        raise


__all__ = [
    "CURSOR_PERMISSIONS",
    "DEFAULT_FAST_CLAUDE_MODEL",
    "TOOL",
    "TTL_SECONDS",
    "_UNSET",
    "ClaudeAgentOptions",
    "HookMatcher",
    "PermissionResultAllow",
    "PermissionResultDeny",
    "_clean_env",
    "_extract_msg_field",
    "_fast_claude_model",
    "_forced_input",
    "_is_result_msg",
    "_sdk_query",
    "clear_cache",
    "jql",
    "lookup_dir",
    "my_tickets",
    "only_the_search",
    "parse",
    "parse_gh",
    "parse_gh_issues",
    "parse_jira_lines",
    "query_",
    "query_description",
    "set_cursor",
    "set_gh",
    "set_runner",
]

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
from typing import Any

from slipway.runners.headless_agent import (
    _CONTINUATION_YES_RE,
    _MODE_FIXES_RE,
    run_headless_agent,
)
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
    _utc_iso,
    _utc_stamp,
)
from slipway.runners.headless_review import (
    VALID_REVIEW_EFFORTS,
    VALID_REVIEW_KINDS,
    run_bundled_review,
)


async def run_headless_agent_async(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Async wrapper around `run_headless_agent` executing in a worker thread."""
    return await asyncio.to_thread(run_headless_agent, *args, **kwargs)


async def run_bundled_review_async(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Async wrapper around `run_bundled_review` executing in a worker thread."""
    return await asyncio.to_thread(run_bundled_review, *args, **kwargs)


__all__ = [
    "VALID_REVIEW_EFFORTS",
    "VALID_REVIEW_KINDS",
    "_CONTINUATION_YES_RE",
    "_MODE_FIXES_RE",
    "HeadlessError",
    "_backup_env_files",
    "_check_kill_switch",
    "_ensure_in_worktrees",
    "_record_env_restored",
    "_restore_env_files",
    "_run_async_provider_headless",
    "_run_claude_json",
    "_run_cursor_stream",
    "_utc_iso",
    "_utc_stamp",
    "run_bundled_review",
    "run_bundled_review_async",
    "run_headless_agent",
    "run_headless_agent_async",
]

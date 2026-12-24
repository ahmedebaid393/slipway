"""Guard hook enforcement, tool authorization, and transcript helpers for Ollama runs."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from slipway.config import home_dir, repo_root, slipway_dir
from slipway.sandbox_exec import APPROVED_ENV_TEMPLATES, HUMAN_ONLY_TICKET_FILES
from slipway.state import utc_now

CanUseToolFn = Callable[[str, dict[str, Any], dict[str, Any]], Awaitable[dict[str, Any]]]


def _fold(path: Path) -> str:
    s = str(path)
    return s.lower() if sys.platform == "darwin" else s


def _is_within(child: Path, parent: Path) -> bool:
    c, p = _fold(child), _fold(parent).rstrip(os.sep)
    return c == p or c.startswith(p + os.sep)


def is_secret_path(path: str | Path) -> bool:
    """True for secret-bearing paths (.env*, .envrc, .npmrc, .ui-token, ~/.ssh, ~/.aws, Keychains)."""
    p = Path(path)
    candidates = [p]
    try:
        resolved = p.resolve(strict=False)
        if resolved != p:
            candidates.append(resolved)
    except OSError:
        pass

    home = home_dir().resolve(strict=False)
    ui_token = (slipway_dir() / ".ui-token").resolve(strict=False)
    secret_dirs = (home / ".ssh", home / ".aws", home / ".config" / "gh", home / "Library" / "Keychains")
    secret_names = {".ui-token", ".npmrc", ".envrc", ".netrc", ".git-credentials"}
    for cand in candidates:
        name = cand.name.lower()
        if _fold(cand) == _fold(ui_token) or name in secret_names:
            return True
        if (name == ".env" or name.startswith(".env.")) and (
            name not in APPROVED_ENV_TEMPLATES or cand.is_symlink()
        ):
            return True
        for sdir in secret_dirs:
            if _is_within(cand, sdir):
                return True
    return False


def is_confined_path(path: str | Path, cwd: Path, key: str, *, write: bool) -> bool:
    """Confine Ollama Python file tools strictly to worktree `cwd` or ticket dir."""
    try:
        resolved = Path(path).resolve(strict=False)
        wt_real = cwd.resolve(strict=False)
        tdir_real = (slipway_dir() / key).resolve(strict=False)
    except OSError:
        return False

    in_wt = _is_within(resolved, wt_real)
    in_tdir = _is_within(resolved, tdir_real)
    if not (in_wt or in_tdir):
        return False
    if not write:
        return True

    if in_wt:
        rel_parts = [part.lower() for part in resolved.relative_to(wt_real).parts]
        return not (rel_parts and rel_parts[0] in (".git", ".github", ".cursor"))

    # Ticket dir writes: block human-only files & transcripts
    rel_parts = [part.lower() for part in resolved.relative_to(tdir_real).parts]
    human_only_low = {h.lower() for h in HUMAN_ONLY_TICKET_FILES}
    return not (rel_parts and rel_parts[0] in human_only_low)


@dataclass
class OllamaDeps:
    key: str
    cwd: Path
    session_id: str
    transcript_path: Path
    can_use_tool: CanUseToolFn | None = None
    env: dict[str, str] = field(default_factory=dict)
    max_file_bytes: int = 200_000
    read_only: bool = False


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
        return "deny", "slipway-guard.py missing (fail-closed)"

    payload = {
        "session_id": deps.session_id,
        "cwd": str(deps.cwd),
        "tool_name": tool_name,
        "tool_input": tool_input,
    }
    py_bin = "/usr/bin/python3" if sys.platform == "darwin" else sys.executable
    try:
        res = subprocess.run(
            [py_bin, "-I", str(guard_script)],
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

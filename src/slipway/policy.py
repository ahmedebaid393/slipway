"""Security guard and macOS sandbox policy status inspector for the Slipway console.

Inspects:
- ~/.slipway/STOP (global emergency brake)
- skills/slipway/settings/worktree-sandbox.json (rendered with ~/.claude/slipway.json hosts/paths)
- ~/.claude/slipway.json (configured gateway/tracker hosts)
- ~/.slipway/guard.log (recent deny/ask audit events)
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from slipway.config import render_sandbox_settings, sandbox_template_path, slipway_dir

_MAX_GUARD_LOG_BYTES = 400_000
_RECENT_GUARD_LIMIT = 20


def _read_guard_entries(log_path: Path) -> list[dict[str, Any]]:
    if not log_path.is_file():
        return []
    try:
        size = log_path.stat().st_size
        read_len = min(size, _MAX_GUARD_LOG_BYTES)
        with log_path.open("rb") as f:
            if size > read_len:
                f.seek(size - read_len)
            raw = f.read(read_len).decode("utf-8", errors="replace")
    except OSError:
        return []

    entries: list[dict[str, Any]] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            entries.append(obj)
    return entries


def get_policy_status(*, template_path: Path | None = None) -> dict[str, Any]:
    """Return current sandbox posture, protected paths, allowlisted domains, and guard summary."""
    sdir = slipway_dir()
    stop_path = Path(os.environ.get("SLIPWAY_GUARD_STOP_FILE") or (sdir / "STOP"))
    guard_log_path = Path(os.environ.get("SLIPWAY_GUARD_LOG") or (sdir / "guard.log"))

    tpl_file = template_path or sandbox_template_path()
    try:
        rendered = render_sandbox_settings(key="<KEY>", template_path=tpl_file)
    except (OSError, ValueError):
        rendered = {}

    sandbox = rendered.get("sandbox") if isinstance(rendered.get("sandbox"), dict) else {}
    network = sandbox.get("network") if isinstance(sandbox.get("network"), dict) else {}
    filesystem = sandbox.get("filesystem") if isinstance(sandbox.get("filesystem"), dict) else {}
    permissions = rendered.get("permissions") if isinstance(rendered.get("permissions"), dict) else {}

    allowed_domains = [
        str(d) for d in (network.get("allowedDomains") or []) if isinstance(d, str) and d
    ]

    protected_paths: list[str] = []
    for key in ("denyWrite", "denyRead"):
        vals = filesystem.get(key)
        if isinstance(vals, list):
            for item in vals:
                if isinstance(item, str) and item and item not in protected_paths:
                    protected_paths.append(item)
    perm_deny = permissions.get("deny")
    if isinstance(perm_deny, list):
        for item in perm_deny:
            if isinstance(item, str) and item and item not in protected_paths:
                protected_paths.append(item)

    entries = _read_guard_entries(guard_log_path)
    denied = sum(1 for e in entries if e.get("decision") == "deny")
    asked = sum(1 for e in entries if e.get("decision") == "ask")
    recent = [
        {
            "ts": e.get("ts"),
            "decision": e.get("decision"),
            "reason": e.get("reason"),
            "tool": e.get("tool"),
            "input": e.get("input"),
            "cwd": e.get("cwd"),
        }
        for e in entries[-_RECENT_GUARD_LIMIT:]
    ]

    return {
        "globalStop": stop_path.exists(),
        "sandboxEnabled": bool(sandbox.get("enabled", False)),
        "failClosed": bool(sandbox.get("failIfUnavailable", False)),
        "allowUnsandboxed": bool(sandbox.get("allowUnsandboxedCommands", False)),
        "allowedDomains": allowed_domains,
        "protectedPaths": protected_paths,
        "guardSummary": {
            "total": len(entries),
            "denied": denied,
            "asked": asked,
            "recent": recent,
        },
    }

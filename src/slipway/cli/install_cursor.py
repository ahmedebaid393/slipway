"""Cursor hook merging and Jira MCP configuration for `slipway install`."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

from slipway.cli.install_settings import _backup_copy, _read_json, _write_json_atomic


def merge_cursor_hooks(
    cursor_hooks_path: Path,
    template_path: Path,
    backup_root: Path,
    home: Path,
) -> tuple[list[str], bool]:
    """Merge Slipway's Cursor hook entries into ~/.cursor/hooks.json (idempotent, fail-closed)."""
    cursor_hooks_path.parent.mkdir(parents=True, exist_ok=True)
    cur = _read_json(cursor_hooks_path, {"version": 1, "hooks": {}})
    if not isinstance(cur, dict):
        cur = {"version": 1, "hooks": {}}
    tpl = _read_json(template_path, {"hooks": {}})
    tpl_hooks = tpl.get("hooks") if isinstance(tpl, dict) else {}

    home_str = str(home)
    added_cmds: list[str] = []
    nxt = json.loads(json.dumps(cur))
    nxt.setdefault("version", 1)
    nxt_hooks = dict(nxt.get("hooks") or {})

    if isinstance(tpl_hooks, dict):
        for event_name, entries in tpl_hooks.items():
            if not isinstance(entries, list):
                continue
            existing = list(nxt_hooks.get(event_name) or [])
            by_cmd = {
                item.get("command"): idx
                for idx, item in enumerate(existing)
                if isinstance(item, dict) and isinstance(item.get("command"), str)
            }
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                expanded = dict(entry)
                cmd = str(expanded.get("command", ""))
                if "~/" in cmd:
                    cmd = re.sub(r"(^|\s)~/", lambda m: f"{m.group(1)}{home_str}/", cmd)
                    expanded["command"] = cmd
                if not cmd:
                    continue
                added_cmds.append(cmd)
                if cmd not in by_cmd:
                    existing.append(expanded)
                    by_cmd[cmd] = len(existing) - 1
                elif expanded.get("failClosed") is True:
                    cur_entry = dict(existing[by_cmd[cmd]])
                    if cur_entry.get("failClosed") is not True:
                        cur_entry["failClosed"] = True
                        existing[by_cmd[cmd]] = cur_entry
            nxt_hooks[event_name] = existing

    nxt["hooks"] = nxt_hooks
    changed = nxt != cur
    if changed:
        if cursor_hooks_path.exists():
            _backup_copy(cursor_hooks_path, backup_root, home)
        _write_json_atomic(cursor_hooks_path, nxt)
    return added_cmds, changed


def configure_cursor_jira(cursor_dir: Path, tracker_type: str) -> tuple[bool, bool, bool]:
    """Add Atlassian MCP and allow rule for Cursor CLI when using Jira.

    Returns (cursor_mcp_added, cursor_allow_added, changed).
    """
    cursor_mcp = False
    cursor_allow = False
    changed = False
    if not (shutil.which("agent") and tracker_type == "jira"):
        return cursor_mcp, cursor_allow, changed

    cursor_dir.mkdir(parents=True, exist_ok=True)
    mcp_file = cursor_dir / "mcp.json"
    mcp_data: Any = _read_json(mcp_file, {})
    if not isinstance(mcp_data, dict):
        mcp_data = {}
    if not ((mcp_data.get("mcpServers") or {}).get("atlassian")):
        cursor_mcp = True
        mcp_data.setdefault("mcpServers", {})["atlassian"] = {
            "url": "https://mcp.atlassian.com/v2/mcp"
        }
        _write_json_atomic(mcp_file, mcp_data)
        changed = True

    cli_cfg_file = cursor_dir / "cli-config.json"
    cli_data: Any = _read_json(cli_cfg_file, {})
    if not isinstance(cli_data, dict):
        cli_data = {}
    perms = cli_data.setdefault("permissions", {})
    allow_list = list(perms.get("allow") or [])
    if "Mcp(atlassian:*)" not in allow_list:
        cursor_allow = True
        allow_list.append("Mcp(atlassian:*)")
        perms["allow"] = sorted(set(allow_list))
        perms.setdefault("deny", [])
        cli_data.setdefault("version", 1)
        _write_json_atomic(cli_cfg_file, cli_data)
        changed = True

    return cursor_mcp, cursor_allow, changed

"""Normalize Cursor PreToolUse payloads into Claude Code tool names and inputs."""
from __future__ import annotations

import json
from typing import Any

CURSOR_TOOLS = {"Shell": "Bash", "StrReplace": "Edit", "EditNotebook": "NotebookEdit", "Delete": "Write"}


def from_cursor(data: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    """A Cursor payload as (tool, tool_input, cwd) in Claude Code's terms. Cursor leaves cwd empty and names the
    workspace in workspace_roots; MCP tools come as MCP:<name>, with their input sometimes as a JSON string."""
    tool = data.get("tool_name", "")
    tin = data.get("tool_input") or {}
    if isinstance(tin, str):
        try:
            tin = json.loads(tin)
        except ValueError:
            tin = {"raw": tin}
    tin = dict(tin) if isinstance(tin, dict) else {"raw": str(tin)}
    if tool.startswith("MCP:"):
        tool = "mcp__cursor__" + tool[4:]
    tool = CURSOR_TOOLS.get(tool, tool)
    if tool in ("Edit", "Write", "Read") and not tin.get("file_path"):
        tin["file_path"] = tin.get("filePath") or tin.get("path") or tin.get("target_file") or ""
    if tool == "NotebookEdit" and not tin.get("notebook_path"):
        tin["notebook_path"] = tin.get("target_notebook") or ""
    if tool in ("Grep", "Glob"):
        tin.setdefault("path", tin.get("target_directory"))
        tin.setdefault("glob", tin.get("glob_pattern"))
    roots = data.get("workspace_roots") or []
    cwd = tin.get("cwd") or tin.get("working_directory") or data.get("cwd") or (roots[0] if roots else "")
    return tool, tin, cwd

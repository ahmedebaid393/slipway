"""Claude Code chat adapter reading ~/.claude/projects/<slug>/<id>.jsonl via transcript.py."""

from __future__ import annotations

import datetime
import os
import re
from pathlib import Path
from typing import Any

from slipway.config import home_dir
from slipway.transcript import read_transcript

_AGENT_TASK_RE = re.compile(r"^#\s*\w+\s+task", re.IGNORECASE)


def _projects_root() -> Path:
    return home_dir() / ".claude" / "projects"


def _first_line(s: Any) -> str:
    for line in str(s or "").split("\n"):
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


def _iso_from_ms(ms: float) -> str:
    return (
        datetime.datetime.fromtimestamp(ms / 1000.0, tz=datetime.UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def list_chats(*, worktrees: str | None = None) -> list[dict[str, Any]]:
    """List Claude Code chat sessions across ~/.claude/projects."""
    root = _projects_root()
    out: list[dict[str, Any]] = []
    try:
        dirs = os.listdir(root)
    except OSError:
        return out

    for slug_dir in dirs:
        full_dir = root / slug_dir
        try:
            files = [f for f in os.listdir(full_dir) if f.endswith(".jsonl")]
        except OSError:
            continue
        for fname in files:
            fpath = full_dir / fname
            t = read_transcript(fpath)
            if not t or not t.get("sessionId"):
                continue
            said = sum(1 for e in t["events"] if e.get("kind") in ("prompt", "say"))
            if not said:
                continue
            cwd = t.get("cwd") or None
            prompt = t.get("prompt") or ""
            is_agent_run = bool(worktrees and cwd and cwd.startswith(f"{worktrees}/")) or bool(
                _AGENT_TASK_RE.match(prompt)
            )
            first_ln = _first_line(prompt)
            session_id = str(t["sessionId"])
            out.append(
                {
                    "source": "claude",
                    "id": session_id,
                    "file": str(fpath),
                    "title": t.get("title") or first_ln[:120] or "Untitled chat",
                    "preview": first_ln[:240],
                    "cwd": cwd,
                    "startedAt": t.get("firstTs"),
                    "updatedAt": t.get("lastTs") or _iso_from_ms(float(t.get("mtimeMs") or 0)),
                    "messages": said,
                    "model": t.get("model"),
                    "agentRun": is_agent_run,
                    "continue": {"cmd": f"claude --resume {session_id}", "cwd": cwd} if cwd else None,
                }
            )
    return out


def get_messages(item: dict[str, Any]) -> list[dict[str, Any]]:
    """Read chat messages and tool invocations for a single Claude session."""
    fpath = item.get("file")
    if not fpath:
        return []
    t = read_transcript(fpath)
    if not t:
        return []
    msgs: list[dict[str, Any]] = []
    for e in t["events"]:
        kind = e.get("kind")
        if kind == "tool":
            res = e.get("result") if isinstance(e.get("result"), dict) else None
            msgs.append(
                {
                    "role": "tool",
                    "verb": e.get("verb"),
                    "text": e.get("summary") or e.get("name") or "",
                    "detail": e.get("detail") or "",
                    "err": bool(res and res.get("isError")),
                    "at": e.get("ts"),
                }
            )
        elif kind in ("prompt", "say"):
            msgs.append(
                {
                    "role": "you" if kind == "prompt" else "agent",
                    "text": e.get("text") or "",
                    "at": e.get("ts"),
                }
            )
    return msgs

"""Cursor IDE chat adapter reading globalStorage/state.vscdb via stdlib sqlite3 (read-only URI).

Opens the SQLite database strictly in `mode=ro&immutable=1` mode so Cursor's live IDE
database is never locked, written to, or touched with WAL/SHM sidecars.
"""

from __future__ import annotations

import datetime
import json
import re
import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import quote

from slipway.config import home_dir

_UUID_RE = re.compile(r"^[0-9a-f-]{36}$")


def db_path() -> Path:
    return (
        home_dir()
        / "Library"
        / "Application Support"
        / "Cursor"
        / "User"
        / "globalStorage"
        / "state.vscdb"
    )


def _open_readonly(path: Path) -> sqlite3.Connection:
    uri = f"file:{quote(str(path))}?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def _iso_from_ms(val: Any) -> str | None:
    try:
        ms = float(val)
    except (TypeError, ValueError):
        return None
    if ms <= 0:
        return None
    try:
        return (
            datetime.datetime.fromtimestamp(ms / 1000.0, tz=datetime.UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )
    except (OSError, OverflowError, ValueError):
        return None


def list_chats(*, worktrees: str | None = None) -> list[dict[str, Any]]:
    """List Cursor IDE composer chats from state.vscdb."""
    del worktrees
    path = db_path()
    if not path.is_file():
        return []
    conn = _open_readonly(path)
    try:
        rows = conn.execute(
            """
            SELECT
                substr(key, 14) AS id,
                json_extract(value, '$.name') AS name,
                json_extract(value, '$.createdAt') AS created,
                json_extract(value, '$.lastUpdatedAt') AS updated,
                json_extract(value, '$.workspaceIdentifier.uri.fsPath') AS folder,
                json_array_length(value, '$.fullConversationHeadersOnly') AS n,
                json_extract(value, '$.unifiedMode') AS mode
            FROM cursorDiskKV
            WHERE key LIKE 'composerData:%'
              AND json_array_length(value, '$.fullConversationHeadersOnly') > 0
            """
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            created = _iso_from_ms(r["created"])
            updated = _iso_from_ms(r["updated"]) or created
            folder = r["folder"] or None
            out.append(
                {
                    "source": "cursor-ide",
                    "id": str(r["id"]),
                    "title": r["name"] or "Untitled chat",
                    "preview": "",
                    "cwd": folder,
                    "startedAt": created,
                    "updatedAt": updated,
                    "messages": int(r["n"] or 0),
                    "mode": r["mode"] or None,
                    "continue": None,
                    "open": {"folder": folder},
                }
            )
        return out
    finally:
        conn.close()


def get_messages(item: dict[str, Any]) -> list[dict[str, Any]]:
    """Read messages for one Cursor IDE composer chat from state.vscdb."""
    chat_id = str(item.get("id") or "")
    if not _UUID_RE.fullmatch(chat_id):
        return []
    path = db_path()
    if not path.is_file():
        return []
    conn = _open_readonly(path)
    try:
        rows = conn.execute(
            "SELECT value FROM cursorDiskKV WHERE key >= ? AND key < ?",
            (f"bubbleId:{chat_id}:", f"bubbleId:{chat_id};"),
        ).fetchall()
        msgs: list[dict[str, Any]] = []
        for r in rows:
            try:
                bubble = json.loads(r["value"])
            except (TypeError, ValueError):
                continue
            if not isinstance(bubble, dict):
                continue
            btype = bubble.get("type")
            text = str(bubble.get("text") or "")
            if btype in (1, 2) and text.strip():
                msgs.append(
                    {
                        "role": "you" if btype == 1 else "agent",
                        "text": text,
                        "at": bubble.get("createdAt") or None,
                    }
                )
        msgs.sort(key=lambda m: str(m.get("at") or ""))
        return msgs
    finally:
        conn.close()

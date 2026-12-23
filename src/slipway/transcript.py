"""Incremental, read-only reader for Claude Code (.jsonl) and Cursor (.ndjson) transcripts.

Each call reads only bytes appended since the previous call and translates raw records into
plain-language timeline events, token usage rows, and active timestamps.
"""

from __future__ import annotations

import codecs
import json
from pathlib import Path
from typing import Any

from slipway.transcript_describe import (
    CURSOR_TOOLS,
    _cursor_result,
    _cursor_tool,
    _edit_diff,
    _from_cursor,
    _rel,
    _trunc,
    describe,
)
from slipway.transcript_parse import (
    _CMD_TAG_RE,
    _INTERRUPTED_RE,
    _META_TAG_RE,
    _SKILL_NAME_RE,
    _SLASH_SKILL_RE,
    _ingest,
    _ingest_assistant,
    _ingest_user,
    _new_state,
    _parse_ts_ms,
    _push,
    _text_of,
    _user_text,
)

__all__ = [
    "CURSOR_TOOLS",
    "MAX_EVENTS",
    "_CMD_TAG_RE",
    "_INTERRUPTED_RE",
    "_META_TAG_RE",
    "_SKILL_NAME_RE",
    "_SLASH_SKILL_RE",
    "_cache",
    "_cursor_result",
    "_cursor_tool",
    "_edit_diff",
    "_from_cursor",
    "_ingest",
    "_ingest_assistant",
    "_ingest_user",
    "_new_state",
    "_parse_ts_ms",
    "_push",
    "_rel",
    "_text_of",
    "_trunc",
    "_user_text",
    "clear_cache",
    "describe",
    "readTranscript",
    "read_transcript",
]

MAX_EVENTS = 3000
_cache: dict[str, dict[str, Any]] = {}


def clear_cache() -> None:
    """Reset the in-memory incremental transcript cache (primarily for tests)."""
    _cache.clear()


def read_transcript(file_path: str | Path) -> dict[str, Any] | None:
    """Incrementally read and parse a Claude JSONL or Cursor NDJSON transcript file."""
    p = Path(file_path)
    path_str = str(p)
    try:
        st = p.stat()
    except OSError:
        return None

    entry = _cache.get(path_str)
    if entry is None or st.st_size < entry["offset"]:
        entry = {
            "offset": 0,
            "decoder": codecs.getincrementaldecoder("utf-8")(errors="replace"),
            "rest": "",
            "t": _new_state(path_str),
        }
        _cache[path_str] = entry

    if st.st_size > entry["offset"]:
        to_read = st.st_size - entry["offset"]
        with p.open("rb") as f:
            f.seek(entry["offset"])
            chunk = f.read(to_read)
        entry["offset"] += len(chunk)
        text = entry["rest"] + entry["decoder"].decode(chunk, final=False)
        lines = text.split("\n")
        entry["rest"] = lines.pop()
        is_cursor = path_str.endswith(".ndjson")
        t = entry["t"]
        for line in lines:
            if not line:
                continue
            try:
                raw = json.loads(line)
            except ValueError:
                continue
            if not isinstance(raw, dict):
                continue
            try:
                records = _from_cursor(t, raw) if is_cursor else [raw]
                for rec in records:
                    _ingest(t, rec)
            except (KeyError, TypeError, ValueError, AttributeError):
                # One malformed record never breaks the transcript view
                continue
        if len(t["events"]) > MAX_EVENTS:
            del t["events"][: len(t["events"]) - MAX_EVENTS]

    entry["t"]["mtimeMs"] = st.st_mtime * 1000.0
    return entry["t"]


# Alias matching legacy JS export
readTranscript = read_transcript

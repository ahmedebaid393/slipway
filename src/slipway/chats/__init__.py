"""Chat history index and read-only adapters for Claude Code and Cursor IDE."""

from __future__ import annotations

from slipway.chats.index import (
    allowlist,
    chat,
    detected,
    list_all,
    refresh,
    reset_cache,
    sources,
)
from slipway.chats.setup import setup_chats

__all__ = [
    "allowlist",
    "chat",
    "detected",
    "list_all",
    "refresh",
    "reset_cache",
    "setup_chats",
    "sources",
]

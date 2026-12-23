"""macOS desktop notification helpers for attention items needing user action.

The first pass takes stock without firing notifications (prevents replay on restart).
Each item notifies once until it clears and reappears.
"""

from __future__ import annotations

import subprocess
from typing import Any

from slipway import APP_NAME

LEVELS = frozenset({"you", "blocked"})
MAX_PER_PASS = 3


def items_needing_you(tickets: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Extract all 'you' and 'blocked' attention items across tickets."""
    out: list[dict[str, str]] = []
    for ticket in tickets:
        key = str(ticket.get("key", ""))
        for item in ticket.get("attention") or []:
            if item.get("level") in LEVELS:
                title = str(item.get("title", ""))
                out.append({"key": key, "title": title, "id": f"{key}|{title}"})
    return out


def diff_notifications(
    prev: set[str] | None, tickets: list[dict[str, Any]]
) -> dict[str, Any]:
    """Compare current attention items against previous set; return {'ids': set, 'fresh': list}."""
    items = items_needing_you(tickets)
    ids = {i["id"] for i in items}
    if prev is None:
        return {"ids": ids, "fresh": []}
    return {"ids": ids, "fresh": [i for i in items if i["id"] not in prev]}


def format_lines(fresh: list[dict[str, str]]) -> list[dict[str, str]]:
    """Build at most MAX_PER_PASS notification payloads plus an overflow summary."""
    out = [
        {"title": f"{APP_NAME} · {item['key']}", "text": item["title"]}
        for item in fresh[:MAX_PER_PASS]
    ]
    if len(fresh) > MAX_PER_PASS:
        extra = len(fresh) - MAX_PER_PASS
        out.append({"title": APP_NAME, "text": f"and {extra} more things need you"})
    return out


def show(title: str, text: str) -> None:
    """Display a macOS notification passing text strictly as argv (never interpolated)."""
    try:
        subprocess.run(
            [
                "/usr/bin/osascript",
                "-e",
                "on run argv",
                "-e",
                'display notification (item 2 of argv) with title (item 1 of argv) sound name "Glass"',
                "-e",
                "end run",
                str(title)[:80],
                str(text)[:180],
            ],
            capture_output=True,
            timeout=5,
            check=False,
            shell=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass


# Aliases matching legacy JS exports
itemsNeedingYou = items_needing_you
diff = diff_notifications
lines = format_lines

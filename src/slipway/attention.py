"""Pure attention-triage engine converting ticket state into prioritized action items and headlines.

Zero I/O: operates strictly on the ticket dict assembled by the collector.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from slipway import APP_NAME
from slipway.attention_control import (
    GATE_NAME,
    PENDING_TOOL_MS,
    _agent_items,
    _control_items,
    _parse_iso_ms,
    _review_items,
)
from slipway.attention_headline import STAGE_SENTENCE, headline
from slipway.attention_pr import _pr_items

__all__ = [
    "GATE_NAME",
    "LEVEL_ORDER",
    "PENDING_TOOL_MS",
    "RECENT_GUARD_MS",
    "STAGE_SENTENCE",
    "_LEVEL_INDEX",
    "_agent_items",
    "_control_items",
    "_parse_iso_ms",
    "_pr_items",
    "_review_items",
    "headline",
    "ticketAttention",
    "ticket_attention",
]

LEVEL_ORDER: tuple[str, ...] = ("blocked", "you", "warn", "others", "done")
_LEVEL_INDEX = {lvl: idx for idx, lvl in enumerate(LEVEL_ORDER)}
RECENT_GUARD_MS = 24 * 3600 * 1000


def ticket_attention(
    t: dict[str, Any],
    *,
    stop: bool = False,
    now_ms: float | None = None,
) -> list[dict[str, Any]]:
    """Build sorted attention items for a single ticket."""
    now = now_ms if now_ms is not None else time.time() * 1000.0
    items: list[dict[str, Any]] = list(_control_items(t))

    if stop:
        items.append(
            {
                "level": "blocked",
                "title": "The emergency brake is on: every agent on this machine is stopped",
                "command": "rm ~/.slipway/STOP",
                "hint": f"Remove the file in a terminal to continue. {APP_NAME} has no button for it on purpose.",
            }
        )

    if t.get("finished") and t.get("sandbox"):
        items.append(
            {
                "level": "done",
                "title": "Sandbox finished: it ended after gate 2, before any worktree, commit or tracker step",
                "hint": "To try again: dashboard/test/make-sandbox.sh <n> builds a fresh one.",
            }
        )
    elif t.get("blocked"):
        blk = t["blocked"]
        if isinstance(blk, str):
            b_str = blk
        elif isinstance(blk, dict):
            stage_prefix = ""
            if blk.get("stage"):
                repo_part = f" ({blk['repo']})" if blk.get("repo") else ""
                stage_prefix = f"{blk['stage']}{repo_part}: "
            b_str = f"{stage_prefix}{blk.get('reason') or json.dumps(blk)}"
        else:
            b_str = str(blk)

        if t.get("sandbox"):
            hint = "Sandbox ticket."
        elif re.search(r"round limit:", b_str):
            hint = (
                "The agents used up their rounds for this kind of fix (3 each). "
                "Press Allow one more round & continue to go on, or revisit the plan: "
                "the same problem again usually means the design is wrong."
            )
        else:
            hint = "Fix the cause, then press Unblock & continue."

        b_item: dict[str, Any] = {
            "level": "blocked",
            "title": f"Blocked: {b_str}",
            "command": f"/slipway {t['key']} status",
            "hint": hint,
        }
        if not t.get("sandbox"):
            b_item["control"] = "unblock"
        items.append(b_item)

    items.extend(_agent_items(t, now))
    running = any(isinstance(a, dict) and a.get("status") == "running" for a in (t.get("agents") or []))
    via_ui_items, handles = _review_items(t)
    items.extend(via_ui_items)

    gates = t.get("gates") if isinstance(t.get("gates"), dict) else {}
    if not running and not handles.get("ticket") and t.get("stage") == "refine" and not gates.get("ticket"):
        items.append(
            {
                "level": "you",
                "title": "The intent is waiting for your approval (gate 1)",
                "command": f"/slipway {t['key']}",
                "run": "",
                "hint": "Continue asks for it on the Review page.",
            }
        )
    if not running and not handles.get("plan") and t.get("stage") == "plan" and not gates.get("plan"):
        items.append(
            {
                "level": "you",
                "title": "The plan is waiting for your approval (gate 2)",
                "command": f"/slipway {t['key']}",
                "run": "",
                "hint": "Continue asks for it on the Review page.",
            }
        )

    items.extend(_pr_items(t))

    denied = []
    for g in t.get("guard") or []:
        if not isinstance(g, dict) or g.get("decision") != "deny":
            continue
        g_ts = _parse_iso_ms(g.get("ts"))
        if g_ts is not None and (now - g_ts) < RECENT_GUARD_MS:
            denied.append(g)
    if denied:
        items.append(
            {
                "level": "warn",
                "title": f"The guard blocked {len(denied)} action{'s' if len(denied) > 1 else ''} in the last 24 h",
                "detail": denied[-1].get("reason"),
                "at": denied[-1].get("ts"),
            }
        )

    work = t.get("work") if isinstance(t.get("work"), dict) else {}
    for repo, w in work.items():
        if not isinstance(w, dict):
            continue
        uncommitted = (w.get("git") or {}).get("uncommitted") if isinstance(w.get("git"), dict) else None
        if uncommitted and not running:
            n = len(uncommitted)
            files_preview = ", ".join(str(f.get("file") or "") for f in uncommitted[:5] if isinstance(f, dict))
            items.append(
                {
                    "level": "warn",
                    "title": f"{n} uncommitted file{'s' if n > 1 else ''} in the {repo} worktree and no agent is running",
                    "detail": files_preview,
                }
            )

    items.sort(key=lambda x: _LEVEL_INDEX.get(str(x.get("level")), len(LEVEL_ORDER)))
    return items


# Alias matching legacy JS export
ticketAttention = ticket_attention

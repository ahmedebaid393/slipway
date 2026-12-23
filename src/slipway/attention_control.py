"""Agent, human-review gate, and UI control attention item builders."""

from __future__ import annotations

import datetime
from typing import Any

from slipway import APP_NAME
from slipway.providers import provider_label

PENDING_TOOL_MS = 120 * 1000

GATE_NAME: dict[str, tuple[str, str]] = {
    "ticket": ("Gate 1", "intent"),
    "plan": ("Gate 2", "plan"),
}


def _parse_iso_ms(ts: Any) -> float | None:
    if not isinstance(ts, str) or not ts:
        return None
    try:
        return datetime.datetime.fromisoformat(ts).timestamp() * 1000.0
    except ValueError:
        return None


def _agent_items(t: dict[str, Any], now_ms: float) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    ctrl = t.get("control") if isinstance(t.get("control"), dict) else {}
    run_obj = ctrl.get("run") if isinstance(ctrl.get("run"), dict) else {}
    ui_session = run_obj.get("sessionId")

    agents = t.get("agents") or []
    for a in agents:
        if not isinstance(a, dict):
            continue
        if a.get("runtime") == "cursor":
            continue
        if ui_session and a.get("sessionId") == ui_session:
            continue
        waiting = a.get("waiting") if isinstance(a.get("waiting"), dict) else None
        if not waiting:
            continue
        w_kind = waiting.get("kind")
        if w_kind == "question":
            items.append(
                {
                    "level": "you",
                    "title": f"Claude is asking you: {waiting.get('text')}",
                    "detail": "Answer it in Claude Code.",
                    "agentId": a.get("id"),
                    "at": waiting.get("since"),
                }
            )
        elif w_kind == "plan":
            items.append(
                {
                    "level": "you",
                    "title": "Claude is waiting for you to approve a plan",
                    "detail": "Answer it in Claude Code.",
                    "agentId": a.get("id"),
                    "at": waiting.get("since"),
                }
            )
        elif w_kind == "tool" and a.get("kind") == "coordinator":
            since_ms = _parse_iso_ms(waiting.get("since"))
            if since_ms is not None and (now_ms - since_ms) > PENDING_TOOL_MS:
                mins = round((now_ms - since_ms) / 60_000)
                items.append(
                    {
                        "level": "warn",
                        "title": f"The coordinator has waited {mins} min on: {waiting.get('text')}",
                        "detail": "Either a long command, or a permission prompt waiting for you in Claude Code.",
                        "agentId": a.get("id"),
                        "at": waiting.get("since"),
                    }
                )

    latest: dict[str, dict[str, Any]] = {}
    for a in agents:
        if not isinstance(a, dict) or a.get("kind") != "headless":
            continue
        role = str(a.get("role") or "")
        if role not in latest or str(a.get("startedAt") or "") > str(latest[role].get("startedAt") or ""):
            latest[role] = a

    for a in latest.values():
        status = a.get("status")
        if status == "failed":
            res_text = str((a.get("result") or {}).get("text") or "")
            items.append(
                {
                    "level": "warn",
                    "title": f"The last {a.get('role')} run failed",
                    "detail": res_text.split("\n", 1)[0][:200],
                    "agentId": a.get("id"),
                    "at": a.get("lastAt"),
                    "command": f"/slipway {t['key']}",
                    "run": "",
                }
            )
        elif status == "stopped" and t.get("stage") not in ("in-review", "merged"):
            items.append(
                {
                    "level": "warn",
                    "title": f"The last {a.get('role')} run stopped without a result",
                    "detail": "It may have been interrupted (kill switch, closed session, crash).",
                    "agentId": a.get("id"),
                    "at": a.get("lastAt"),
                    "command": f"/slipway {t['key']}",
                    "run": "",
                }
            )
    return items


def _review_items(t: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, bool]]:
    items: list[dict[str, Any]] = []
    handles: dict[str, bool] = {}
    review_obj = t.get("review")
    if not isinstance(review_obj, dict):
        return items, handles

    gates = review_obj.get("gates") if isinstance(review_obj.get("gates"), dict) else {}
    all_docs = review_obj.get("docs") or []
    open_map = review_obj.get("open") if isinstance(review_obj.get("open"), dict) else {}
    ctrl = t.get("control") if isinstance(t.get("control"), dict) else None
    run_status = (ctrl.get("run") or {}).get("status") if ctrl and isinstance(ctrl.get("run"), dict) else None

    for gate, g in gates.items():
        if not isinstance(g, dict):
            continue
        label, name = GATE_NAME.get(gate, (gate, gate))
        docs = [d for d in all_docs if isinstance(d, dict) and d.get("gate") == gate]
        if not docs:
            continue
        open_n = sum(int(open_map.get(d["doc"], 0)) for d in docs)
        review_ref = {"doc": docs[0]["doc"]}
        if g.get("waiting"):
            handles[gate] = True
            doc_labels = " + ".join(str(d.get("label")) for d in docs)
            suffix = f" · {open_n} open comment{'s' if open_n > 1 else ''}" if open_n else ""
            items.append(
                {
                    "level": "you",
                    "title": f"The {name} is ready for your review ({label})",
                    "detail": f"{doc_labels}{suffix}",
                    "review": review_ref,
                    "at": g.get("pendingAt"),
                }
            )
        elif g.get("decidedSinceWaiting") and run_status == "running":
            handles[gate] = True
            items.append(
                {
                    "level": "others",
                    "title": f"Continuing: the workflow is applying your {label} decision",
                    "review": review_ref,
                    "at": (g.get("decision") or {}).get("at"),
                }
            )
        elif g.get("decidedSinceWaiting") and ctrl is not None:
            handles[gate] = True
            items.append(
                {
                    "level": "you",
                    "title": f"Your {label} decision is recorded, but the workflow didn't continue",
                    "hint": (
                        "The ticket is stopped: press Resume."
                        if ctrl.get("stopped")
                        else "Press Continue on the ticket page."
                    ),
                    "review": review_ref,
                    "control": "continue",
                    "at": (g.get("decision") or {}).get("at"),
                }
            )
        elif g.get("decidedSinceWaiting"):
            handles[gate] = True
            dec = (g.get("decision") or {}).get("decision")
            if dec == "approve":
                title = f"{label} approved: continue the workflow so it moves on"
            elif dec == "changes":
                title = f"Changes requested on the {name}: continue the workflow so the agent revises it"
            else:
                title = f"You stopped the ticket at {label}: continue once so the workflow records it"
            items.append(
                {
                    "level": "you",
                    "title": title,
                    "command": f"/slipway {t['key']}",
                    "run": "",
                    "hint": "Press Continue (or run it in Claude Code).",
                    "review": review_ref,
                    "at": (g.get("decision") or {}).get("at"),
                }
            )
    return items, handles


def _control_items(t: dict[str, Any]) -> list[dict[str, Any]]:
    ctrl = t.get("control")
    if not isinstance(ctrl, dict):
        return []
    items: list[dict[str, Any]] = []
    if ctrl.get("stopped"):
        items.append(
            {
                "level": "blocked",
                "title": f"Stopped in {APP_NAME}",
                "hint": "Its agents are denied every action. Press Resume on the ticket page to continue.",
                "control": "resume",
            }
        )
    run_obj = ctrl.get("run") if isinstance(ctrl.get("run"), dict) else None
    who = provider_label(run_obj.get("runtime") if run_obj else "claude")
    for p in (run_obj.get("pending") or []) if run_obj else []:
        if not isinstance(p, dict):
            continue
        pkind = p.get("kind")
        if pkind == "question":
            q_text = " · ".join(str(q.get("question") or "") for q in (p.get("questions") or []) if isinstance(q, dict))
            title = f"{who} is asking you: {q_text}"
        elif pkind == "plan":
            title = f"{who} wants your OK on a plan before going on"
        else:
            title = f"{who} asks to run: {p.get('verb') or ''} {p.get('summary') or ''}".strip()
        items.append({"level": "you", "pending": p, "at": p.get("at"), "title": title})

    if run_obj and run_obj.get("status") == "failed":
        detail = run_obj.get("error") or (str(run_obj.get("result") or "").split("\n", 1)[0] or None)
        items.append(
            {
                "level": "warn",
                "title": f"The last {APP_NAME} run failed",
                "detail": detail,
                "control": "continue",
                "at": run_obj.get("endedAt"),
            }
        )
    return items

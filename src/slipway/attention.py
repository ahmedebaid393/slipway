"""Pure attention-triage engine converting ticket state into prioritized action items and headlines.

Zero I/O: operates strictly on the ticket dict assembled by the collector.
"""

from __future__ import annotations

import datetime
import json
import re
import time
from typing import Any

from slipway import APP_NAME
from slipway.providers import provider_label

LEVEL_ORDER: tuple[str, ...] = ("blocked", "you", "warn", "others", "done")
_LEVEL_INDEX = {lvl: idx for idx, lvl in enumerate(LEVEL_ORDER)}
RECENT_GUARD_MS = 24 * 3600 * 1000
PENDING_TOOL_MS = 120 * 1000

STAGE_SENTENCE: dict[str, tuple[str, str]] = {
    "intake": ("agents", "Reading the ticket, its comments, linked work and the code it touches."),
    "refine": ("you", "Drafting the intent. It needs your approval (gate 1) before planning starts."),
    "plan": ("you", "Writing the implementation plan. It needs your approval (gate 2) before any code is written."),
    "implement": ("agents", "Agents are writing the code test-first in their own worktree."),
    "review": ("agents", "Independent review passes are checking the change; blocking findings go back to the implementer."),
    "pr": ("agents", "Opening the pull requests to the target branches."),
    "in-review": ("others", "Pull requests are open and waiting for review."),
    "merged": ("done", "Merged. Any deployment after it, and Done, stay with you."),
    "blocked": ("blocked", "Blocked."),
}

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


def _pr_items(t: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    mt = t.get("mergeTarget") or "main"
    need_approval = t.get("requireApproval") is not False
    watch = t.get("watch")
    watching = bool(isinstance(watch, dict) and watch.get("cron"))
    fresh_threads: list[tuple[int, dict[str, Any]]] = []
    answered_threads: list[tuple[int, dict[str, Any]]] = []

    work = t.get("work") if isinstance(t.get("work"), dict) else {}
    for repo, w in work.items():
        if not isinstance(w, dict):
            continue
        prs = w.get("prs") or []
        for p in prs:
            if not isinstance(p, dict):
                continue
            if not p.get("state") or p.get("loading") or p.get("error"):
                continue
            name = f"PR #{p.get('number')} ({repo} → {p.get('base')})"
            state = p.get("state")
            base = p.get("base")
            url = p.get("url")
            if state == "MERGED":
                if base == mt:
                    items.append({"level": "done", "title": f"{name} is merged", "url": url})
                continue
            if state == "CLOSED":
                items.append({"level": "warn", "title": f"{name} was closed without merging", "url": url})
                continue

            checks = p.get("checks") or {"failed": 0, "pending": 0, "failing": []}
            failed = int(checks.get("failed") or 0)
            pending = int(checks.get("pending") or 0)
            failing_names = checks.get("failing") or []

            if failed:
                item: dict[str, Any] = {
                    "level": "warn",
                    "title": f"{failed} check{'s' if failed > 1 else ''} failing on {name}",
                    "detail": ", ".join(str(x) for x in failing_names),
                    "url": url,
                    "command": f"/slipway {t['key']} watch" if (base == mt and not watching) else None,
                    "hint": (
                        "Look at the check on GitHub; it may be a known flaky or quality-gate check."
                        if base != mt
                        else "The PR watch handles it on its next tick."
                        if watching
                        else f"The PR watch fixes failing checks on the PR to {mt} automatically."
                    ),
                }
                if base == mt and not watching:
                    item["run"] = "watch"
                items.append(item)

            if p.get("mergeable") == "CONFLICTING":
                if base == mt:
                    c_item: dict[str, Any] = {
                        "level": "warn",
                        "title": f"{name} conflicts with {mt}",
                        "url": url,
                        "command": None if watching else f"/slipway {t['key']} watch",
                        "hint": (
                            f"The PR watch merges {mt} into the branch on its next tick (never a rebase)."
                            if watching
                            else f"The PR watch merges {mt} into the branch and resolves it (never a rebase)."
                        ),
                    }
                    if not watching:
                        c_item["run"] = "watch"
                    items.append(c_item)
                else:
                    items.append(
                        {
                            "level": "you",
                            "title": f"{name} conflicts with {base}",
                            "url": url,
                            "hint": f"The agents never merge {base} into the ticket branch. Resolve it on GitHub as you do today.",
                        }
                    )

            open_th = int(p.get("openThreads") or 0)
            ans_th = int(p.get("answeredThreads") or 0)
            if open_th - ans_th > 0:
                fresh_threads.append((open_th - ans_th, p))
            if ans_th > 0:
                answered_threads.append((ans_th, p))

            if p.get("reviewDecision") == "CHANGES_REQUESTED":
                items.append(
                    {
                        "level": "you",
                        "title": f"Changes requested on {name}",
                        "url": url,
                        "command": f"/slipway {t['key']} fix-review",
                        "run": "fix-review",
                    }
                )

            if base == mt:
                green = not failed and not pending
                decision = p.get("reviewDecision")
                approved = (decision == "APPROVED") if need_approval else (decision != "CHANGES_REQUESTED")
                if approved and green and not open_th and p.get("mergeable") == "MERGEABLE":
                    others = [
                        str(x.get("base"))
                        for x in prs
                        if isinstance(x, dict) and x.get("base") != mt and x.get("state") == "OPEN"
                    ]
                    m_item: dict[str, Any] = {
                        "level": "you",
                        "title": f"{name} is {'approved and ' if need_approval else ''}green: ready to merge",
                        "url": url,
                        "command": f"/slipway {t['key']} merge",
                        "run": "merge",
                    }
                    if others:
                        m_item["hint"] = f"Merge the PRs to {', '.join(others)} first."
                    items.append(m_item)
                elif need_approval and (decision == "REVIEW_REQUIRED" or not decision):
                    items.append(
                        {"level": "others", "title": f"Waiting for a teammate to review {name}", "url": url}
                    )
                if pending:
                    items.append(
                        {
                            "level": "others",
                            "title": f"{pending} check{'s' if pending > 1 else ''} still running on {name}",
                            "url": url,
                        }
                    )

    if fresh_threads:
        total_n = sum(n for n, _ in fresh_threads)
        pr_nums = ", ".join(f"#{p.get('number')}" for _, p in fresh_threads)
        items.append(
            {
                "level": "you",
                "title": f"{total_n} new review thread{'s' if total_n > 1 else ''} on {pr_nums}",
                "url": fresh_threads[0][1].get("url"),
                "command": f"/slipway {t['key']} fix-review",
                "run": "fix-review",
                "hint": "The agent fixes or answers each thread; you resolve them.",
            }
        )
    if answered_threads:
        total_n = sum(n for n, _ in answered_threads)
        pr_nums = ", ".join(f"#{p.get('number')}" for _, p in answered_threads)
        items.append(
            {
                "level": "you",
                "title": (
                    f"{total_n} review thread{'s' if total_n > 1 else ''} answered by the agent "
                    f"on {pr_nums}: resolve {'them' if total_n > 1 else 'it'} on GitHub"
                ),
                "url": answered_threads[0][1].get("url"),
                "hint": (
                    "Read the agent's reply (fixed, or declined with a reason). "
                    "Agree: resolve the thread. Disagree: reply on GitHub, and it comes back here to fix."
                ),
            }
        )
    return items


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


def headline(t: dict[str, Any], items: list[dict[str, Any]]) -> dict[str, str]:
    """Return a single sentence summarizing who owns the next step on a ticket."""
    running = [a for a in (t.get("agents") or []) if isinstance(a, dict) and a.get("status") == "running"]
    top = next((i for i in items if i.get("level") in ("blocked", "you")), None)
    ctrl = t.get("control") if isinstance(t.get("control"), dict) else None
    run_obj = ctrl.get("run") if ctrl and isinstance(ctrl.get("run"), dict) else None

    if not top and run_obj and run_obj.get("status") == "running":
        return {"owner": "agents", "text": f"{APP_NAME} is running {run_obj.get('prompt')}."}
    if top:
        return {
            "owner": "blocked" if top["level"] == "blocked" else "you",
            "text": str(top["title"]),
        }
    if t.get("finished"):
        return {
            "owner": "done",
            "text": (
                "Sandbox finished: it ended after gate 2."
                if t.get("sandbox")
                else "Merged. Any deployment after it, and Done, are yours."
            ),
        }
    if running:
        roles = ", ".join(str(a.get("role") or "") for a in running)
        verb = "agents are" if len(running) > 1 else "agent is"
        return {"owner": "agents", "text": f"{len(running)} {verb} working: {roles}."}

    stage = str(t.get("stage") or "")
    owner, text = STAGE_SENTENCE.get(stage, ("agents", stage or "Not started."))
    others = next((i for i in items if i.get("level") == "others"), None)
    if stage == "in-review" and others:
        return {"owner": "others", "text": str(others["title"])}
    return {"owner": owner, "text": text}


# Alias matching legacy JS export
ticketAttention = ticket_attention

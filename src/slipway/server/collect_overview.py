"""Overview assembly combining ticket state, git/PR caches, agent effort, attention, and KPIs."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from slipway import APP_NAME
from slipway import lock as run_lock
from slipway.attention import LEVEL_ORDER, headline, ticket_attention
from slipway.config import get_config, slipway_dir
from slipway.docs import review_summary
from slipway.effort import learn_rates, role_group, ticket_effort
from slipway.keys import is_sandbox_key, key_re
from slipway.server.collect_agents import (
    _collect_ticket_agents,
    _headless_agents,
    _result_files,
    _scan_main_sessions,
    _segments_of,
)
from slipway.server.collect_cache import (
    WAITING_MAX_MS,
    _agents_by_id,
    _iso_now,
    _ls,
    _now_ms,
    _parse_iso_ms,
    _read_json,
)
from slipway.server.collect_git import (
    _created_at,
    _git_info,
    _guard_log,
    _pr_info,
    _processes,
    _stage_times,
    _ticket_info,
)
from slipway.transcript import read_transcript

_LOG_LINE_RE = re.compile(r"^(?:[-*]\s+)?(\d{4}-\d\d-\d\dT[\d:]+Z)\s*\|?\s*(.*)$")


def _read_log_entries(tdir_root: Path) -> list[dict[str, Any]]:
    log_path = tdir_root / "log.md"
    if not log_path.is_file():
        return []
    raw_lines = [ln for ln in log_path.read_text(encoding="utf-8", errors="replace").splitlines() if ln][-200:]
    out: list[dict[str, Any]] = []
    for ln in raw_lines:
        lm = _LOG_LINE_RE.match(ln)
        out.append({"ts": lm.group(1), "text": lm.group(2)} if lm else {"ts": None, "text": ln})
    return out


def _build_ticket(
    key: str,
    sdir: Path,
    cfg: dict[str, Any],
    repo_dirs: dict[str, str],
    procs: list[dict[str, Any]],
    main: dict[str, Any],
    guard: list[dict[str, Any]],
    results: list[dict[str, Any]],
    rates: Any,
    stop: bool,
    now: float,
    control: Callable[[str], dict[str, Any] | None] | None,
) -> dict[str, Any] | None:
    tdir_root = sdir / key
    ticket_stopped = (tdir_root / "STOP").exists()
    ctrl = control(key) if control else None
    state = _read_json(tdir_root / "state.json")
    if not isinstance(state, dict):
        if (ctrl and ctrl.get("run")) or (tdir_root / "log.md").exists():
            state = {"main": key, "stage": "intake"}
        else:
            return None

    sub_keys = {key} | {
        str(s.get("key")) for s in (state.get("subtasks") or []) if isinstance(s, dict) and s.get("key")
    }
    repos: dict[str, Any] = {}
    agents: list[dict[str, Any]] = []
    worktrees: list[str] = []

    work_map = state.get("work") if isinstance(state.get("work"), dict) else {}
    for repo, w in work_map.items():
        if not isinstance(w, dict):
            continue
        wt = w.get("worktree")
        if wt:
            worktrees.append(wt)
        prs_map = w.get("prs") if isinstance(w.get("prs"), dict) else {}
        prs_list = [
            {"base": base, **_pr_info(repo_dirs[repo], int(pr_num))}
            for base, pr_num in prs_map.items()
            if repo in repo_dirs and pr_num
        ]
        repos[repo] = {
            "branch": w.get("branch"),
            "worktree": wt,
            "rounds": w.get("rounds") or {},
            "git": _git_info(wt, cfg["mergeTarget"]) if (wt and Path(wt).is_dir()) else None,
            "prs": prs_list,
        }
        if wt:
            wt_repo = Path(wt).parent.name
            agents.extend(_headless_agents(wt, [r for r in results if r["repo"] == wt_repo], procs))

    agents.extend(_collect_ticket_agents(tdir_root, sub_keys, main, ctrl, results, procs, now))
    agents.sort(key=lambda a: str(a.get("lastAt") or ""), reverse=True)
    transcripts_by_idx = [
        read_transcript(_agents_by_id[a["id"]]) if a["id"] in _agents_by_id else None
        for a in agents
    ]
    session_ids = {tr.get("sessionId") for tr in transcripts_by_idx if tr and tr.get("sessionId")}
    log_entries = _read_log_entries(tdir_root)
    headless_cost = sum(float((r.get("json") or {}).get("total_cost_usd") or 0) for r in results)
    log_times = [ms for ms in (_parse_iso_ms(x.get("ts")) for x in log_entries) if ms is not None]
    effort = ticket_effort(
        [
            {
                "kind": a["kind"],
                "role": a["role"],
                "model": a.get("model"),
                "result": a.get("result"),
                "coveredByParent": a.get("coveredByParent"),
                "t": transcripts_by_idx[i],
            }
            for i, a in enumerate(agents)
        ],
        log_times,
        rates,
    )

    per_agent_costs = effort["cost"].pop("perAgent", [])
    spend_by_group = {"build": 0.0, "review": 0.0, "coord": 0.0}
    for i, a in enumerate(agents):
        a["cost"] = float(per_agent_costs[i]) if i < len(per_agent_costs) else 0.0
        a["group"] = role_group(a.get("role"))
        tr = transcripts_by_idx[i]
        a["segments"] = _segments_of((tr or {}).get("activity") or [])
        if (stop or ticket_stopped) and a["status"] == "running":
            a["status"] = "paused"
        live_agent = a["status"] in ("running", "idle", "paused")
        pend = a.pop("pending", None)
        pend_ms = _parse_iso_ms(pend.get("since")) if isinstance(pend, dict) else None
        a["waiting"] = (
            pend
            if (live_agent and pend and pend_ms is not None and (now - pend_ms) < WAITING_MAX_MS)
            else None
        )
        spend_by_group[a["group"]] += a["cost"]

    effort["cost"]["byGroup"] = dict(spend_by_group)
    effort["spendByGroup"] = dict(spend_by_group)

    blocked_val = state.get("blocked")
    blocked_reason = (
        blocked_val
        if isinstance(blocked_val, str)
        else (blocked_val.get("reason") if isinstance(blocked_val, dict) else "")
    )
    is_sbx = is_sandbox_key(key) or bool(state.get("sandbox"))
    finished = state.get("stage") == "merged" or (
        is_sbx and bool(re.match(r"^sandbox:", str(blocked_reason or "")))
    )
    try:
        rev = review_summary(key)
    except Exception:  # noqa: BLE001
        rev = None
    try:
        lk = run_lock.read(key)
    except Exception:  # noqa: BLE001
        lk = None

    last_candidates = [x for x in (log_entries[-1]["ts"] if log_entries else None, agents[0]["lastAt"] if agents else None) if x]
    ticket_guard = [
        g for g in guard
        if (g.get("cwd") and any(str(g["cwd"]).startswith(w) for w in worktrees))
        or (g.get("session") in session_ids)
    ][-100:]

    ticket: dict[str, Any] = {
        "key": key,
        "sandbox": is_sbx,
        "finished": finished,
        "control": ctrl,
        "info": _ticket_info(key),
        "stages": _stage_times(log_entries),
        "spendByGroup": dict(spend_by_group),
        "review": rev,
        "lock": lk,
        "override": _read_json(tdir_root / "override.json") or {},
        "metrics": _read_json(tdir_root / "metrics.json") or None,
        "type": state.get("type"),
        "kind": state.get("kind"),
        "stage": state.get("stage"),
        "blocked": blocked_val,
        "repos": state.get("repos"),
        "runtime": state.get("runtime") or None,
        "models": state.get("models") or None,
        "mergeTarget": cfg["mergeTarget"],
        "targets": cfg["targets"],
        "requireApproval": cfg["requireApproval"],
        "subtasks": state.get("subtasks") or [],
        "gates": state.get("gates") or {},
        "watch": state.get("watch") or None,
        "work": repos,
        "agents": agents,
        "log": log_entries,
        "cost": headless_cost,
        "effort": effort,
        "guard": ticket_guard,
        "lastAt": max(last_candidates) if last_candidates else None,
        "createdAt": _created_at(key),
    }
    ticket["attention"] = [{**item, "key": key} for item in ticket_attention(ticket, stop=False, now_ms=now)]
    ticket["headline"] = headline(ticket, ticket["attention"])
    return ticket


def overview(*, control: Callable[[str], dict[str, Any] | None] | None = None) -> dict[str, Any]:
    """Assemble the complete Slipway workspace overview with tickets, attention, and KPIs."""
    cfg = get_config()
    sdir = slipway_dir()
    repo_dirs = {r["name"]: r["path"] for r in cfg["repos"] if r.get("name") and r.get("path")}
    repo_names = [r["name"] for r in cfg["repos"] if r.get("name")]
    procs = _processes()
    main = _scan_main_sessions(cfg["worktrees"])
    guard = _guard_log()
    kre = key_re()
    keys = [d for d in _ls(sdir) if kre.fullmatch(d)]
    results_by_key = {k: _result_files(k, repo_names) for k in keys}
    rates = learn_rates([r["json"] for rs in results_by_key.values() for r in rs])
    stop = (sdir / "STOP").exists()
    now = _now_ms()

    tickets = [
        t for key in keys
        if (t := _build_ticket(key, sdir, cfg, repo_dirs, procs, main, guard, results_by_key.get(key, []), rates, stop, now, control)) is not None
    ]
    tickets.sort(key=lambda t: str(t.get("lastAt") or ""), reverse=True)

    attention: list[dict[str, Any]] = []
    if stop:
        attention.append({
            "level": "blocked",
            "title": "The emergency brake is on: every agent on this machine is stopped",
            "command": "rm ~/.slipway/STOP",
            "hint": f"Remove the file in a terminal to continue. {APP_NAME} has no button for it on purpose.",
        })
    for t in tickets:
        attention.extend(t["attention"])
    level_rank = {lvl: idx for idx, lvl in enumerate(LEVEL_ORDER)}
    attention.sort(key=lambda item: level_rank.get(str(item.get("level") or ""), 99))

    open_tickets = [t for t in tickets if t.get("stage") != "merged"]
    all_prs = [p for t in tickets for w in (t.get("work") or {}).values() for p in (w.get("prs") or [])]
    kpis = {
        "inFlight": len(open_tickets),
        "merged": len(tickets) - len(open_tickets),
        "running": sum(1 for t in tickets for a in t["agents"] if a.get("status") == "running"),
        "needsYou": sum(1 for item in attention if item.get("level") in ("you", "blocked")),
        "spend": sum(float(((t.get("effort") or {}).get("cost") or {}).get("total") or 0) for t in tickets),
        "activeMs": sum(int(((t.get("effort") or {}).get("time") or {}).get("activeMs") or 0) for t in tickets),
        "agents": sum(len(t["agents"]) for t in tickets),
        "commits": sum(len(((w.get("git") or {}).get("commits")) or []) for t in tickets for w in (t.get("work") or {}).values()),
        "prsOpen": sum(1 for p in all_prs if p.get("state") == "OPEN"),
    }
    return {
        "now": _iso_now(),
        "stop": stop,
        "config": cfg,
        "tickets": tickets,
        "attention": attention,
        "kpis": kpis,
        "running": [{"key": t["key"], "id": a["id"], "role": a["role"]} for t in tickets for a in t["agents"] if a.get("status") == "running"],
        "guard": guard[-50:],
    }

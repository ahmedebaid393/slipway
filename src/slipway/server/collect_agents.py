"""Agent transcript discovery and summarization helpers for the dashboard collector."""

from __future__ import annotations

import datetime
import os
import re
from pathlib import Path
from typing import Any

from slipway.config import home_dir, slipway_dir
from slipway.server.collect_cache import (
    BUSY_MAX_MS,
    LIVE_MS,
    RECENT_MS,
    SEGMENT_GAP_MS,
    _agents_by_id,
    _id_of,
    _ls,
    _mtime_ms,
    _now_ms,
    _parse_iso_ms,
    _read_json,
    _scan_cache,
    _slug,
)
from slipway.transcript import read_transcript

_PROMPT_ROLE_RE = re.compile(r"^#\s*(\w+)\s+task", re.IGNORECASE)


def _pending_of(t: dict[str, Any]) -> dict[str, Any] | None:
    events = t.get("events") or []
    last_tool = next((e for e in reversed(events) if e.get("kind") == "tool"), None)
    if not last_tool or last_tool.get("result"):
        return None
    name = last_tool.get("name")
    if name == "AskUserQuestion":
        return {"kind": "question", "text": last_tool.get("summary") or "a question", "since": last_tool.get("ts")}
    if name == "ExitPlanMode":
        return {"kind": "plan", "text": "approve the plan", "since": last_tool.get("ts")}
    verb, summ = last_tool.get("verb") or "", last_tool.get("summary") or ""
    return {"kind": "tool", "text": f"{verb} {summ}".strip(), "since": last_tool.get("ts")}


def _segments_of(activity: list[Any]) -> list[list[float]]:
    nums = sorted(float(x) for x in activity if isinstance(x, (int, float)))
    out: list[list[float]] = []
    for ms in nums:
        if out and (ms - out[-1][1]) <= SEGMENT_GAP_MS:
            out[-1][1] = ms
        else:
            out.append([ms, ms])
    return out[-300:]


def _status_of(*, result: dict[str, Any] | None = None, live: bool = False, finished: bool = False) -> str:
    if result:
        if result.get("is_error") or (result.get("subtype") and result.get("subtype") != "success"):
            return "failed"
        return "done"
    if finished:
        return "done"
    return "running" if live else "stopped"


def _summary(t: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    path_str = str(t["path"])
    aid = _id_of(path_str)
    _agents_by_id[aid] = path_str
    events = t.get("events") or []
    last = next((e for e in reversed(events) if e.get("kind") in ("tool", "say")), None)
    now_str = None
    if last:
        if last.get("kind") == "tool":
            now_str = f"{last.get('verb', '')} {last.get('summary', '')}".strip()
        else:
            now_str = str(last.get("text") or "").split("\n", 1)[0][:200]
    tokens = t.get("tokens") or {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}
    return {
        "id": aid,
        "sessionId": t.get("sessionId"),
        "title": t.get("title"),
        "model": t.get("model"),
        "startedAt": t.get("firstTs"),
        "lastAt": t.get("lastTs"),
        "counts": t.get("counts") or {"tools": 0, "errors": 0, "turns": 0},
        "tokens": {k: int(tokens.get(k) or 0) for k in ("input", "output", "cacheRead", "cacheWrite")},
        "now": now_str,
        "todos": t.get("todos"),
        "pending": _pending_of(t),
        **extra,
    }


def _result_files(key: str, repo_names: list[str]) -> list[dict[str, Any]]:
    if not repo_names:
        return []
    safe_repos = "|".join(re.sub(r"[^\w-]", "", r) for r in repo_names if r)
    if not safe_repos:
        return []
    pat = re.compile(rf"^(.+)-({safe_repos})-(\d{{8}})-(\d{{6}})\.json$")
    ticket_path = slipway_dir() / key
    out: list[dict[str, Any]] = []
    for fname in _ls(ticket_path):
        m = pat.match(fname)
        if not m:
            continue
        role, repo, d_str, t_str = m.groups()
        dt = datetime.datetime(
            int(d_str[0:4]), int(d_str[4:6]), int(d_str[6:8]),
            int(t_str[0:2]), int(t_str[2:4]), int(t_str[4:6]),
        )
        out.append({"role": role, "repo": repo, "startedMs": dt.timestamp() * 1000.0, "file": fname, "json": _read_json(ticket_path / fname)})
    return out


def _role_from_prompt(prompt: str | None) -> str:
    if not prompt:
        return "agent"
    if prompt.startswith("/code-review"):
        return "code-review"
    if prompt.startswith("/security-review"):
        return "security-review"
    m = _PROMPT_ROLE_RE.match(prompt)
    return m.group(1).lower() if m else "agent"


def _headless_agents(wt: str, results: list[dict[str, Any]], procs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    proj_dir = home_dir() / ".claude" / "projects" / _slug(wt)
    out: list[dict[str, Any]] = []
    roles: dict[str, str] = {}
    finished: set[str] = set()
    now = _now_ms()

    for fname in (f for f in _ls(proj_dir) if f.endswith(".jsonl")):
        t = read_transcript(proj_dir / fname)
        if not t or (not t.get("prompt") and not t.get("events")):
            continue
        start_ms = _parse_iso_ms(t.get("firstTs")) or float(t.get("mtimeMs") or 0)
        guess = _role_from_prompt(t.get("prompt"))

        def _near(items: list[dict[str, Any]], ref_ms: float = start_ms) -> dict[str, Any] | None:
            cands = [x for x in items if not (x.get("json") or {}).get("session_id") and abs(x["startedMs"] - ref_ms) < 180_000]
            return min(cands, key=lambda x: abs(x["startedMs"] - ref_ms)) if cands else None

        r = (
            next((x for x in results if (x.get("json") or {}).get("session_id") and x["json"]["session_id"] == t.get("sessionId")), None)
            or _near([x for x in results if x["role"] == guess])
            or (_near(results) if guess == "agent" else None)
        )
        role = r["role"] if r else guess
        stem = fname[:-6]
        roles[stem] = role
        r_json = r.get("json") if r else None
        if r_json:
            finished.add(stem)
        proc = next((p for p in procs if p["worktree"] == wt and p["role"] == role), None)
        live = (not r_json and proc is not None) or (now - float(t.get("mtimeMs") or 0) < LIVE_MS)
        res_obj = (
            {
                "is_error": r_json.get("is_error"),
                "subtype": r_json.get("subtype"),
                "cost": r_json.get("total_cost_usd"),
                "turns": r_json.get("num_turns"),
                "durationMs": r_json.get("duration_ms"),
                "text": str(r_json.get("result") or "")[:6000],
            }
            if r_json
            else None
        )
        out.append(_summary(t, {
            "kind": "headless",
            "role": role,
            "worktree": wt,
            "pid": proc["pid"] if (live and proc) else None,
            "status": _status_of(result=r_json, live=live),
            "result": res_obj,
        }))

    for sub_id in _ls(proj_dir):
        sub_dir = proj_dir / sub_id / "subagents"
        for fname in (f for f in _ls(sub_dir) if f.endswith(".jsonl")):
            t = read_transcript(sub_dir / fname)
            meta = _read_json(sub_dir / f"{fname[:-6]}.meta.json") or {}
            if t:
                out.append(_summary(t, {
                    "kind": "subagent",
                    "role": f"{roles.get(sub_id, 'agent')} › {meta.get('agentType') or 'subagent'}",
                    "description": meta.get("description"),
                    "worktree": wt,
                    "coveredByParent": sub_id in finished,
                    "status": _status_of(live=(now - float(t.get("mtimeMs") or 0)) < LIVE_MS, finished=bool(meta.get("finished"))),
                }))
    return out


def _scan_main_sessions(worktree_root: str) -> dict[str, Any]:
    now = _now_ms()
    cur_home = str(home_dir())
    if (now - _scan_cache["at"]) < 3000 and _scan_cache["root"] == worktree_root and _scan_cache["home"] == cur_home:
        return _scan_cache

    projects_dir = home_dir() / ".claude" / "projects"
    wt_prefix = _slug(worktree_root)
    sessions: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []

    for proj_name in _ls(projects_dir):
        if wt_prefix and proj_name.startswith(wt_prefix):
            continue
        pdir = projects_dir / proj_name
        for fname in _ls(pdir):
            full = pdir / fname
            if fname.endswith(".jsonl"):
                if (now - _mtime_ms(full)) > RECENT_MS:
                    continue
                t = read_transcript(full)
                if t and (t.get("keys") or t.get("sessionId")):
                    sessions.append(t)
            else:
                sub = full / "subagents"
                for g in (x for x in _ls(sub) if x.endswith(".meta.json")):
                    tp = sub / f"{g[:-10]}.jsonl"
                    if (now - _mtime_ms(tp)) > RECENT_MS:
                        continue
                    candidates.append({"tp": tp, "meta": _read_json(sub / g) or {}, "parent": fname})

    coord_ids = {t.get("sessionId") for t in sessions if t.get("sessionId")}
    subagents = [
        {"t": t, "meta": c["meta"], "parent": c["parent"]}
        for c in candidates
        if str((c["meta"] or {}).get("agentType") or "").startswith("slipway-") or c["parent"] in coord_ids
        if (t := read_transcript(c["tp"]))
    ]
    _scan_cache.update({"at": now, "root": worktree_root, "home": cur_home, "sessions": sessions, "subagents": subagents})
    return _scan_cache


def _collect_ticket_agents(
    tdir_root: Path,
    sub_keys: set[str],
    main: dict[str, Any],
    ctrl: dict[str, Any] | None,
    results: list[dict[str, Any]],
    procs: list[dict[str, Any]],
    now: float,
) -> list[dict[str, Any]]:
    """Collect coordinator, ndjson, and subagent summaries for a ticket."""
    agents: list[dict[str, Any]] = []
    registered_raw = _read_json(tdir_root / "sessions.json")
    registered = set(registered_raw) if isinstance(registered_raw, list) else set()
    coordinators: set[str] = set()
    ctrl_sid = ((ctrl or {}).get("run") or {}).get("sessionId")

    for t in main["sessions"]:
        t_keys, t_sid = t.get("keys") or set(), t.get("sessionId")
        if any(k in sub_keys for k in t_keys) or (t_sid and t_sid in registered):
            if t_sid:
                coordinators.add(t_sid)
            ended = bool(t_sid and t_sid in registered and ctrl_sid != t_sid)
            working = (not ended) and bool(t.get("busy")) and (now - float(t.get("mtimeMs") or 0)) < BUSY_MAX_MS
            extra: dict[str, Any] = {"kind": "coordinator", "role": "coordinator", "status": "running" if working else "idle"}
            if ended:
                extra["pending"] = None
            agents.append(_summary(t, extra))

    tdir = tdir_root / "transcripts"
    for fname in (f for f in _ls(tdir) if f.endswith(".ndjson")):
        t = read_transcript(tdir / fname)
        if not t or (not t.get("prompt") and not t.get("events")):
            continue
        live = (now - float(t.get("mtimeMs") or 0)) < LIVE_MS
        matched_prefix = next((rt for rt in ("cursor", "ollama", "codex", "gemini") if fname.startswith(f"{rt}-")), None)
        if matched_prefix:
            agents.append(_summary(t, {"kind": "coordinator", "role": "coordinator", "runtime": matched_prefix, "status": "running" if (live and t.get("busy")) else "idle"}))
            continue
        r = next((x for x in results if x["file"] == f"{fname[:-7]}.json"), None)
        t_cwd = t.get("cwd")
        proc = next((p for p in procs if r and p["role"] == r["role"] and t_cwd and os.path.realpath(p["worktree"]) == os.path.realpath(t_cwd)), None)
        r_json = r.get("json") if r else None
        res_obj = {"is_error": r_json.get("is_error"), "subtype": r_json.get("subtype"), "cost": None, "turns": None, "durationMs": r_json.get("duration_ms"), "text": str(r_json.get("result") or "")[:6000]} if r_json else None
        fallback_role = re.sub(r"-[^-]+-\d{8}-\d{6}\.ndjson$", "", fname)
        agents.append(_summary(t, {"kind": "headless", "role": r["role"] if r else fallback_role, "runtime": "cursor", "worktree": t_cwd, "pid": proc["pid"] if proc else None, "status": _status_of(result=r_json, live=live or (proc is not None)), "result": res_obj}))

    for entry in main["subagents"]:
        t, meta, parent = entry["t"], entry["meta"], entry["parent"]
        t_keys, t_mentions = t.get("keys") or set(), t.get("mentions") or set()
        if any(k in sub_keys for k in (t_keys | t_mentions)) or (not t_keys and not t_mentions and parent in coordinators):
            agents.append(_summary(t, {"kind": "subagent", "role": meta.get("agentType") or "subagent", "description": meta.get("description"), "status": _status_of(live=(now - float(t.get("mtimeMs") or 0)) < LIVE_MS, finished=bool(meta.get("finished")))}))
    return agents

"""Read-only dashboard state collector with async TTL command caches.

Builds the dashboard's overview of every /slipway ticket from local files:
- ~/.slipway/<KEY>/{state.json,log.md,<role>-<repo>-<ts>.json,metrics.json,override.json}
- ~/.slipway/guard.log
- Claude Code (.jsonl) and Cursor (.ndjson) transcripts
- Background-refreshed TTL caches for `ps`, `git log/status`, `gh pr view`, and review threads
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from slipway import APP_NAME, PR_MARKER
from slipway import lock as run_lock
from slipway.attention import LEVEL_ORDER, headline, ticket_attention
from slipway.config import get_config, home_dir, slipway_dir
from slipway.docs import review_summary
from slipway.effort import learn_rates, role_group, ticket_effort
from slipway.keys import is_sandbox_key, key_re, key_src, project
from slipway.transcript import read_transcript

RECENT_MS = 14 * 24 * 3600 * 1000
LIVE_MS = 90 * 1000
BUSY_MAX_MS = 15 * 60 * 1000
WAITING_MAX_MS = 24 * 3600 * 1000
SEGMENT_GAP_MS = 5 * 60 * 1000

_LOG_LINE_RE = re.compile(r"^(?:[-*]\s+)?(\d{4}-\d\d-\d\dT[\d:]+Z)\s*\|?\s*(.*)$")
_STAGE_KEYS: tuple[str, ...] = (
    "intake",
    "refine",
    "plan",
    "implement",
    "review",
    "pr",
    "in-review",
    "merged",
)
_WORD_RE = re.compile(r"^([\w-]+)")
_ARROW_RE = re.compile(r"stage→([\w-]+)")
_PROMPT_ROLE_RE = re.compile(r"^#\s*(\w+)\s+task", re.IGNORECASE)
_PS_LINE_RE = re.compile(r"^(\d+)\s+(\S+)\s+(.*)$")
_SLIPWAY_REPLY_RE = re.compile(rf"^(?:🤖\s*)?{re.escape(PR_MARKER)}")

_cmd_cache: dict[str, dict[str, Any]] = {}
_cmd_lock = threading.Lock()
_agents_by_id: dict[str, str] = {}
_scan_cache: dict[str, Any] = {"at": 0.0, "root": "", "home": "", "sessions": [], "subagents": []}


def clear_caches() -> None:
    """Clear collector TTL caches (primarily for isolated tests)."""
    with _cmd_lock:
        _cmd_cache.clear()
    _agents_by_id.clear()
    _scan_cache.update({"at": 0.0, "root": "", "home": "", "sessions": [], "subagents": []})


def _now_ms() -> float:
    return time.time() * 1000.0


def _iso_now() -> str:
    return (
        datetime.datetime.now(datetime.UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _parse_iso_ms(ts: Any) -> float | None:
    if not isinstance(ts, str) or not ts:
        return None
    try:
        return datetime.datetime.fromisoformat(ts).timestamp() * 1000.0
    except ValueError:
        return None


def _slug(p: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", p)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _ls(directory: Path) -> list[str]:
    try:
        return [entry.name for entry in directory.iterdir()]
    except OSError:
        return []


def _mtime_ms(path: Path) -> float:
    try:
        return path.stat().st_mtime * 1000.0
    except OSError:
        return 0.0


def _id_of(path_str: str) -> str:
    return hashlib.sha1(path_str.encode("utf-8")).hexdigest()[:16]


def _ticket_info(key: str) -> dict[str, str | None]:
    ctx_file = slipway_dir() / key / "context.md"
    try:
        txt = ctx_file.read_text(encoding="utf-8", errors="replace")[:20000]
    except OSError:
        return {}

    def _line(label: str) -> str | None:
        m = re.search(rf"^- {re.escape(label)}:\s*(.+)$", txt, re.MULTILINE)
        return m.group(1).strip() if m else None

    key_line = _line("Key") or ""
    parts = key_line.split(",")
    prio_m = re.search(r"priority (\w+)", key_line)
    parent_line = _line("Parent") or ""
    parent_m = re.search(rf"{re.escape(project())}-\d+", parent_line)
    summary_raw = _line("Summary")
    return {
        "summary": summary_raw.rstrip(".") if summary_raw else None,
        "issueType": parts[1].strip() if len(parts) > 1 and parts[1].strip() else None,
        "priority": prio_m.group(1) if prio_m else None,
        "parent": parent_m.group(0) if parent_m else None,
    }


def _stage_times(log: list[dict[str, Any]]) -> list[dict[str, Any]]:
    first: dict[str, str] = {}
    last: dict[str, str] = {}
    arrow: dict[str, str] = {}
    for entry in log:
        ts = entry.get("ts")
        if not ts:
            continue
        text = str(entry.get("text") or "")
        wm = _WORD_RE.match(text)
        if wm and wm.group(1) in _STAGE_KEYS:
            w = wm.group(1)
            first.setdefault(w, ts)
            last[w] = ts
        for am in _ARROW_RE.finditer(text):
            st = am.group(1)
            if st in _STAGE_KEYS:
                arrow.setdefault(st, ts)

    def _seen(k: str) -> str | None:
        return first.get(k) or arrow.get(k)

    prev_end: str | None = None
    out: list[dict[str, Any]] = []
    for idx, k in enumerate(_STAGE_KEYS):
        later = next((nxt for nxt in _STAGE_KEYS[idx + 1 :] if _seen(nxt)), None)
        if not _seen(k) and not (prev_end and later):
            out.append({"key": k, "startedAt": None, "endedAt": None})
            continue
        started_at = prev_end or first.get(k) or arrow.get(k)
        ended_at = (arrow.get(later) or last.get(k) or first.get(later)) if later else None
        prev_end = ended_at
        out.append({"key": k, "startedAt": started_at, "endedAt": ended_at})
    return out


def _pending_of(t: dict[str, Any]) -> dict[str, Any] | None:
    events = t.get("events") or []
    last_tool = next((e for e in reversed(events) if e.get("kind") == "tool"), None)
    if not last_tool or last_tool.get("result"):
        return None
    name = last_tool.get("name")
    if name == "AskUserQuestion":
        return {
            "kind": "question",
            "text": last_tool.get("summary") or "a question",
            "since": last_tool.get("ts"),
        }
    if name == "ExitPlanMode":
        return {"kind": "plan", "text": "approve the plan", "since": last_tool.get("ts")}
    verb = last_tool.get("verb") or ""
    summ = last_tool.get("summary") or ""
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


# ---- Async background-refreshed TTL command cache ----


def _cached_cmd(
    cache_key: str,
    ttl_ms: float,
    argv: list[str],
    *,
    cwd: str | None = None,
    parse: Callable[[str], Any],
) -> dict[str, Any]:
    now = _now_ms()
    with _cmd_lock:
        entry = _cmd_cache.get(cache_key)
        if entry is None:
            entry = {"at": 0.0, "value": None, "error": None, "running": False}
            _cmd_cache[cache_key] = entry
        should_run = (not entry["running"]) and ((now - entry["at"]) > ttl_ms)
        if should_run:
            entry["running"] = True

    if should_run:

        def _worker() -> None:
            try:
                res = subprocess.run(
                    argv,
                    cwd=cwd,
                    capture_output=True,
                    text=True,
                    timeout=20,
                    shell=False,
                    check=False,
                )
                if res.returncode != 0:
                    err_line = (res.stderr or res.stdout or f"exit {res.returncode}").splitlines()
                    with _cmd_lock:
                        entry["error"] = err_line[0] if err_line else f"exit {res.returncode}"
                else:
                    parsed = parse(res.stdout)
                    with _cmd_lock:
                        entry["value"] = parsed
                        entry["error"] = None
            except Exception as exc:  # noqa: BLE001
                with _cmd_lock:
                    entry["error"] = str(exc).splitlines()[0] if str(exc) else "command failed"
            finally:
                with _cmd_lock:
                    entry["at"] = _now_ms()
                    entry["running"] = False

        threading.Thread(target=_worker, daemon=True).start()

    with _cmd_lock:
        return {
            "value": entry["value"],
            "error": entry["error"],
            "loading": entry["value"] is None and not entry["error"],
        }


def _cached_callable(
    cache_key: str,
    ttl_ms: float,
    fn: Callable[[], Any],
) -> dict[str, Any]:
    now = _now_ms()
    with _cmd_lock:
        entry = _cmd_cache.get(cache_key)
        if entry is None:
            entry = {"at": 0.0, "value": None, "error": None, "running": False}
            _cmd_cache[cache_key] = entry
        should_run = (not entry["running"]) and ((now - entry["at"]) > ttl_ms)
        if should_run:
            entry["running"] = True

    if should_run:

        def _worker() -> None:
            try:
                val = fn()
                with _cmd_lock:
                    entry["value"] = val
                    entry["error"] = None
            except Exception as exc:  # noqa: BLE001
                with _cmd_lock:
                    entry["error"] = str(exc).splitlines()[0] if str(exc) else "call failed"
            finally:
                with _cmd_lock:
                    entry["at"] = _now_ms()
                    entry["running"] = False

        threading.Thread(target=_worker, daemon=True).start()

    with _cmd_lock:
        return {
            "value": entry["value"],
            "error": entry["error"],
            "loading": entry["value"] is None and not entry["error"],
        }


def _processes() -> list[dict[str, Any]]:
    ksrc = key_src()
    legacy_re = re.compile(rf"(run-agent|bundled-review)\.sh\s+(\S+)\s+({ksrc})\s+(\S+)")
    py_re = re.compile(rf"\bslipway\s+(run-agent|review)\s+(\S+)\s+({ksrc})\s+(\S+)")

    def _parse(out: str) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        for line in out.splitlines():
            m = _PS_LINE_RE.match(line.strip())
            if not m:
                continue
            pid_s, etime, args = m.groups()
            hit = py_re.search(args) or legacy_re.search(args)
            if hit:
                found.append(
                    {
                        "pid": int(pid_s),
                        "etime": etime,
                        "script": hit.group(1),
                        "worktree": hit.group(2),
                        "key": hit.group(3),
                        "role": hit.group(4),
                    }
                )
        return found

    res = _cached_cmd("ps", 2000, ["/bin/ps", "-Ao", "pid=,etime=,args="], parse=_parse)
    return res["value"] or []


def _git_info(wt: str, base: str) -> dict[str, Any]:
    def _parse_log(out: str) -> list[dict[str, str]]:
        items: list[dict[str, str]] = []
        for line in out.splitlines():
            if not line:
                continue
            parts = line.split("\x1f")
            if len(parts) >= 3:
                items.append({"sha": parts[0], "subject": parts[1], "at": parts[2]})
        return items

    def _parse_status(out: str) -> list[dict[str, str]]:
        return [
            {"code": line[:2].strip(), "file": line[3:]}
            for line in out.splitlines()
            if len(line) >= 4
        ]

    log_res = _cached_cmd(
        f"log:{wt}",
        10_000,
        ["git", "-C", wt, "log", "--format=%h%x1f%s%x1f%cI", f"origin/{base}..HEAD"],
        parse=_parse_log,
    )
    st_res = _cached_cmd(
        f"st:{wt}",
        10_000,
        ["git", "--no-optional-locks", "-C", wt, "status", "--porcelain"],
        parse=_parse_status,
    )
    return {
        "commits": log_res["value"] or [],
        "uncommitted": st_res["value"] or [],
        "error": log_res["error"] or st_res["error"],
    }


def _pr_info(repo_dir: str, num: int) -> dict[str, Any]:
    def _parse_pr(out: str) -> dict[str, Any]:
        j = json.loads(out)
        checks: dict[str, Any] = {"passed": 0, "failed": 0, "pending": 0, "failing": []}
        for c in j.get("statusCheckRollup") or []:
            done = (c.get("status") or "COMPLETED") == "COMPLETED"
            concl = c.get("conclusion") or c.get("state") or "SUCCESS"
            if not done or concl in ("PENDING", "EXPECTED"):
                checks["pending"] += 1
            elif concl in ("SUCCESS", "NEUTRAL", "SKIPPED"):
                checks["passed"] += 1
            else:
                checks["failed"] += 1
                checks["failing"].append(c.get("name") or c.get("context") or "check")
        return {
            "number": j.get("number"),
            "title": j.get("title"),
            "url": j.get("url"),
            "state": j.get("state"),
            "isDraft": j.get("isDraft"),
            "reviewDecision": j.get("reviewDecision"),
            "mergeable": j.get("mergeable"),
            "checks": checks,
        }

    pr_res = _cached_cmd(
        f"pr:{repo_dir}:{num}",
        60_000,
        [
            "gh",
            "pr",
            "view",
            str(num),
            "--json",
            "number,title,url,state,isDraft,reviewDecision,mergeable,statusCheckRollup",
        ],
        cwd=repo_dir,
        parse=_parse_pr,
    )

    def _fetch_threads() -> dict[str, int]:
        from slipway.git import pr as git_pr

        fn = getattr(git_pr, "list_review_threads", None) or getattr(git_pr, "review_threads_list", None)
        if fn is None:
            return {"open": 0, "answered": 0}
        threads = fn(repo_dir, [num])
        answered = 0
        for th in threads:
            nodes = ((th.get("comments") or {}).get("nodes")) or []
            last_body = str(nodes[-1].get("body") or "") if nodes else ""
            if _SLIPWAY_REPLY_RE.match(last_body):
                answered += 1
        return {"open": len(threads), "answered": answered}

    th_res = _cached_callable(f"th:{repo_dir}:{num}", 60_000, _fetch_threads)
    base_val = pr_res["value"] or {"number": num}
    th_val = th_res["value"] or {}
    return {
        **base_val,
        "openThreads": th_val.get("open"),
        "answeredThreads": th_val.get("answered"),
        "error": pr_res["error"],
        "loading": pr_res["loading"],
    }


# ---- Agents ----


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
        "tokens": {
            "input": int(tokens.get("input") or 0),
            "output": int(tokens.get("output") or 0),
            "cacheRead": int(tokens.get("cacheRead") or 0),
            "cacheWrite": int(tokens.get("cacheWrite") or 0),
        },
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
            int(d_str[0:4]),
            int(d_str[4:6]),
            int(d_str[6:8]),
            int(t_str[0:2]),
            int(t_str[2:4]),
            int(t_str[4:6]),
        )
        out.append(
            {
                "role": role,
                "repo": repo,
                "startedMs": dt.timestamp() * 1000.0,
                "file": fname,
                "json": _read_json(ticket_path / fname),
            }
        )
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


def _headless_agents(
    wt: str,
    results: list[dict[str, Any]],
    procs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    projects_dir = home_dir() / ".claude" / "projects"
    proj_dir = projects_dir / _slug(wt)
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
            cands = [
                x
                for x in items
                if not (x.get("json") or {}).get("session_id")
                and abs(x["startedMs"] - ref_ms) < 180_000
            ]
            if not cands:
                return None
            return min(cands, key=lambda x: abs(x["startedMs"] - ref_ms))

        r = (
            next(
                (
                    x
                    for x in results
                    if (x.get("json") or {}).get("session_id")
                    and x["json"]["session_id"] == t.get("sessionId")
                ),
                None,
            )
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
        result_obj = (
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
        out.append(
            _summary(
                t,
                {
                    "kind": "headless",
                    "role": role,
                    "worktree": wt,
                    "pid": proc["pid"] if (live and proc) else None,
                    "status": _status_of(result=r_json, live=live),
                    "result": result_obj,
                },
            )
        )

    for sub_id in _ls(proj_dir):
        sub_dir = proj_dir / sub_id / "subagents"
        for fname in (f for f in _ls(sub_dir) if f.endswith(".jsonl")):
            t = read_transcript(sub_dir / fname)
            meta = _read_json(sub_dir / f"{fname[:-6]}.meta.json") or {}
            if t:
                out.append(
                    _summary(
                        t,
                        {
                            "kind": "subagent",
                            "role": f"{roles.get(sub_id, 'agent')} › {meta.get('agentType') or 'subagent'}",
                            "description": meta.get("description"),
                            "worktree": wt,
                            "coveredByParent": sub_id in finished,
                            "status": _status_of(
                                live=(now - float(t.get("mtimeMs") or 0)) < LIVE_MS,
                                finished=bool(meta.get("finished")),
                            ),
                        },
                    )
                )
    return out


def _scan_main_sessions(worktree_root: str) -> dict[str, Any]:
    now = _now_ms()
    cur_home = str(home_dir())
    if (
        (now - _scan_cache["at"]) < 3000
        and _scan_cache["root"] == worktree_root
        and _scan_cache["home"] == cur_home
    ):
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
                    candidates.append(
                        {"tp": tp, "meta": _read_json(sub / g) or {}, "parent": fname}
                    )

    coord_ids = {t.get("sessionId") for t in sessions if t.get("sessionId")}
    subagents: list[dict[str, Any]] = []
    for c in candidates:
        agent_type = str((c["meta"] or {}).get("agentType") or "")
        if not agent_type.startswith("slipway-") and c["parent"] not in coord_ids:
            continue
        t = read_transcript(c["tp"])
        if t:
            subagents.append({"t": t, "meta": c["meta"], "parent": c["parent"]})

    _scan_cache.update(
        {
            "at": now,
            "root": worktree_root,
            "home": cur_home,
            "sessions": sessions,
            "subagents": subagents,
        }
    )
    return _scan_cache


def _guard_log() -> list[dict[str, Any]]:
    f = slipway_dir() / "guard.log"
    if not f.is_file():
        return []
    try:
        size = f.stat().st_size
        length = min(size, 400_000)
        with f.open("rb") as fh:
            if size > length:
                fh.seek(size - length)
            raw = fh.read(length).decode("utf-8", errors="replace")
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for line in raw.splitlines()[-1000:]:
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                out.append(obj)
        except ValueError:
            continue
    return out


def _created_at(key: str) -> str | None:
    try:
        st = (slipway_dir() / key).stat()
        ts = getattr(st, "st_birthtime", None) or st.st_ctime
        return (
            datetime.datetime.fromtimestamp(ts, tz=datetime.UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )
    except OSError:
        return None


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
    all_result_jsons = [r["json"] for rs in results_by_key.values() for r in rs]
    rates = learn_rates(all_result_jsons)
    stop = (sdir / "STOP").exists()
    now = _now_ms()
    tickets: list[dict[str, Any]] = []

    for key in keys:
        tdir_root = sdir / key
        ticket_stopped = (tdir_root / "STOP").exists()
        ctrl = control(key) if control else None
        state = _read_json(tdir_root / "state.json")
        if not isinstance(state, dict):
            if (ctrl and ctrl.get("run")) or (tdir_root / "log.md").exists():
                state = {"main": key, "stage": "intake"}
            else:
                continue

        sub_keys = {key} | {
            str(s.get("key")) for s in (state.get("subtasks") or []) if isinstance(s, dict) and s.get("key")
        }
        results = results_by_key.get(key, [])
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
            prs_list = []
            if repo in repo_dirs:
                for base, pr_num in prs_map.items():
                    if pr_num:
                        prs_list.append({"base": base, **_pr_info(repo_dirs[repo], int(pr_num))})
            repos[repo] = {
                "branch": w.get("branch"),
                "worktree": wt,
                "rounds": w.get("rounds") or {},
                "git": _git_info(wt, cfg["mergeTarget"]) if (wt and Path(wt).is_dir()) else None,
                "prs": prs_list,
            }
            if wt:
                wt_repo = Path(wt).parent.name
                agents.extend(
                    _headless_agents(wt, [r for r in results if r["repo"] == wt_repo], procs)
                )

        registered_raw = _read_json(tdir_root / "sessions.json")
        registered = set(registered_raw) if isinstance(registered_raw, list) else set()
        coordinators: set[str] = set()
        ctrl_sid = ((ctrl or {}).get("run") or {}).get("sessionId")
        for t in main["sessions"]:
            t_keys = t.get("keys") or set()
            t_sid = t.get("sessionId")
            if any(k in sub_keys for k in t_keys) or (t_sid and t_sid in registered):
                if t_sid:
                    coordinators.add(t_sid)
                ended = bool(t_sid and t_sid in registered and ctrl_sid != t_sid)
                working = (
                    (not ended)
                    and bool(t.get("busy"))
                    and (now - float(t.get("mtimeMs") or 0)) < BUSY_MAX_MS
                )
                extra: dict[str, Any] = {
                    "kind": "coordinator",
                    "role": "coordinator",
                    "status": "running" if working else "idle",
                }
                if ended:
                    extra["pending"] = None
                agents.append(_summary(t, extra))

        tdir = tdir_root / "transcripts"
        for fname in (f for f in _ls(tdir) if f.endswith(".ndjson")):
            t = read_transcript(tdir / fname)
            if not t or (not t.get("prompt") and not t.get("events")):
                continue
            live = (now - float(t.get("mtimeMs") or 0)) < LIVE_MS
            matched_prefix = next(
                (rt for rt in ("cursor", "ollama", "codex", "gemini") if fname.startswith(f"{rt}-")),
                None,
            )
            if matched_prefix:
                agents.append(
                    _summary(
                        t,
                        {
                            "kind": "coordinator",
                            "role": "coordinator",
                            "runtime": matched_prefix,
                            "status": "running" if (live and t.get("busy")) else "idle",
                        },
                    )
                )
                continue
            target_json = f"{fname[:-7]}.json"
            r = next((x for x in results if x["file"] == target_json), None)
            t_cwd = t.get("cwd")
            proc = next(
                (
                    p
                    for p in procs
                    if r
                    and p["role"] == r["role"]
                    and t_cwd
                    and os.path.realpath(p["worktree"]) == os.path.realpath(t_cwd)
                ),
                None,
            )
            r_json = r.get("json") if r else None
            res_obj = (
                {
                    "is_error": r_json.get("is_error"),
                    "subtype": r_json.get("subtype"),
                    "cost": None,
                    "turns": None,
                    "durationMs": r_json.get("duration_ms"),
                    "text": str(r_json.get("result") or "")[:6000],
                }
                if r_json
                else None
            )
            fallback_role = re.sub(r"-[^-]+-\d{8}-\d{6}\.ndjson$", "", fname)
            agents.append(
                _summary(
                    t,
                    {
                        "kind": "headless",
                        "role": r["role"] if r else fallback_role,
                        "runtime": "cursor",
                        "worktree": t_cwd,
                        "pid": proc["pid"] if proc else None,
                        "status": _status_of(result=r_json, live=live or (proc is not None)),
                        "result": res_obj,
                    },
                )
            )

        for entry in main["subagents"]:
            t = entry["t"]
            meta = entry["meta"]
            parent = entry["parent"]
            t_keys = t.get("keys") or set()
            t_mentions = t.get("mentions") or set()
            ours = any(k in sub_keys for k in (t_keys | t_mentions)) or (
                not t_keys and not t_mentions and parent in coordinators
            )
            if ours:
                agents.append(
                    _summary(
                        t,
                        {
                            "kind": "subagent",
                            "role": meta.get("agentType") or "subagent",
                            "description": meta.get("description"),
                            "status": _status_of(
                                live=(now - float(t.get("mtimeMs") or 0)) < LIVE_MS,
                                finished=bool(meta.get("finished")),
                            ),
                        },
                    )
                )

        agents.sort(key=lambda a: str(a.get("lastAt") or ""), reverse=True)
        transcripts_by_idx = [
            read_transcript(_agents_by_id[a["id"]]) if a["id"] in _agents_by_id else None
            for a in agents
        ]
        session_ids = {
            tr.get("sessionId") for tr in transcripts_by_idx if tr and tr.get("sessionId")
        }

        log_path = tdir_root / "log.md"
        log_entries: list[dict[str, Any]] = []
        if log_path.is_file():
            raw_lines = [
                ln for ln in log_path.read_text(encoding="utf-8", errors="replace").splitlines() if ln
            ][-200:]
            for ln in raw_lines:
                lm = _LOG_LINE_RE.match(ln)
                log_entries.append({"ts": lm.group(1), "text": lm.group(2)} if lm else {"ts": None, "text": ln})

        headless_cost = sum(
            float((r.get("json") or {}).get("total_cost_usd") or 0) for r in results
        )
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
        last_at = max(last_candidates) if last_candidates else None

        ticket_guard = [
            g
            for g in guard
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
            "lastAt": last_at,
            "createdAt": _created_at(key),
        }
        ticket["attention"] = [
            {**item, "key": key} for item in ticket_attention(ticket, stop=False, now_ms=now)
        ]
        ticket["headline"] = headline(ticket, ticket["attention"])
        tickets.append(ticket)

    tickets.sort(key=lambda t: str(t.get("lastAt") or ""), reverse=True)

    attention: list[dict[str, Any]] = []
    if stop:
        attention.append(
            {
                "level": "blocked",
                "title": "The emergency brake is on: every agent on this machine is stopped",
                "command": "rm ~/.slipway/STOP",
                "hint": f"Remove the file in a terminal to continue. {APP_NAME} has no button for it on purpose.",
            }
        )
    for t in tickets:
        attention.extend(t["attention"])
    level_rank = {lvl: idx for idx, lvl in enumerate(LEVEL_ORDER)}
    attention.sort(key=lambda item: level_rank.get(str(item.get("level") or ""), 99))

    open_tickets = [t for t in tickets if t.get("stage") != "merged"]
    all_prs = [
        p
        for t in tickets
        for w in (t.get("work") or {}).values()
        for p in (w.get("prs") or [])
    ]
    kpis = {
        "inFlight": len(open_tickets),
        "merged": len(tickets) - len(open_tickets),
        "running": sum(
            1 for t in tickets for a in t["agents"] if a.get("status") == "running"
        ),
        "needsYou": sum(1 for item in attention if item.get("level") in ("you", "blocked")),
        "spend": sum(float(((t.get("effort") or {}).get("cost") or {}).get("total") or 0) for t in tickets),
        "activeMs": sum(int(((t.get("effort") or {}).get("time") or {}).get("activeMs") or 0) for t in tickets),
        "agents": sum(len(t["agents"]) for t in tickets),
        "commits": sum(
            len(((w.get("git") or {}).get("commits")) or [])
            for t in tickets
            for w in (t.get("work") or {}).values()
        ),
        "prsOpen": sum(1 for p in all_prs if p.get("state") == "OPEN"),
    }

    return {
        "now": _iso_now(),
        "stop": stop,
        "config": cfg,
        "tickets": tickets,
        "attention": attention,
        "kpis": kpis,
        "running": [
            {"key": t["key"], "id": a["id"], "role": a["role"]}
            for t in tickets
            for a in t["agents"]
            if a.get("status") == "running"
        ],
        "guard": guard[-50:],
    }


def agent(agent_id: str, since_index: int = 0) -> dict[str, Any] | None:
    """Return full parsed transcript for a discovered agent ID."""
    path_str = _agents_by_id.get(agent_id)
    if not path_str:
        return None
    t = read_transcript(path_str)
    if not t:
        return None
    events = [{"i": idx, **ev} for idx, ev in enumerate(t.get("events") or [])]
    start = max(since_index, len(events) - 1500)
    home_str = str(home_dir())
    disp_path = path_str.replace(home_str, "~", 1) if path_str.startswith(home_str) else path_str
    return {
        "id": agent_id,
        "path": disp_path,
        "sessionId": t.get("sessionId"),
        "cwd": t.get("cwd"),
        "title": t.get("title"),
        "model": t.get("model"),
        "prompt": t.get("prompt"),
        "startedAt": t.get("firstTs"),
        "lastAt": t.get("lastTs"),
        "counts": t.get("counts"),
        "tokens": t.get("tokens"),
        "todos": t.get("todos"),
        "total": len(events),
        "events": events[max(0, start) :],
    }

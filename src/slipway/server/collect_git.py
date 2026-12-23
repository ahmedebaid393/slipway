"""Background-cached process, git, PR, and ticket metadata collectors."""

from __future__ import annotations

import datetime
import json
import re
from typing import Any

from slipway import PR_MARKER
from slipway.config import slipway_dir
from slipway.keys import key_src, project
from slipway.server.collect_cache import _cached_callable, _cached_cmd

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
_PS_LINE_RE = re.compile(r"^(\d+)\s+(\S+)\s+(.*)$")
_SLIPWAY_REPLY_RE = re.compile(rf"^(?:🤖\s*)?{re.escape(PR_MARKER)}")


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

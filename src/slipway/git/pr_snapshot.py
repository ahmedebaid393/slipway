"""GitHub PR snapshot and change-event diffing.

Replaces skills/slipway/scripts/pr-snapshot.sh.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from slipway import SlipwayError
from slipway.config import get_config, is_repo, repo_path, slipway_dir
from slipway.git.pr_threads import (
    _gh_call,
    is_agent_reply,
    list_pr_comments,
    list_review_threads,
)
from slipway.keys import is_real_ticket
from slipway.state import read_state, utc_now

_FAIL_CONCLUSIONS = frozenset(
    {"FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"}
)
_ACTIONS_RUN_RE = re.compile(r"/actions/runs/(\d+)")


def pr_snapshot(repo: str, key: str, *, save: bool = True) -> dict[str, Any]:
    """Snapshot a ticket's PRs for `repo`, diff against prior snapshot, and emit change events."""
    if not is_real_ticket(key):
        raise SlipwayError(f"pr-snapshot: bad key {key}", code=400)
    cfg = get_config()
    if not is_repo(repo, cfg):
        raise SlipwayError(f"pr-snapshot: unknown repo {repo}", code=400)
    src = repo_path(repo, cfg)
    if not src or not Path(src).is_dir():
        raise SlipwayError(f"pr-snapshot: missing repo path for {repo}", code=404)

    state = read_state(key)
    if state is None:
        raise SlipwayError(f"pr-snapshot: no state for {key}", code=404)

    work_repo = (state.get("work") or {}).get(repo) or {}
    prs_map = work_repo.get("prs") if isinstance(work_repo.get("prs"), dict) else {}

    prs_out: dict[str, dict[str, Any]] = {}
    open_nums: list[int] = []

    for base in cfg["targets"]:
        raw_num = prs_map.get(base)
        if not raw_num:
            continue
        pr_num = int(raw_num)
        raw = _gh_call(
            src,
            [
                "pr",
                "view",
                str(pr_num),
                "--json",
                "number,state,mergeable,reviewDecision,headRefOid,statusCheckRollup",
            ],
        )
        j = json.loads(raw)
        failing: list[dict[str, Any]] = []
        for check in j.get("statusCheckRollup") or []:
            if not isinstance(check, dict):
                continue
            status = check.get("status") or "COMPLETED"
            concl = check.get("conclusion") or check.get("state") or "SUCCESS"
            if status == "COMPLETED" and concl in _FAIL_CONCLUSIONS:
                url = str(check.get("detailsUrl") or check.get("targetUrl") or "")
                m = _ACTIONS_RUN_RE.search(url)
                failing.append(
                    {
                        "name": check.get("name") or check.get("context"),
                        "url": url,
                        "runId": m.group(1) if m else None,
                    }
                )
        entry = {
            "number": j.get("number"),
            "base": base,
            "state": j.get("state"),
            "mergeable": j.get("mergeable"),
            "reviewDecision": j.get("reviewDecision"),
            "head": j.get("headRefOid"),
            "failing": failing,
        }
        prs_out[base] = entry
        if entry["state"] == "OPEN":
            open_nums.append(pr_num)

    threads = list_review_threads(src, open_nums) if open_nums else []
    waiting: list[dict[str, Any]] = []
    for th in threads:
        nodes = (th.get("comments") or {}).get("nodes") or []
        last_node = nodes[-1] if nodes else {}
        if not is_agent_reply(last_node.get("body")):
            waiting.append(
                {
                    "id": th.get("id"),
                    "pr": th.get("pr"),
                    "last": last_node.get("databaseId"),
                }
            )

    comments_full = list_pr_comments(src, open_nums) if open_nums else []
    comments_brief = [{"id": c["id"], "pr": c["pr"], "author": c["author"]} for c in comments_full]

    prev_path = slipway_dir() / key / f"watch-{repo}.json"
    try:
        old = json.loads(prev_path.read_text(encoding="utf-8"))
        if not isinstance(old, dict):
            old = {}
    except (OSError, ValueError):
        old = {}

    now = utc_now()
    snap = {
        "repo": repo,
        "at": now,
        "prs": prs_out,
        "waiting": waiting,
        "comments": comments_brief,
    }

    old_prs = old.get("prs") if isinstance(old.get("prs"), dict) else {}
    mt = cfg["mergeTarget"]
    events: list[dict[str, Any]] = []

    mt_pr = prs_out.get(mt)
    if mt_pr and mt_pr.get("state") != "OPEN":
        events.append({"type": "main_closed", "pr": mt_pr["number"], "state": mt_pr["state"]})

    for base, p in prs_out.items():
        old_p = old_prs.get(base) if isinstance(old_prs.get(base), dict) else {}
        old_failing_names = {f.get("name") for f in (old_p.get("failing") or []) if isinstance(f, dict)}
        for f in p["failing"]:
            if old_p.get("head") != p.get("head") or f.get("name") not in old_failing_names:
                events.append(
                    {
                        "type": "check_failed",
                        "pr": p["number"],
                        "base": base,
                        "name": f["name"],
                        "runId": f["runId"],
                        "url": f["url"],
                    }
                )
        if p.get("mergeable") == "CONFLICTING" and (
            old_p.get("mergeable") != "CONFLICTING" or old_p.get("head") != p.get("head")
        ):
            events.append({"type": "conflict", "pr": p["number"], "base": base})

        prev_dec = old_p.get("reviewDecision")
        cur_dec = p.get("reviewDecision")
        if cur_dec != (prev_dec if prev_dec is not None else cur_dec) and cur_dec in (
            "APPROVED",
            "CHANGES_REQUESTED",
        ):
            events.append(
                {
                    "type": "review_decision",
                    "pr": p["number"],
                    "base": base,
                    "from": prev_dec,
                    "to": cur_dec,
                }
            )

    old_waiting_pairs = {
        (w.get("id"), w.get("last"))
        for w in (old.get("waiting") or [])
        if isinstance(w, dict)
    }
    pr_to_base = {p["number"]: base for base, p in prs_out.items()}

    new_threads_by_pr: dict[int, list[Any]] = {}
    for w in waiting:
        if (w.get("id"), w.get("last")) not in old_waiting_pairs:
            new_threads_by_pr.setdefault(w["pr"], []).append(w["id"])
    for pr_num, ids in new_threads_by_pr.items():
        events.append({"type": "threads", "pr": pr_num, "ids": ids, "base": pr_to_base.get(pr_num)})

    old_comment_ids = {c.get("id") for c in (old.get("comments") or []) if isinstance(c, dict)}
    new_comments_by_pr: dict[int, list[Any]] = {}
    for c in comments_brief:
        if c.get("id") not in old_comment_ids:
            new_comments_by_pr.setdefault(c["pr"], []).append(c["id"])
    for pr_num, ids in new_comments_by_pr.items():
        events.append({"type": "comments", "pr": pr_num, "ids": ids, "base": pr_to_base.get(pr_num)})

    if save:
        prev_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = prev_path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(snap, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, prev_path)

    return {"repo": repo, "at": now, "prs": prs_out, "events": events}

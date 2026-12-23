"""GitHub PR snapshot, review-thread listing/replying, and reviewer comment queries.

Replaces skills/slipway/scripts/pr-snapshot.sh, review-threads.sh, and pr-comments.sh.
Never resolves review threads (only humans resolve threads on GitHub).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from slipway import PR_MARKER, SlipwayError
from slipway.config import get_config, is_repo, repo_path, slipway_dir
from slipway.keys import is_real_ticket
from slipway.state import read_state, utc_now

_LEGACY_MARKER = "🤖 slipway:"
_REPORT_MARKER = "<!-- slipway-review-report -->"
_FAIL_CONCLUSIONS = frozenset(
    {"FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"}
)
_ACTIONS_RUN_RE = re.compile(r"/actions/runs/(\d+)")

_THREADS_QUERY = """
query($owner:String!,$name:String!,$pr:Int!){
  repository(owner:$owner,name:$name){
    pullRequest(number:$pr){
      reviewThreads(first:100){
        nodes{
          id isResolved isOutdated path line
          comments(first:50){
            nodes{databaseId author{login} body createdAt}
          }
        }
      }
    }
  }
}
"""

_REPLY_MUTATION = """
mutation($tid:ID!,$body:String!){
  addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:$tid,body:$body}){
    comment{url}
  }
}
"""


def is_agent_reply(body: Any) -> bool:
    """Return True if a PR comment/reply was authored by Slipway."""
    text = str(body or "")
    return text.startswith((PR_MARKER, _LEGACY_MARKER))


def _run_gh(cwd: str | Path, args: list[str], *, timeout: int = 30) -> str:
    res = subprocess.run(
        ["gh", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        shell=False,
    )
    if res.returncode != 0:
        raise SlipwayError(res.stderr.strip() or f"gh {' '.join(args[:2])} failed", code=502)
    return res.stdout


def _repo_owner_name(repo_dir: str | Path) -> tuple[str, str]:
    raw = _run_gh(repo_dir, ["repo", "view", "--json", "owner,name"])
    data = json.loads(raw)
    return str(data["owner"]["login"]), str(data["name"])


def list_review_threads(repo_dir: str | Path, pr_numbers: list[int]) -> list[dict[str, Any]]:
    """Return all unresolved review threads across `pr_numbers` in `repo_dir`."""
    if not pr_numbers:
        return []
    owner, name = _repo_owner_name(repo_dir)
    out: list[dict[str, Any]] = []
    for pr in pr_numbers:
        raw = _run_gh(
            repo_dir,
            [
                "api",
                "graphql",
                "-F",
                f"owner={owner}",
                "-F",
                f"name={name}",
                "-F",
                f"pr={int(pr)}",
                "-f",
                f"query={_THREADS_QUERY}",
            ],
        )
        data = json.loads(raw)
        nodes = (
            data.get("data", {})
            .get("repository", {})
            .get("pullRequest", {})
            .get("reviewThreads", {})
            .get("nodes")
            or []
        )
        for node in nodes:
            if isinstance(node, dict) and not node.get("isResolved"):
                out.append({**node, "pr": int(pr)})
    return out


def reply_review_thread(repo_dir: str | Path, thread_id: str, body: str) -> str:
    """Post a reply to a PR review thread (never resolves it). Returns the new comment URL."""
    raw = _run_gh(
        repo_dir,
        [
            "api",
            "graphql",
            "-F",
            f"tid={thread_id}",
            "-F",
            f"body={body}",
            "-f",
            f"query={_REPLY_MUTATION}",
        ],
    )
    data = json.loads(raw)
    return str(
        data.get("data", {})
        .get("addPullRequestReviewThreadReply", {})
        .get("comment", {})
        .get("url")
        or ""
    )


def list_pr_comments(repo_dir: str | Path, pr_numbers: list[int]) -> list[dict[str, Any]]:
    """Return top-level human reviewer comments posted after Slipway's last reply on each PR."""
    if not Path(repo_dir).is_dir() or not pr_numbers:
        return []
    me = get_config().get("ghUser") or ""
    out: list[dict[str, Any]] = []

    for pr in pr_numbers:
        raw = _run_gh(
            repo_dir,
            ["api", f"repos/{{owner}}/{{repo}}/issues/{int(pr)}/comments", "--paginate"],
        )
        # --paginate may emit concatenated JSON arrays when paginated
        comments: list[dict[str, Any]] = []
        dec = json.JSONDecoder()
        idx = 0
        s = raw.strip()
        while idx < len(s):
            obj, end = dec.raw_decode(s, idx)
            if isinstance(obj, list):
                comments.extend(x for x in obj if isinstance(x, dict))
            idx = end
            while idx < len(s) and s[idx].isspace():
                idx += 1

        comments.sort(key=lambda c: str(c.get("created_at") or ""))
        last_reply = ""
        for c in comments:
            if is_agent_reply(c.get("body")):
                last_reply = max(last_reply, str(c.get("created_at") or ""))

        for c in comments:
            user = c.get("user") if isinstance(c.get("user"), dict) else {}
            body = str(c.get("body") or "")
            created_at = str(c.get("created_at") or "")
            if (
                user.get("type") != "Bot"
                and user.get("login") != me
                and not is_agent_reply(body)
                and not body.startswith(_REPORT_MARKER)
                and created_at > last_reply
            ):
                out.append(
                    {
                        "id": c.get("id"),
                        "pr": int(pr),
                        "author": user.get("login"),
                        "at": created_at,
                        "url": c.get("html_url"),
                        "body": body,
                    }
                )
    return out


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
        raw = _run_gh(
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

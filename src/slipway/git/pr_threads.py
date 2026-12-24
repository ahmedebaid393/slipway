"""GitHub PR review-thread listing/replying and top-level reviewer comment queries.

Replaces skills/slipway/scripts/review-threads.sh and pr-comments.sh.
Never resolves review threads (only humans resolve threads on GitHub).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from slipway import PR_MARKER, SlipwayError
from slipway.config import get_config

_LEGACY_MARKER = "🤖 slipway:"
_REPORT_MARKER = "<!-- slipway-review-report -->"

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


def _gh_call(cwd: str | Path, args: list[str], *, timeout: int = 30) -> str:
    from slipway.git import pr as pr_facade

    fn = getattr(pr_facade, "_run_gh", _run_gh)
    return fn(cwd, args, timeout=timeout)


def _repo_owner_name(repo_dir: str | Path) -> tuple[str, str]:
    raw = _gh_call(repo_dir, ["repo", "view", "--json", "owner,name"])
    data = json.loads(raw)
    return str(data["owner"]["login"]), str(data["name"])


def list_review_threads(repo_dir: str | Path, pr_numbers: list[int]) -> list[dict[str, Any]]:
    """Return all unresolved review threads across `pr_numbers` in `repo_dir`."""
    if not pr_numbers:
        return []
    owner, name = _repo_owner_name(repo_dir)
    out: list[dict[str, Any]] = []
    for pr in pr_numbers:
        raw = _gh_call(
            repo_dir,
            [
                "api",
                "graphql",
                "-f",
                f"owner={owner}",
                "-f",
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
    raw = _gh_call(
        repo_dir,
        [
            "api",
            "graphql",
            "-f",
            f"tid={thread_id}",
            "-f",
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
        raw = _gh_call(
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

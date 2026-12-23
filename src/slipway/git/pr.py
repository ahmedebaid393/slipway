"""GitHub PR snapshot, review-thread listing/replying, and reviewer comment queries.

Replaces skills/slipway/scripts/pr-snapshot.sh, review-threads.sh, and pr-comments.sh.
Never resolves review threads (only humans resolve threads on GitHub).
"""

from __future__ import annotations

from slipway.git.pr_snapshot import _ACTIONS_RUN_RE, _FAIL_CONCLUSIONS, pr_snapshot
from slipway.git.pr_threads import (
    _LEGACY_MARKER,
    _REPLY_MUTATION,
    _REPORT_MARKER,
    _THREADS_QUERY,
    _repo_owner_name,
    _run_gh,
    is_agent_reply,
    list_pr_comments,
    list_review_threads,
    reply_review_thread,
)

__all__ = [
    "_ACTIONS_RUN_RE",
    "_FAIL_CONCLUSIONS",
    "_LEGACY_MARKER",
    "_REPLY_MUTATION",
    "_REPORT_MARKER",
    "_THREADS_QUERY",
    "_repo_owner_name",
    "_run_gh",
    "is_agent_reply",
    "list_pr_comments",
    "list_review_threads",
    "pr_snapshot",
    "reply_review_thread",
]

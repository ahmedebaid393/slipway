"""Pure JQL builders, PreToolUse guard hook, and ticket line/JSON parsers for Jira & GitHub."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from slipway.config import get_config, slipway_dir
from slipway.keys import project as active_project

TOOL = "mcp__atlassian__searchJiraIssuesUsingJql"

CURSOR_PERMISSIONS: dict[str, list[str]] = {
    "allow": [
        f"Mcp(atlassian:{t})"
        for t in ("getAccessibleAtlassianResources", "searchJiraIssuesUsingJql")
    ],
    "deny": [
        *[
            f"Mcp(atlassian:{t})"
            for t in (
                "addGraphContext",
                "addOrEditJiraIssueComment",
                "createConfluenceContent",
                "createJiraIssue",
                "editJiraIssue",
                "executeDestructive",
                "executeWrite",
                "transitionJiraIssue",
                "updateConfluenceContent",
            )
        ],
        "Shell(*)",
        "Write(**)",
    ],
}

_CLEAN_ENV_RE = re.compile(r"^(CLAUDE|CLAUDECODE|ANTHROPIC_)")


def _clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not _CLEAN_ENV_RE.match(k)}


def jql(proj: str | None = None) -> str:
    """Return the forced JQL query for the configured Jira project."""
    p = proj or active_project()
    return f"assignee = currentUser() AND project = {p} AND statusCategory != Done ORDER BY updated DESC"


def query_description() -> str:
    """Return human-readable tracker query string (gh command or JQL)."""
    tracker = get_config()["tracker"]
    if tracker["type"] == "github":
        return f"gh issue list --repo {tracker.get('repo')} --assignee @me --state open"
    return jql(tracker.get("project"))


# Legacy alias matching jira.mjs `query_()`
query_ = query_description


def lookup_dir() -> Path:
    """Return the isolated read-only Cursor workspace for Jira lookup (`~/.slipway/jira-lookup`)."""
    return slipway_dir() / "jira-lookup"


def parse_jira_lines(text: str, *, proj: str | None = None) -> list[dict[str, str]]:
    """Parse untrusted `KEY<TAB>type<TAB>status<TAB>summary` lines into ticket dicts."""
    p = proj or active_project()
    key_re = re.compile(rf"^{re.escape(p)}-\d{{1,6}}$")
    out: list[dict[str, str]] = []
    for line in str(text or "").splitlines():
        parts = line.strip().split("\t")
        if len(parts) < 4:
            continue
        key, issue_type, status = parts[0], parts[1], parts[2]
        rest = parts[3:]
        if not key_re.fullmatch(key) or not rest:
            continue
        out.append(
            {
                "key": key,
                "type": str(issue_type)[:40],
                "status": str(status)[:40],
                "summary": " ".join(rest)[:200],
            }
        )
    return out[:25]


# Legacy alias
parse = parse_jira_lines


def parse_gh_issues(raw_json: str) -> list[dict[str, str]]:
    """Parse `gh issue list --json number,title,labels,state` output into ticket dicts."""
    try:
        items = json.loads(raw_json)
    except ValueError as exc:
        raise RuntimeError("could not read the gh answer") from exc
    if not isinstance(items, list):
        return []
    out: list[dict[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        num = item.get("number")
        if not isinstance(num, int) or isinstance(num, bool):
            continue
        labels = item.get("labels")
        first_label = (
            labels[0].get("name")
            if isinstance(labels, list) and labels and isinstance(labels[0], dict)
            else None
        )
        out.append(
            {
                "key": f"GH-{num}",
                "type": str(first_label or "Issue")[:40],
                "status": str(item.get("state") or "OPEN")[:40],
                "summary": str(item.get("title") or "")[:200],
            }
        )
    return out[:25]


# Legacy alias
parse_gh = parse_gh_issues


def _forced_input(tool_input: dict[str, Any] | None, *, proj: str | None = None) -> dict[str, Any]:
    return {
        **(tool_input or {}),
        "jql": jql(proj),
        "maxResults": 25,
        "fields": ["summary", "issuetype", "status"],
    }


async def only_the_search(
    hook_input: dict[str, Any],
    tool_use_id: str | None = None,
    context: Any = None,
) -> dict[str, Any]:
    """PreToolUse hook permitting ONLY `mcp__atlassian__searchJiraIssuesUsingJql` with forced JQL."""
    tool_name = hook_input.get("tool_name")
    if tool_name == TOOL:
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow",
                "updatedInput": _forced_input(hook_input.get("tool_input")),
            }
        }
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": "this run may only search your Jira tickets",
        }
    }

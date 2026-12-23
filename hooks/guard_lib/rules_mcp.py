"""MCP/Atlassian tool rules for slipway-guard."""
from __future__ import annotations

import re
from typing import Any

from .output import decide


def check_atlassian(tool: str, tin: dict[str, Any]) -> None:
    if tool.endswith("executeDestructive"):
        decide("deny", "destructive Atlassian operations are never allowed")
    fmt = tin.get("contentFormat")
    has_desc = "description" in tin or "description" in (tin.get("fields") or {})
    if tool.endswith(("createJiraIssue", "editJiraIssue")) and has_desc and fmt != "html":
        decide("deny", "Jira descriptions must be written with contentFormat: html (markdown flattens the template)")
    if tool.endswith("transitionJiraIssue") and re.search(
        r"done|closed|resolved", str(tin.get("transitionName", "")), re.IGNORECASE
    ):
        decide("ask", "moving a ticket to Done is your manual step")

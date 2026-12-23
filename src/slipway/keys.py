"""Ticket-key rules derived dynamically from tracker configuration in ~/.claude/slipway.json.

SBX-<n> denotes rehearsal/sandbox tickets that never touch an external tracker.
"""

from __future__ import annotations

import re

from slipway.config import get_config


def project() -> str:
    """Return the active tracker project prefix (Jira project key, default PROJ; GH for GitHub)."""
    return str(get_config()["tracker"]["project"])


def key_src(proj: str | None = None) -> str:
    """Regex fragment matching any valid Slipway ticket key (real or sandbox)."""
    p = proj or project()
    return f"(?:{re.escape(p)}|SBX)-\\d+"


def key_re(proj: str | None = None) -> re.Pattern[str]:
    """Compiled regex matching a full valid Slipway ticket key (real or sandbox)."""
    return re.compile(f"^{key_src(proj)}$")


def ticket_re(proj: str | None = None) -> re.Pattern[str]:
    """Compiled regex matching a real (non-sandbox) ticket key."""
    p = proj or project()
    return re.compile(f"^{re.escape(p)}-\\d+$")


def branch_re(proj: str | None = None) -> re.Pattern[str]:
    """Compiled regex matching a valid Slipway feature/fix branch name."""
    p = proj or project()
    return re.compile(f"^(fix|feat)/{re.escape(p)}-\\d+$")


def key_any(proj: str | None = None) -> re.Pattern[str]:
    """Compiled regex finding every ticket key inside arbitrary text."""
    return re.compile(rf"\b{key_src(proj)}\b")


def is_valid_key(key: str | None, proj: str | None = None) -> bool:
    return bool(key and key_re(proj).fullmatch(key))


def is_real_ticket(key: str | None, proj: str | None = None) -> bool:
    return bool(key and ticket_re(proj).fullmatch(key))


def is_sandbox_key(key: str | None) -> bool:
    return bool(key and re.fullmatch(r"^SBX-\d+$", key))


def is_valid_branch(branch: str | None, proj: str | None = None) -> bool:
    return bool(branch and branch_re(proj).fullmatch(branch))


def extract_keys(text: str | None, proj: str | None = None) -> list[str]:
    """Extract unique ticket keys from text in order of first appearance."""
    if not text:
        return []
    seen: list[str] = []
    for match in key_any(proj).findall(text):
        if match not in seen:
            seen.append(match)
    return seen

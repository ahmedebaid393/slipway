"""Per-ticket, per-repo fix round limits (~/.slipway/<KEY>/state.json + override.json).

Enforces configured limits.<kind> (default 3) plus user-granted extra rounds in override.json.
Kinds: review, fixReview, ci, conflict.
"""

from __future__ import annotations

import json
from typing import Any

from slipway import SlipwayError
from slipway.config import REPO_NAME_RE, raw_config, slipway_dir
from slipway.keys import is_valid_key
from slipway.state import append_log, get_nested, read_state, set_nested, update_state

ROUND_KINDS: tuple[str, ...] = ("review", "fixReview", "ci", "conflict")
DEFAULT_ROUND_LIMIT = 3


class RoundLimitError(SlipwayError):
    """Raised when a ticket's fix-round allowance for a kind is exhausted (CLI exit 7)."""

    def __init__(self, key: str, repo: str, kind: str, count: int, allowed: int) -> None:
        msg = (
            f"slipway-rounds: {kind} round limit reached for {key}/{repo} "
            f"({count} of {allowed}). Set blocked (reason \"round limit: {kind}\") and stop. "
            "Only the user can allow one more round, in Slipway."
        )
        super().__init__(msg, code=409)
        self.key = key
        self.repo = repo
        self.kind = kind
        self.count = count
        self.allowed = allowed


def _validate_args(key: str, repo: str, kind: str) -> None:
    if not is_valid_key(key):
        raise SlipwayError(f"invalid ticket key: {key!r}", code=400)
    if not REPO_NAME_RE.fullmatch(repo):
        raise SlipwayError(f"invalid repo name: {repo!r}", code=400)
    if kind not in ROUND_KINDS:
        raise SlipwayError(f"kind must be one of {', '.join(ROUND_KINDS)}", code=400)


def read_override(key: str) -> dict[str, int]:
    if not is_valid_key(key):
        return {}
    path = slipway_dir() / key / "override.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {k: int(v) for k, v in data.items() if isinstance(v, (int, float))}
    except (OSError, ValueError, TypeError):
        pass
    return {}


def get_round_status(key: str, repo: str, kind: str) -> dict[str, Any]:
    """Inspect current count, base limit, extra overrides, and total allowance."""
    _validate_args(key, repo, kind)
    cfg = raw_config()
    limits = cfg.get("limits") if isinstance(cfg.get("limits"), dict) else {}
    raw_limit = limits.get(kind, DEFAULT_ROUND_LIMIT)
    limit = int(raw_limit) if isinstance(raw_limit, (int, float)) else DEFAULT_ROUND_LIMIT

    overrides = read_override(key)
    extra = int(overrides.get(kind, 0))
    st = read_state(key) or {}
    raw_count = get_nested(st, f"work.{repo}.rounds.{kind}", 0)
    count = int(raw_count) if isinstance(raw_count, (int, float)) else 0
    allowed = limit + extra

    return {
        "key": key,
        "repo": repo,
        "kind": kind,
        "count": count,
        "limit": limit,
        "extra": extra,
        "allowed": allowed,
        "available": count < allowed,
    }


def check_round(key: str, repo: str, kind: str) -> dict[str, Any]:
    """Check whether a round is available; raises RoundLimitError if exhausted."""
    info = get_round_status(key, repo, kind)
    if not info["available"]:
        raise RoundLimitError(key, repo, kind, info["count"], info["allowed"])
    return info


def take_round(key: str, repo: str, kind: str) -> dict[str, Any]:
    """Consume one round in state.json and log it; raises RoundLimitError if exhausted."""
    info = check_round(key, repo, kind)
    new_count = info["count"] + 1
    allowed = info["allowed"]

    def _inc(st: dict[str, Any]) -> dict[str, Any]:
        cur = get_nested(st, f"work.{repo}.rounds.{kind}", 0)
        cur_int = int(cur) if isinstance(cur, (int, float)) else 0
        if cur_int >= allowed:
            raise RoundLimitError(key, repo, kind, cur_int, allowed)
        return set_nested(st, f"work.{repo}.rounds.{kind}", cur_int + 1)

    update_state(key, _inc)
    append_log(key, kind, f"round {new_count} of {allowed} ({repo})")
    return {**info, "count": new_count, "available": new_count < allowed}

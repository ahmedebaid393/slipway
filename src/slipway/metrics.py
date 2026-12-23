"""Ticket metrics aggregator (~/.slipway/<KEY>/metrics.json).

Computes lead time, human interventions, headless & UI spend, fix rounds, continuations,
and blocked counts from state.json, log.md, and headless result JSONs.
"""

from __future__ import annotations

import datetime
import json
import os
import re
from pathlib import Path
from typing import Any

from slipway import SlipwayError
from slipway.config import slipway_dir
from slipway.keys import is_valid_key
from slipway.state import read_state, utc_now

_ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
_PR_RE = re.compile(r"(stage→|stage -> )(pr|in-review)|Z pr: pushed|\| pr \|")
_MERGED_RE = re.compile(r"(stage→|stage -> )merged|Z merge: merged")
_UI_PREFIX = r"(?:Slipway|slipway-ui):"
_GATES_RE = re.compile(rf"{_UI_PREFIX} Gate \d+ .*(approved|changes requested|stopped)")
_ALLOWS_RE = re.compile(rf"{_UI_PREFIX} allowed ")
_ANSWERS_RE = re.compile(rf"{_UI_PREFIX} answered a question")
_UNBLOCK_RE = re.compile(rf"{_UI_PREFIX} unblocked")
_OVERRIDES_RE = re.compile(rf"{_UI_PREFIX} allowed one more")
_TAKEOVER_RE = re.compile(rf"{_UI_PREFIX} took over")
_RESUMED_RE = re.compile(rf"{_UI_PREFIX} ticket resumed")
_BLOCKED_RE = re.compile(r"(stage→|stage -> )blocked")
_RUNS_RE = re.compile(rf"{_UI_PREFIX} run (done|failed)")
_RUN_COST_LINE_RE = re.compile(rf"{_UI_PREFIX} run (done|failed|stopped)")
_USD_RE = re.compile(r"\(\$([0-9.]+)\)")


def _parse_iso(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        return datetime.datetime.fromisoformat(ts).timestamp()
    except ValueError:
        return None


def _hours_between(start: str | None, end: str | None) -> float | None:
    s = _parse_iso(start)
    e = _parse_iso(end)
    if s is None or e is None:
        return None
    return round((e - s) / 3600.0, 1)


def compute_metrics(key: str, *, write: bool = True) -> dict[str, Any]:
    """Compute metrics for `key` and optionally write ~/.slipway/<KEY>/metrics.json atomically."""
    if not is_valid_key(key):
        raise SlipwayError(f"invalid ticket key: {key!r}", code=400)
    d = slipway_dir() / key
    state = read_state(key)
    if state is None:
        raise SlipwayError(f"slipway-metrics: no state for {key}", code=404)

    log_path = d / "log.md"
    log_lines = (
        log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        if log_path.is_file()
        else []
    )

    def first_ts(pattern: re.Pattern[str] | None = None) -> str | None:
        for line in log_lines:
            if pattern is None or pattern.search(line):
                m = _ISO_RE.search(line)
                if m:
                    return m.group(0)
        return None

    def count_lines(pattern: re.Pattern[str]) -> int:
        return sum(1 for line in log_lines if pattern.search(line))

    started_at = first_ts(None)
    pr_at = first_ts(_PR_RE)
    merged_at = first_ts(_MERGED_RE)

    gates = count_lines(_GATES_RE)
    allows = count_lines(_ALLOWS_RE)
    answers = count_lines(_ANSWERS_RE)
    unblocks = count_lines(_UNBLOCK_RE)
    overrides = count_lines(_OVERRIDES_RE)
    takeovers = count_lines(_TAKEOVER_RE)
    resumes = count_lines(_RESUMED_RE)
    blocked = count_lines(_BLOCKED_RE)
    ui_runs = count_lines(_RUNS_RE)

    ui_usd = 0.0
    for line in log_lines:
        if _RUN_COST_LINE_RE.search(line):
            for m in _USD_RE.finditer(line):
                try:
                    ui_usd += float(m.group(1))
                except ValueError:
                    pass

    headless_runs = 0
    headless_usd = 0.0
    for path in sorted(d.glob("*.json")):
        if path.name in ("state.json", "metrics.json", "approvals.json", "pending.json", "override.json", "sessions.json"):
            continue
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(obj, dict) and isinstance(obj.get("total_cost_usd"), (int, float)):
            headless_runs += 1
            headless_usd += float(obj["total_cost_usd"])

    work = state.get("work") if isinstance(state.get("work"), dict) else {}
    rounds_map = {
        repo: (entry.get("rounds") if isinstance(entry, dict) and isinstance(entry.get("rounds"), dict) else {})
        for repo, entry in work.items()
    }
    continuations = sum(
        int(entry.get("continuations") or 0)
        for entry in work.values()
        if isinstance(entry, dict) and isinstance(entry.get("continuations"), (int, float))
    )

    metrics: dict[str, Any] = {
        "key": key,
        "computedAt": utc_now(),
        "leadTime": {
            "startedAt": started_at,
            "prAt": pr_at,
            "mergedAt": merged_at,
            "hoursToPr": _hours_between(started_at, pr_at),
            "hoursToMerged": _hours_between(started_at, merged_at),
        },
        "interventions": {
            "total": gates + allows + answers + unblocks + overrides + takeovers + resumes,
            "gateDecisions": gates,
            "allows": allows,
            "answers": answers,
            "unblocks": unblocks,
            "roundOverrides": overrides,
            "takeovers": takeovers,
            "resumes": resumes,
        },
        "cost": {
            "totalUsd": round(headless_usd + ui_usd, 2),
            "headlessUsd": round(headless_usd, 2),
            "headlessRuns": headless_runs,
            "uiUsd": round(ui_usd, 2),
            "uiRuns": ui_runs,
        },
        "rounds": rounds_map,
        "continuations": continuations,
        "blockedCount": blocked,
        "stage": state.get("stage"),
    }

    if write:
        target = d / "metrics.json"
        tmp = d / f"metrics.json.{os.getpid()}.tmp"
        tmp.write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, target)

    return metrics


def metrics_path(key: str) -> Path:
    if not is_valid_key(key):
        raise SlipwayError(f"invalid ticket key: {key!r}", code=400)
    return slipway_dir() / key / "metrics.json"

"""Per-ticket and per-run effort accounting: token breakdowns, learned cost rates, spend by phase, and active time.

Cost model:
- Headless runs recording exact `total_cost_usd` are used as-is (`rateSource = "exact"`).
- Coordinator and in-session subagent transcripts are priced with per-model rates learned
  from recorded runs (median $/weighted-token), never a hard-coded price table.
  Anthropic token ratios: input=1x, output=5x, cacheRead=0.05x, cacheWrite=1.25x.
- Subagents whose tokens are already billed inside a parent headless run have cost=0 (`rateSource = "covered"`).
- Unpriced models report `rateSource = "unpriced"` and accumulate token counts under `cost.unpriced`.
"""

from __future__ import annotations

import datetime
import math
import re
from typing import Any

IDLE_GAP_MS = 10 * 60 * 1000
RATIO: dict[str, float] = {
    "input": 1.0,
    "output": 5.0,
    "cacheRead": 0.05,
    "cacheWrite": 1.25,
}

_BUILD_ROLE_RE = re.compile(r"^(implementer|fixer)\b")
_REVIEW_ROLE_RE = re.compile(r"^(code-review|security-review|slipway-reviewer|slipway-verifier)\b")


def role_group(role: str | None) -> str:
    """Map an agent role to its spend phase: 'build', 'review', or 'coord'."""
    r = str(role or "")
    if _BUILD_ROLE_RE.match(r):
        return "build"
    if _REVIEW_ROLE_RE.match(r):
        return "review"
    return "coord"


def _weighted(usage: dict[str, Any]) -> float:
    return sum(float(usage.get(k) or 0.0) * r for k, r in RATIO.items())


def learn_rates(result_jsons: list[dict[str, Any] | None]) -> dict[str, float]:
    """Learn median $/weighted-token per model from headless result JSON `modelUsage` maps."""
    seen: dict[str, list[float]] = {}
    for j in result_jsons:
        if not isinstance(j, dict):
            continue
        model_usage = j.get("modelUsage")
        if not isinstance(model_usage, dict):
            continue
        for model, u in model_usage.items():
            if not isinstance(u, dict):
                continue
            w = _weighted(
                {
                    "input": u.get("inputTokens") or 0,
                    "output": u.get("outputTokens") or 0,
                    "cacheRead": u.get("cacheReadInputTokens") or 0,
                    "cacheWrite": u.get("cacheCreationInputTokens") or 0,
                }
            )
            cost_usd = u.get("costUSD")
            if w > 0 and isinstance(cost_usd, (int, float)) and cost_usd > 0:
                seen.setdefault(model, []).append(float(cost_usd) / w)

    rates: dict[str, float] = {}
    for model, values in seen.items():
        values.sort()
        rates[model] = values[len(values) // 2]
    return rates


def _active_ms(times: list[float]) -> float:
    total = 0.0
    for i in range(1, len(times)):
        gap = times[i] - times[i - 1]
        if 0 <= gap <= IDLE_GAP_MS:
            total += gap
    return total


def _iso_from_ms(ms: float) -> str:
    return (
        datetime.datetime.fromtimestamp(ms / 1000.0, tz=datetime.UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _sum_tokens(usage_rows: list[dict[str, Any]]) -> dict[str, int]:
    totals = {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}
    for u in usage_rows:
        totals["input"] += int(u.get("input") or 0)
        totals["output"] += int(u.get("output") or 0)
        totals["cacheRead"] += int(u.get("cacheRead") or 0)
        totals["cacheWrite"] += int(u.get("cacheWrite") or 0)
    return totals


def ticket_effort(
    agents: list[dict[str, Any]],
    log_times: list[float],
    rates: dict[str, float],
) -> dict[str, Any]:
    """Compute per-ticket effort, per-run token/cost breakdown, spendByGroup, and active time."""
    workers = [a for a in agents if a.get("kind") != "coordinator"]
    last_worker = max(
        (
            (a.get("t") or {}).get("activity", [0])[-1]
            if (a.get("t") or {}).get("activity")
            else 0
            for a in workers
        ),
        default=0,
    )
    valid_logs = [t for t in log_times if isinstance(t, (int, float)) and math.isfinite(t)]
    if valid_logs:
        start: float = min(valid_logs)
    else:
        starts = [
            float((a.get("t") or {}).get("activity")[0])
            for a in agents
            if (a.get("t") or {}).get("activity")
        ]
        start = min(starts) if starts else math.inf

    end = max(max(valid_logs) if valid_logs else 0.0, float(last_worker))

    def in_window(ms: float) -> bool:
        return start <= ms <= end

    exact = 0.0
    estimated = 0.0
    unpriced: dict[str, int] = {}
    per_agent: list[float] = [0.0] * len(agents)
    runs: list[dict[str, Any]] = []
    spend_by_group: dict[str, float] = {"build": 0.0, "review": 0.0, "coord": 0.0}

    for idx, a in enumerate(agents):
        kind = a.get("kind") or "coordinator"
        role = a.get("role") or kind
        group = role_group(role)
        t_data = a.get("t") or {}
        usage_rows: list[dict[str, Any]] = [
            u
            for u in (t_data.get("usage") or [])
            if kind != "coordinator" or in_window(float(u.get("ms") or 0))
        ]
        tokens = (
            _sum_tokens(usage_rows)
            if usage_rows
            else {
                "input": int((t_data.get("tokens") or {}).get("input") or 0),
                "output": int((t_data.get("tokens") or {}).get("output") or 0),
                "cacheRead": int((t_data.get("tokens") or {}).get("cacheRead") or 0),
                "cacheWrite": int((t_data.get("tokens") or {}).get("cacheWrite") or 0),
            }
        )
        model = a.get("model") or t_data.get("model")
        if not model and usage_rows:
            model = usage_rows[-1].get("model")

        res = a.get("result") if isinstance(a.get("result"), dict) else None
        res_cost = res.get("cost") if res else None

        if a.get("runtime") == "ollama":
            c = 0.0
            per_agent[idx] = 0.0
            rate_source = "free"
        elif res_cost is not None:
            c = float(res_cost)
            exact += c
            per_agent[idx] = c
            rate_source = "exact"
        elif a.get("coveredByParent"):
            c = 0.0
            rate_source = "covered"
        else:
            c = 0.0
            priced_any = False
            unpriced_any = False
            for u in usage_rows:
                u_model = u.get("model")
                if u_model in rates:
                    c += _weighted(u) * rates[u_model]
                    priced_any = True
                elif u_model:
                    tok_total = (
                        int(u.get("input") or 0)
                        + int(u.get("output") or 0)
                        + int(u.get("cacheRead") or 0)
                        + int(u.get("cacheWrite") or 0)
                    )
                    unpriced[u_model] = unpriced.get(u_model, 0) + tok_total
                    unpriced_any = True
            estimated += c
            per_agent[idx] = c
            if priced_any:
                rate_source = "learned"
            elif unpriced_any:
                rate_source = "unpriced"
            else:
                rate_source = "none"

        spend_by_group[group] += per_agent[idx]
        runs.append(
            {
                "kind": kind,
                "role": role,
                "group": group,
                "model": model,
                "tokens": tokens,
                "cost": per_agent[idx],
                "rateSource": rate_source,
            }
        )

    times: list[float] = list(valid_logs)
    for a in agents:
        for ms in (a.get("t") or {}).get("activity") or []:
            if in_window(float(ms)):
                times.append(float(ms))
    times.sort()

    def count_kind(k: str) -> int:
        return sum(1 for a in agents if a.get("kind") == k)

    has_start = math.isfinite(start)
    has_end = end > 0
    return {
        "agents": {
            "total": len(agents),
            "coordinator": count_kind("coordinator"),
            "headless": count_kind("headless"),
            "subagents": count_kind("subagent"),
        },
        "cost": {
            "total": exact + estimated,
            "exact": exact,
            "estimated": estimated,
            "unpriced": unpriced,
            "perAgent": per_agent,
            "byGroup": dict(spend_by_group),
        },
        "spendByGroup": dict(spend_by_group),
        "runs": runs,
        "time": {
            "startedAt": _iso_from_ms(start) if has_start else None,
            "endedAt": _iso_from_ms(end) if has_end else None,
            "spanMs": int(end - start) if (has_start and has_end and end >= start) else 0,
            "activeMs": int(_active_ms(times)),
            "idleGapMs": IDLE_GAP_MS,
        },
    }


# Aliases matching legacy JS exports
learnRates = learn_rates
ticketEffort = ticket_effort
roleGroup = role_group

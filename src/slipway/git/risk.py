"""Deterministic risk-tier classifier (Automated | Attested | Reviewed).

Reviewed = security/infra/auth/migration files requiring a full human diff read.
Automated = docs and tests only.
Attested = default code changes where reviewers read the report and diff on demand.
Nothing ever lowers a tier.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

from slipway import SlipwayError
from slipway.config import get_config

REVIEWED_RE = re.compile(
    r"(^|/)migrations/|/guards?/|guard\.[jt]s$|permission|auth|token|secret|crypt"
    r"|^\.github/|^\.aws/|^docker/|Dockerfile|release\.config\.[cm]?js|/router/.*guard",
    re.IGNORECASE,
)
TRIVIAL_RE = re.compile(
    r"\.md$|^docs/|(^|/)(test|tests|__tests__)/|\.(test|spec)\.[jt]sx?$"
)


def classify_files(files: list[str]) -> tuple[str, list[str]]:
    """Classify a list of changed file paths into (tier, reasons)."""
    cleaned = [f.strip() for f in files if f and f.strip()]
    if not cleaned:
        return "Automated", ["no changes"]

    reviewed_hits = [f for f in cleaned if REVIEWED_RE.search(f)]
    if reviewed_hits:
        return "Reviewed", [f"full read needed: {f}" for f in reviewed_hits]

    non_trivial = [f for f in cleaned if not TRIVIAL_RE.search(f)]
    if not non_trivial:
        return "Automated", ["docs/tests only"]

    return "Attested", ["default: reviewer reads the report, diff on demand"]


def risk_tier(worktree: str | Path, *, base: str | None = None) -> dict[str, Any]:
    """Inspect changed files vs origin/<mergeTarget>...HEAD in `worktree` and classify risk tier."""
    wt = Path(worktree)
    if not wt.is_dir():
        raise SlipwayError(f"risk-tier: directory not found: {wt}", code=404)

    target = base or get_config()["mergeTarget"]
    diff_range = f"origin/{target}...HEAD"
    res = subprocess.run(
        ["git", "--no-optional-locks", "-C", str(wt), "diff", "--name-only", diff_range],
        capture_output=True,
        text=True,
        check=False,
        shell=False,
    )
    if res.returncode != 0:
        res = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(wt), "diff", "--name-only", f"{target}...HEAD"],
            capture_output=True,
            text=True,
            check=False,
            shell=False,
        )
        if res.returncode != 0:
            raise SlipwayError(
                f"risk-tier: git diff failed: {res.stderr.strip() or 'unknown error'}",
                code=500,
            )

    files = [line.strip() for line in res.stdout.splitlines() if line.strip()]
    tier, reasons = classify_files(files)
    return {"tier": tier, "reasons": reasons, "files": files}

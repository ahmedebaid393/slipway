"""Precondition-verified squash merge for Slipway PRs.

Replaces skills/slipway/scripts/slipway-merge.sh with identical safety invariants:
- Refuses when ~/.slipway/STOP exists or when invoked from inside a worktree.
- Verifies live GitHub login via `gh api user` (never cached/file-based).
- Enforces OPEN, non-draft, base == mergeTarget, valid branch matching state,
  teammate approval (when requireApproval is true), all checks green, MERGEABLE,
  and zero unresolved review threads.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

from slipway import SlipwayError
from slipway.config import get_config, is_repo, repo_path, slipway_dir
from slipway.docs import is_test_home
from slipway.git.pr import list_review_threads
from slipway.keys import is_real_ticket, is_valid_branch
from slipway.state import read_state

_GREEN_CONCLUSIONS = frozenset({"SUCCESS", "NEUTRAL", "SKIPPED"})


def _run_gh(cwd: str | Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["gh", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
        shell=False,
    )


def merge_pr(
    repo: str,
    key: str,
    *,
    dry_run: bool = False,
    pr_number: int | None = None,
) -> dict[str, Any]:
    """Verify every merge precondition and squash-merge the merge-target PR (unless dry_run)."""
    if not is_real_ticket(key):
        raise SlipwayError(f"merge: bad key {key}", code=400)

    cfg = get_config()
    mt = cfg["mergeTarget"]

    env_stop = os.environ.get("SLIPWAY_GUARD_STOP_FILE") if is_test_home() else None
    stop_file = Path(env_stop or (slipway_dir() / "STOP"))
    if stop_file.exists():
        raise SlipwayError("REFUSE: kill switch ~/.slipway/STOP present", code=409)
    if (slipway_dir() / key / "STOP").exists():
        raise SlipwayError(f"REFUSE: ticket {key} is stopped (~/.slipway/{key}/STOP)", code=409)

    wt_root = Path(cfg["worktrees"]).resolve()
    try:
        if Path.cwd().resolve().is_relative_to(wt_root):
            raise SlipwayError("REFUSE: slipway merge must not run from an agent worktree", code=403)
    except OSError as exc:
        raise SlipwayError(f"REFUSE: cannot verify working directory: {exc}", code=403) from exc

    me_proc = subprocess.run(
        ["gh", "api", "user", "--jq", ".login"],
        capture_output=True,
        text=True,
        check=False,
        shell=False,
    )
    me = me_proc.stdout.strip() if me_proc.returncode == 0 else ""
    if not me:
        raise SlipwayError("REFUSE: cannot read your GitHub login (gh auth status)", code=503)

    if not is_repo(repo, cfg):
        raise SlipwayError(f"merge: unknown repo {repo}", code=400)
    src = repo_path(repo, cfg)
    if not src or not Path(src).is_dir():
        raise SlipwayError(f"merge: missing repo path for {repo}", code=404)

    state = read_state(key) or {}
    work_repo = (state.get("work") or {}).get(repo) if isinstance(state.get("work"), dict) else {}
    if not isinstance(work_repo, dict):
        work_repo = {}
    branch_in_state = str(work_repo.get("branch") or "")
    prs_map = work_repo.get("prs") if isinstance(work_repo.get("prs"), dict) else {}
    pr = pr_number or prs_map.get(mt)
    if not pr:
        raise SlipwayError(f"REFUSE: no PR number to {mt} (state or --pr)", code=400)
    pr_int = int(pr)
    if pr_int <= 0:
        raise SlipwayError(f"REFUSE: invalid PR number {pr_int}", code=400)

    view = _run_gh(
        src,
        [
            "pr",
            "view",
            str(pr_int),
            "--json",
            "number,state,isDraft,baseRefName,headRefName,headRefOid,reviewDecision,mergeable,latestReviews,statusCheckRollup,url",
        ],
    )
    if view.returncode != 0:
        raise SlipwayError(f"REFUSE: cannot read PR #{pr_int}: {view.stderr.strip()}", code=502)
    j = json.loads(view.stdout)

    checks: list[dict[str, Any]] = []

    def record(ok: bool, message: str) -> None:
        checks.append({"ok": ok, "message": message})

    state_val = j.get("state")
    record(state_val == "OPEN", "open" if state_val == "OPEN" else f"open (state {state_val})")
    record(not j.get("isDraft"), "not a draft")

    base_ref = j.get("baseRefName")
    record(base_ref == mt, f"base is {mt}" if base_ref == mt else f"base is {mt} (is {base_ref})")

    head_ref = str(j.get("headRefName") or "")
    head_ok = (
        is_valid_branch(head_ref)
        and head_ref.endswith(f"/{key}")
        and (not branch_in_state or head_ref == branch_in_state)
    )
    record(
        head_ok,
        f"head branch {head_ref}"
        if head_ok
        else f"head branch {head_ref} is fix|feat/{key}"
        + (f" and equals state ({branch_in_state})" if branch_in_state else ""),
    )

    rev_dec = j.get("reviewDecision")
    if cfg["requireApproval"]:
        record(
            rev_dec == "APPROVED",
            "review decision APPROVED" if rev_dec == "APPROVED" else f"review decision APPROVED (is {rev_dec or 'none'})",
        )
        approvers = sorted(
            {
                str(r.get("author", {}).get("login"))
                for r in (j.get("latestReviews") or [])
                if isinstance(r, dict)
                and r.get("state") == "APPROVED"
                and isinstance(r.get("author"), dict)
                and r["author"].get("login")
                and r["author"].get("login") != me
            }
        )
        record(
            bool(approvers),
            f"approved by a teammate ({', '.join(approvers)})"
            if approvers
            else f"approved by someone other than {me}",
        )
    else:
        record(
            rev_dec != "CHANGES_REQUESTED",
            "no changes requested (approval not required: merge.requireApproval is false)"
            if rev_dec != "CHANGES_REQUESTED"
            else "no changes requested (a reviewer requested changes)",
        )

    rollup = j.get("statusCheckRollup") or []
    bad_checks = [
        str(c.get("name") or c.get("context") or "check")
        for c in rollup
        if isinstance(c, dict)
        and (
            (c.get("status") or "COMPLETED") != "COMPLETED"
            or (c.get("conclusion") or c.get("state") or "") not in _GREEN_CONCLUSIONS
        )
    ]
    record(
        not bad_checks,
        f"all {len(rollup)} checks green" if not bad_checks else f"checks green (not green: {', '.join(bad_checks)})",
    )

    mergeable = j.get("mergeable")
    record(mergeable == "MERGEABLE", "mergeable" if mergeable == "MERGEABLE" else f"mergeable (is {mergeable})")

    try:
        open_threads = len(list_review_threads(src, [pr_int]))
        record(
            open_threads == 0,
            "no unresolved review threads" if open_threads == 0 else f"no unresolved review threads ({open_threads} open)",
        )
    except SlipwayError:
        record(False, "no unresolved review threads (? open)")

    warnings: list[str] = []
    for base in cfg["targets"]:
        if base == mt:
            continue
        other_pr = prs_map.get(base)
        if not other_pr:
            continue
        st_proc = _run_gh(src, ["pr", "view", str(int(other_pr)), "--json", "state", "--jq", ".state"])
        other_state = st_proc.stdout.strip() if st_proc.returncode == 0 else "UNKNOWN"
        if other_state != "MERGED":
            warnings.append(
                f"PR #{other_pr} -> {base} is {other_state} (not merged yet; the other target PRs are yours to merge)"
            )

    all_ok = all(c["ok"] for c in checks)
    result: dict[str, Any] = {
        "ok": all_ok,
        "merged": False,
        "dryRun": dry_run,
        "repo": repo,
        "key": key,
        "pr": pr_int,
        "url": j.get("url"),
        "mergeTarget": mt,
        "checks": checks,
        "warnings": warnings,
    }

    if not all_ok or dry_run:
        return result

    merge_args = ["pr", "merge", str(pr_int), "--squash"]
    head_oid = str(j.get("headRefOid") or "").strip()
    if head_oid:
        merge_args.extend(["--match-head-commit", head_oid])
    merged = _run_gh(src, merge_args)
    if merged.returncode != 0:
        raise SlipwayError(f"FAIL: gh pr merge returned an error: {merged.stderr.strip()}", code=502)

    result["merged"] = True
    return result

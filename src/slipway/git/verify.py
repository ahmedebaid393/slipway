"""Local profile verification runner and branch-scoped TypeScript typecheck filter.

Replaces skills/slipway/scripts/slipway-verify.sh and slipway-typecheck.sh.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from slipway import SlipwayError
from slipway.config import (
    get_config,
    repo_names,
    repo_of_worktree,
    repo_path,
    repo_profile,
    slipway_dir,
)
from slipway.git.verify_typecheck import _TS_ERROR_RE, _changed_files, run_typecheck

__all__ = [
    "_TS_ERROR_RE",
    "_changed_files",
    "_load_profile_metadata",
    "_resolve_repo_for_dir",
    "run_typecheck",
    "run_verify",
]


def _resolve_repo_for_dir(root: Path) -> str | None:
    cfg = get_config()
    by_wt = repo_of_worktree(root, cfg)
    if by_wt:
        return by_wt
    real_root = root.resolve()
    for name in repo_names(cfg):
        rp = repo_path(name, cfg)
        if rp and Path(rp).exists() and Path(rp).resolve() == real_root:
            return name
    return None


def _load_profile_metadata(
    profile: str, root: Path, base: str, mode: str, offline: bool, unsandboxed: bool
) -> dict[str, Any]:
    """Source a bash repo profile in a clean subshell to extract its declared steps and metadata."""
    inspector = r'''
source "$1"
mode="$2"
offline="$3"
unsandboxed="$4"
base="$5"
not_checked="${NOT_CHECKED:-anything your profile does not run}"
has_prepare=0; declare -F prepare >/dev/null && has_prepare=1
steps=()
if [ "$unsandboxed" = 1 ]; then
  if [ "${#UNSANDBOXED_STEPS[@]}" -gt 0 ] 2>/dev/null; then steps=("${UNSANDBOXED_STEPS[@]}"); fi
elif [ "$mode" = changed ] && declare -F changed_steps >/dev/null; then
  git fetch -q origin "$base" 2>/dev/null || true
  CHANGED=$( { git diff --name-only --diff-filter=ACMR "origin/$base...HEAD"; git diff --name-only --diff-filter=ACMR HEAD; git ls-files --others --exclude-standard; } \
             | sort -u | grep -E "${CHANGED_GLOB:-.}" | while read -r f; do [ -f "$f" ] && printf '%s ' "$f"; done)
  if [ -n "${CHANGED// /}" ]; then
    changed_steps
    steps=("${CHANGED_STEPS[@]}")
  fi
else
  steps=("${FULL_STEPS[@]}")
  if [ "$offline" = 1 ] && [ -n "${OFFLINE_STEPS+x}" ]; then steps=("${OFFLINE_STEPS[@]}"); fi
fi
python3 - "$not_checked" "$has_prepare" "${SANDBOX_SKIP_FIND:-}" "${steps[@]}" <<'PY'
import json, sys
print(json.dumps({
    "notChecked": sys.argv[1],
    "hasPrepare": sys.argv[2] == "1",
    "sandboxSkipFind": sys.argv[3],
    "steps": sys.argv[4:],
}))
PY
'''
    res = subprocess.run(
        [
            "bash",
            "-c",
            inspector,
            "slipway-profile-inspect",
            profile,
            mode,
            "1" if offline else "0",
            "1" if unsandboxed else "0",
            base,
        ],
        cwd=str(root),
        capture_output=True,
        text=True,
        check=False,
        shell=False,
    )
    if res.returncode != 0:
        raise SlipwayError(
            f"slipway-verify: failed to read profile {profile}: {res.stderr.strip()}", code=500
        )
    return json.loads(res.stdout)


def run_verify(
    directory: str | Path = ".",
    *,
    changed: bool = False,
    offline: bool = False,
    unsandboxed: bool = False,
) -> dict[str, Any]:
    """Run a repository's configured verification profile and return structured step results."""
    target = Path(directory)
    if not target.is_dir():
        raise SlipwayError(f"slipway-verify: no such dir {directory}", code=404)

    top = subprocess.run(
        ["git", "-C", str(target), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=False,
        shell=False,
    )
    if top.returncode != 0:
        raise SlipwayError("slipway-verify: not a git repo", code=400)
    root = Path(top.stdout.strip())

    repo = _resolve_repo_for_dir(root)
    if not repo:
        raise SlipwayError(
            f"slipway-verify: {root} is not a repo (or its worktree) from repos in ~/.claude/slipway.json",
            code=400,
        )
    profile = repo_profile(repo)
    if not profile or not Path(profile).is_file():
        raise SlipwayError(
            f"slipway-verify: no profile for {repo}: set repos[].profile in ~/.claude/slipway.json",
            code=400,
        )

    if unsandboxed and os.environ.get("SLIPWAY_SANDBOXED"):
        raise SlipwayError(
            "slipway-verify: --unsandboxed must run outside the sandbox (the coordinator, not the implementer)",
            code=403,
        )

    cfg = get_config()
    base = cfg["mergeTarget"]
    mode = "changed" if changed else "full"
    meta = _load_profile_metadata(profile, root, base, mode, offline, unsandboxed)

    branch = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
        shell=False,
    ).stdout.strip()
    sha = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
        shell=False,
    ).stdout.strip()

    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    log_dir = slipway_dir() / "logs" / f"verify-{repo}-{stamp}"
    log_dir.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "CI": "true"}

    if meta.get("hasPrepare"):
        prep_log = log_dir / "prepare.log"
        with prep_log.open("w", encoding="utf-8") as lf:
            p = subprocess.run(
                ["bash", "-c", 'source "$1" && prepare', "slipway-prepare", profile],
                cwd=str(root),
                env=env,
                stdout=lf,
                stderr=subprocess.STDOUT,
                check=False,
                shell=False,
            )
        if p.returncode != 0:
            return {
                "ok": False,
                "repo": repo,
                "mode": mode,
                "branch": branch,
                "sha": sha,
                "steps": [{"name": "prepare", "status": "FAIL", "seconds": 0, "log": str(prep_log)}],
                "notChecked": meta.get("notChecked"),
                "logDir": str(log_dir),
            }

    results: list[dict[str, Any]] = []
    hard_fail = False
    for raw_step in meta.get("steps") or []:
        step_str = str(raw_step)
        name, sep, rest = step_str.partition("|")
        if not sep:
            cmd, step_mode = "", "hard"
        else:
            head, rsep, tail_mode = rest.rpartition("|")
            if rsep and tail_mode in ("hard", "soft"):
                cmd, step_mode = head, tail_mode
            else:
                cmd, step_mode = rest, "hard"
        name = name or "step"
        safe_name = re.sub(r"[ /]", "_", name)
        step_log = log_dir / f"{safe_name}.log"
        t0 = time.monotonic()
        with step_log.open("w", encoding="utf-8") as lf:
            proc = subprocess.run(
                ["bash", "-c", cmd],
                cwd=str(root),
                env=env,
                stdout=lf,
                stderr=subprocess.STDOUT,
                check=False,
                shell=False,
            )
        elapsed = int(time.monotonic() - t0)
        if proc.returncode == 0:
            status = "PASS"
            tail = ""
        elif step_mode == "soft":
            status = "WARN"
            tail = ""
        else:
            status = "FAIL"
            hard_fail = True
            lines = step_log.read_text(encoding="utf-8", errors="replace").splitlines()
            tail = "\n".join(lines[-25:])
        results.append(
            {
                "name": name,
                "status": status,
                "seconds": elapsed,
                "log": str(step_log),
                "tail": tail,
            }
        )

    return {
        "ok": not hard_fail,
        "repo": repo,
        "mode": mode,
        "branch": branch,
        "sha": sha,
        "steps": results,
        "notChecked": meta.get("notChecked"),
        "logDir": str(log_dir),
    }

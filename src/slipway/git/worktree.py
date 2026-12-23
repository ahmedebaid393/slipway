"""Git worktree provisioning (<worktrees>/<repo>/<KEY>) on branch <fix|feat>/<KEY>.

Never touches the main checkout's working tree or active branch. On fresh worktrees,
runs the repo profile's `setup()` hook if defined and writes Cursor sandbox config.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from slipway import SlipwayError
from slipway.config import (
    get_config,
    is_repo,
    repo_path,
    repo_profile,
    slipway_dir,
    write_cursor_sandbox,
)
from slipway.keys import is_real_ticket


def _run_git(cwd: str | Path, args: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=check,
        shell=False,
    )


def ensure_worktree(repo: str, key: str, kind: str) -> Path:
    """Create or reuse `<worktrees>/<repo>/<KEY>` on branch `<kind>/<KEY>` from `origin/<mergeTarget>`."""
    if not is_real_ticket(key):
        raise SlipwayError(f"worktree: bad key {key}", code=400)
    if kind not in ("fix", "feat"):
        raise SlipwayError("worktree: type must be fix|feat", code=400)

    cfg = get_config()
    if not is_repo(repo, cfg):
        raise SlipwayError(f"worktree: unknown repo {repo}", code=400)
    src = repo_path(repo, cfg)
    if not src or not Path(src).is_dir():
        raise SlipwayError(f"worktree: repo path missing for {repo}", code=404)

    base = cfg["mergeTarget"]
    branch = f"{kind}/{key}"
    wt_root = Path(cfg["worktrees"]).resolve()
    wt = (wt_root / repo / key).resolve()
    if not wt.is_relative_to(wt_root):
        raise SlipwayError("worktree: resolved path escapes configured worktrees root", code=403)

    if (wt / ".git").exists():
        cur = _run_git(wt, ["rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip()
        if cur != branch:
            raise SlipwayError(f"worktree: {wt} is on {cur}, expected {branch}", code=409)
        try:
            write_cursor_sandbox(wt)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise SlipwayError(f"worktree: cannot write {wt}/.cursor/sandbox.json: {exc}", code=500)
        return wt

    wt.parent.mkdir(parents=True, exist_ok=True)
    _run_git(src, ["fetch", "-q", "origin", base])

    remote_branch = _run_git(
        src, ["ls-remote", "--exit-code", "--heads", "origin", branch], check=False
    )
    local_branch = _run_git(
        src, ["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"], check=False
    )

    if remote_branch.returncode == 0:
        _run_git(src, ["fetch", "-q", "origin", branch])
        if local_branch.returncode == 0:
            _run_git(src, ["worktree", "add", "-q", str(wt), branch])
        else:
            _run_git(src, ["worktree", "add", "-q", "--track", "-b", branch, str(wt), f"origin/{branch}"])
    elif local_branch.returncode == 0:
        cur_main = _run_git(src, ["rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip()
        if cur_main == branch:
            raise SlipwayError(
                f"worktree: {branch} is checked out in your main checkout {src}; "
                "switch it away or push it first",
                code=409,
            )
        _run_git(src, ["worktree", "add", "-q", str(wt), branch])
    else:
        _run_git(src, ["worktree", "add", "-q", "--no-track", "-b", branch, str(wt), f"origin/{base}"])

    profile = repo_profile(repo, cfg)
    if profile and Path(profile).is_file():
        logs_dir = slipway_dir() / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        log_file = logs_dir / f"setup-{repo}-{key}.log"
        env = {**os.environ, "SRC": src, "WT": str(wt)}
        # Profile is a user-configured bash script providing setup(); invoke via bash argv without shell=True.
        with log_file.open("w", encoding="utf-8") as lf:
            proc = subprocess.run(
                [
                    "bash",
                    "-c",
                    'source "$1" && if declare -F setup >/dev/null; then setup; fi',
                    "slipway-profile-setup",
                    profile,
                ],
                cwd=str(wt),
                env=env,
                stdout=lf,
                stderr=subprocess.STDOUT,
                check=False,
                shell=False,
            )
        if proc.returncode != 0:
            raise SlipwayError(
                f"worktree: the profile's setup() failed, see {log_file}", code=500
            )

    try:
        write_cursor_sandbox(wt)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise SlipwayError(f"worktree: cannot write {wt}/.cursor/sandbox.json: {exc}", code=500)

    return wt

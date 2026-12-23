"""Unified Git diff parser and worktree-confined ticket diff inspector.

Provides:
- `parse_unified_diff(diff_text)`: pure parser turning standard `git diff` unified output
  into structured file/hunk/line objects with stats, language detection, and truncation handling.
- `get_ticket_diff(key, repo, mode="branch")`: inspects `git diff <merge-base>...HEAD` or
  uncommitted working tree diff strictly inside the configured `worktrees` root.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from slipway import SlipwayError
from slipway.config import REPO_NAME_RE, get_config
from slipway.diff_parse import (
    _DIFF_HEADER_RE,
    _EXT_LANG,
    _HUNK_HEADER_RE,
    _NAME_LANG,
    _unquote_git_path,
    detect_language,
    parse_unified_diff,
)
from slipway.git.risk import classify_files
from slipway.keys import is_valid_key
from slipway.state import read_state

__all__ = [
    "_DIFF_HEADER_RE",
    "_EXT_LANG",
    "_HUNK_HEADER_RE",
    "_NAME_LANG",
    "_git",
    "_resolve_confined_worktree",
    "_unquote_git_path",
    "_untracked_diff_blocks",
    "detect_language",
    "get_ticket_diff",
    "parse_unified_diff",
]


def _git(wt: Path, args: list[str], *, timeout: int = 20) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "--no-optional-locks", "-C", str(wt), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        shell=False,
    )


def _resolve_confined_worktree(key: str, repo: str) -> Path:
    if not is_valid_key(key):
        raise SlipwayError("bad ticket key", code=400)
    if not REPO_NAME_RE.fullmatch(repo):
        raise SlipwayError("bad repo name", code=400)

    cfg = get_config()
    wt_root = Path(cfg["worktrees"]).resolve()

    state = read_state(key) or {}
    work_entry = (state.get("work") or {}).get(repo) if isinstance(state.get("work"), dict) else None
    raw_wt = work_entry.get("worktree") if isinstance(work_entry, dict) else None
    candidate = Path(raw_wt) if isinstance(raw_wt, str) and raw_wt else (wt_root / repo / key)

    try:
        resolved = candidate.resolve()
    except OSError:
        raise SlipwayError("worktree path cannot be resolved", code=404)

    if not resolved.is_relative_to(wt_root) or resolved == wt_root:
        raise SlipwayError("worktree path must stay within configured worktrees root", code=403)
    if not resolved.is_dir():
        raise SlipwayError(f"worktree not found for {key}/{repo}", code=404)
    return resolved


def _untracked_diff_blocks(wt: Path, remaining_bytes: int) -> tuple[str, bool]:
    """Generate synthetic unified diff sections for untracked non-ignored files."""
    if remaining_bytes <= 0:
        return "", True
    ls = _git(wt, ["ls-files", "--others", "--exclude-standard"])
    if ls.returncode != 0 or not ls.stdout.strip():
        return "", False

    chunks: list[str] = []
    used = 0
    truncated = False
    for rel_path in ls.stdout.splitlines():
        rel_path = rel_path.strip()
        if not rel_path:
            continue
        full = (wt / rel_path).resolve()
        if not full.is_relative_to(wt) or not full.is_file():
            continue
        try:
            raw_bytes = full.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw_bytes[:8192]:
            block = (
                f"diff --git a/{rel_path} b/{rel_path}\n"
                f"new file mode 100644\n"
                f"Binary files /dev/null and b/{rel_path} differ\n"
            )
        else:
            text = raw_bytes.decode("utf-8", errors="replace")
            file_lines = text.splitlines()
            body = "\n".join(f"+{ln}" for ln in file_lines)
            hunk_len = len(file_lines)
            block = (
                f"diff --git a/{rel_path} b/{rel_path}\n"
                f"new file mode 100644\n"
                f"--- /dev/null\n"
                f"+++ b/{rel_path}\n"
                f"@@ -0,0 +1,{hunk_len} @@\n"
                f"{body}\n"
            )
        b_len = len(block.encode("utf-8", errors="ignore"))
        if used + b_len > remaining_bytes:
            truncated = True
            break
        chunks.append(block)
        used += b_len
    return "".join(chunks), truncated


def get_ticket_diff(
    key: str,
    repo: str,
    mode: str = "branch",
    *,
    max_bytes: int = 500_000,
) -> dict[str, Any]:
    """Return structured unified diff for a ticket worktree ('branch' or 'uncommitted' mode)."""
    if mode not in ("branch", "uncommitted"):
        raise SlipwayError("mode must be 'branch' or 'uncommitted'", code=400)

    wt = _resolve_confined_worktree(key, repo)
    cfg = get_config()
    merge_target = cfg["mergeTarget"]

    branch_res = _git(wt, ["rev-parse", "--abbrev-ref", "HEAD"])
    branch = branch_res.stdout.strip() if branch_res.returncode == 0 else ""

    base_ref = f"origin/{merge_target}"
    mb = _git(wt, ["merge-base", base_ref, "HEAD"])
    if mb.returncode != 0:
        base_ref = merge_target
        mb = _git(wt, ["merge-base", base_ref, "HEAD"])
    merge_base = mb.stdout.strip() if mb.returncode == 0 else ""

    extra_truncated = False
    if mode == "branch":
        if merge_base:
            diff_res = _git(wt, ["diff", "--no-color", "--find-renames", f"{merge_base}...HEAD"])
        else:
            diff_res = _git(wt, ["diff", "--no-color", "--find-renames", f"{base_ref}...HEAD"])
        if diff_res.returncode != 0:
            raise SlipwayError(
                f"git diff failed: {diff_res.stderr.strip() or 'unable to compute branch diff'}",
                code=500,
            )
        diff_text = diff_res.stdout
    else:
        diff_res = _git(wt, ["diff", "--no-color", "--find-renames", "HEAD"])
        if diff_res.returncode != 0:
            # Unborn HEAD fallback
            diff_res = _git(wt, ["diff", "--no-color", "--find-renames"])
        diff_text = diff_res.stdout if diff_res.returncode == 0 else ""
        used_bytes = len(diff_text.encode("utf-8", errors="ignore"))
        untracked_text, extra_truncated = _untracked_diff_blocks(wt, max_bytes - used_bytes)
        if untracked_text:
            if diff_text and not diff_text.endswith("\n"):
                diff_text += "\n"
            diff_text += untracked_text

    parsed = parse_unified_diff(diff_text, max_bytes=max_bytes)
    tier, _reasons = classify_files([f["path"] for f in parsed["files"]])

    return {
        "key": key,
        "repo": repo,
        "mode": mode,
        "base": base_ref,
        "branch": branch,
        "riskTier": tier,
        "riskSummary": None,
        "stats": parsed["stats"],
        "truncated": bool(parsed["truncated"] or extra_truncated),
        "files": parsed["files"],
    }

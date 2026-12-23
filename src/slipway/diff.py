"""Unified Git diff parser and worktree-confined ticket diff inspector.

Provides:
- `parse_unified_diff(diff_text)`: pure parser turning standard `git diff` unified output
  into structured file/hunk/line objects with stats, language detection, and truncation handling.
- `get_ticket_diff(key, repo, mode="branch")`: inspects `git diff <merge-base>...HEAD` or
  uncommitted working tree diff strictly inside the configured `worktrees` root.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

from slipway import SlipwayError
from slipway.config import REPO_NAME_RE, get_config
from slipway.git.risk import classify_files
from slipway.keys import is_valid_key
from slipway.state import read_state

_DIFF_HEADER_RE = re.compile(r"^diff --git a/(.*) b/(.*)$")
_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")

_EXT_LANG: dict[str, str] = {
    ".py": "python",
    ".pyi": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".vue": "vue",
    ".json": "json",
    ".md": "markdown",
    ".sh": "bash",
    ".bash": "bash",
    ".zsh": "bash",
    ".yml": "yaml",
    ".yaml": "yaml",
    ".toml": "toml",
    ".css": "css",
    ".scss": "scss",
    ".less": "less",
    ".html": "html",
    ".htm": "html",
    ".svg": "xml",
    ".xml": "xml",
    ".sql": "sql",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".kt": "kotlin",
    ".rb": "ruby",
    ".php": "php",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".swift": "swift",
    ".tf": "hcl",
    ".ini": "ini",
    ".env": "dotenv",
}

_NAME_LANG: dict[str, str] = {
    "Dockerfile": "dockerfile",
    "Makefile": "makefile",
    "Justfile": "makefile",
    "Containerfile": "dockerfile",
}


def detect_language(file_path: str) -> str:
    """Infer syntax-highlighting language identifier from a file path."""
    p = Path(file_path)
    if p.name in _NAME_LANG:
        return _NAME_LANG[p.name]
    ext = p.suffix.lower()
    return _EXT_LANG.get(ext, "text")


def _unquote_git_path(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        s = s[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return s


def parse_unified_diff(
    diff_text: str,
    *,
    max_bytes: int = 500_000,
    max_files: int = 200,
) -> dict[str, Any]:
    """Parse standard `git diff` unified output into structured files, hunks, lines, and stats."""
    truncated = False
    raw = diff_text or ""
    if max_bytes > 0 and len(raw.encode("utf-8", errors="ignore")) > max_bytes:
        truncated = True
        raw = raw.encode("utf-8", errors="ignore")[:max_bytes].decode("utf-8", errors="ignore")

    lines = raw.splitlines()
    files: list[dict[str, Any]] = []
    cur_file: dict[str, Any] | None = None
    cur_hunk: dict[str, Any] | None = None
    old_line = 0
    new_line = 0

    def finish_file() -> None:
        nonlocal cur_file, cur_hunk
        if cur_file is not None:
            files.append(cur_file)
            cur_file = None
            cur_hunk = None

    for line in lines:
        hdr = _DIFF_HEADER_RE.match(line)
        if hdr:
            finish_file()
            if len(files) >= max_files:
                truncated = True
                break
            old_p = _unquote_git_path(hdr.group(1))
            new_p = _unquote_git_path(hdr.group(2))
            cur_file = {
                "path": new_p,
                "oldPath": old_p if old_p != new_p else None,
                "status": "modified",
                "additions": 0,
                "deletions": 0,
                "binary": False,
                "language": detect_language(new_p),
                "hunks": [],
            }
            cur_hunk = None
            continue

        if cur_file is None:
            continue

        if cur_hunk is None:
            if line.startswith("new file mode"):
                cur_file["status"] = "added"
                continue
            if line.startswith("deleted file mode"):
                cur_file["status"] = "deleted"
                continue
            if line.startswith("rename from "):
                cur_file["status"] = "renamed"
                cur_file["oldPath"] = _unquote_git_path(line[len("rename from ") :])
                continue
            if line.startswith("rename to "):
                cur_file["status"] = "renamed"
                new_path = _unquote_git_path(line[len("rename to ") :])
                cur_file["path"] = new_path
                cur_file["language"] = detect_language(new_path)
                continue
            if line.startswith("copy from "):
                cur_file["status"] = "copied"
                cur_file["oldPath"] = _unquote_git_path(line[len("copy from ") :])
                continue
            if line.startswith("copy to "):
                cur_file["status"] = "copied"
                new_path = _unquote_git_path(line[len("copy to ") :])
                cur_file["path"] = new_path
                cur_file["language"] = detect_language(new_path)
                continue
            if line.startswith("Binary files ") or line == "GIT binary patch":
                cur_file["binary"] = True
                continue
            if line.startswith(
                (
                    "index ",
                    "--- ",
                    "+++ ",
                    "old mode ",
                    "new mode ",
                    "similarity index ",
                    "dissimilarity index ",
                )
            ):
                continue

        hunk_m = _HUNK_HEADER_RE.match(line)
        if hunk_m:
            old_start = int(hunk_m.group(1))
            old_lines = int(hunk_m.group(2)) if hunk_m.group(2) is not None else 1
            new_start = int(hunk_m.group(3))
            new_lines = int(hunk_m.group(4)) if hunk_m.group(4) is not None else 1
            cur_hunk = {
                "header": line,
                "oldStart": old_start,
                "oldLines": old_lines,
                "newStart": new_start,
                "newLines": new_lines,
                "lines": [],
            }
            cur_file["hunks"].append(cur_hunk)
            old_line = old_start
            new_line = new_start
            continue

        if cur_hunk is None:
            continue

        if line.startswith("+"):
            cur_file["additions"] += 1
            cur_hunk["lines"].append(
                {"type": "add", "oldLine": None, "newLine": new_line, "text": line[1:]}
            )
            new_line += 1
        elif line.startswith("-"):
            cur_file["deletions"] += 1
            cur_hunk["lines"].append(
                {"type": "del", "oldLine": old_line, "newLine": None, "text": line[1:]}
            )
            old_line += 1
        elif line.startswith(" "):
            cur_hunk["lines"].append(
                {"type": "context", "oldLine": old_line, "newLine": new_line, "text": line[1:]}
            )
            old_line += 1
            new_line += 1
        elif line.startswith("\\"):
            cur_hunk["lines"].append(
                {"type": "meta", "oldLine": None, "newLine": None, "text": line}
            )

    finish_file()

    stats = {
        "files": len(files),
        "additions": sum(f["additions"] for f in files),
        "deletions": sum(f["deletions"] for f in files),
    }
    return {"files": files, "stats": stats, "truncated": truncated}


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

"""Pure unified Git diff parser and language detection."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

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

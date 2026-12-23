#!/usr/bin/env python3
"""Fail if any production source file exceeds MAX_LINES (300)."""

from __future__ import annotations

import sys
from pathlib import Path

MAX_LINES = 300
ROOTS = ("src", "hooks", "dashboard/ui/src")
EXTENSIONS = {".py", ".ts", ".vue", ".css", ".sh"}
SKIP_PARTS = {"__pycache__", "node_modules", "dist", ".venv"}


def main() -> int:
    repo = Path(__file__).resolve().parent.parent
    offenders: list[tuple[int, str]] = []
    for root_rel in ROOTS:
        root = repo / root_rel
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.suffix not in EXTENSIONS:
                continue
            if any(part in SKIP_PARTS for part in path.parts):
                continue
            count = len(path.read_text(encoding="utf-8", errors="replace").splitlines())
            if count > MAX_LINES:
                offenders.append((count, str(path.relative_to(repo))))

    if offenders:
        offenders.sort(reverse=True)
        print(f"Found {len(offenders)} production file(s) exceeding {MAX_LINES} lines:")
        for count, rel in offenders:
            print(f"  {count:5d}  {rel}")
        return 1

    print(f"OK: all production files in {', '.join(ROOTS)} are <= {MAX_LINES} lines.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

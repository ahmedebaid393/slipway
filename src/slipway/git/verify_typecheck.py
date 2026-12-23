"""Branch-scoped TypeScript typecheck filter.

Replaces skills/slipway/scripts/slipway-typecheck.sh.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

from slipway import SlipwayError
from slipway.config import get_config

_TS_ERROR_RE = re.compile(r"^([^(: ]+)[(:].*error TS\d+")


def _changed_files(root: Path, base: str) -> set[str]:
    files: set[str] = set()
    cmds = [
        ["git", "-C", str(root), "diff", "--name-only", f"origin/{base}...HEAD"],
        ["git", "-C", str(root), "diff", "--name-only", "HEAD"],
        ["git", "-C", str(root), "ls-files", "--others", "--exclude-standard"],
    ]
    for cmd in cmds:
        res = subprocess.run(cmd, capture_output=True, text=True, check=False, shell=False)
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                line = line.strip()
                if line:
                    files.add(line)
    return files


def run_typecheck(command: list[str], *, cwd: str | Path | None = None) -> dict[str, Any]:
    """Run a tsc/vue-tsc command and fail only on errors in files modified by this branch."""
    if not command:
        raise SlipwayError("typecheck requires a command", code=400)
    work_dir = Path(cwd) if cwd else Path.cwd()
    proc = subprocess.run(
        command,
        cwd=str(work_dir),
        capture_output=True,
        text=True,
        check=False,
        shell=False,
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode == 0:
        return {
            "ok": True,
            "exitCode": 0,
            "output": output,
            "totalErrors": 0,
            "changedFileErrors": 0,
            "preExistingErrors": 0,
            "untouchedFiles": 0,
        }

    base = get_config()["mergeTarget"]
    changed = _changed_files(work_dir, base)
    error_files: list[str] = []
    for line in output.splitlines():
        m = _TS_ERROR_RE.match(line)
        if m:
            error_files.append(m.group(1))

    total = len(error_files)
    if total == 0:
        return {
            "ok": False,
            "exitCode": proc.returncode,
            "output": output,
            "totalErrors": 0,
            "changedFileErrors": 0,
            "preExistingErrors": 0,
            "untouchedFiles": 0,
            "message": f"slipway-typecheck: the command failed (exit {proc.returncode}) without any TS error line",
        }

    mine = sum(1 for f in error_files if f in changed)
    other = total - mine
    untouched = len({f for f in error_files if f not in changed})
    msg = (
        f"slipway-typecheck: {total} error(s): {mine} in files this branch changed, "
        f"{other} pre-existing in {untouched} untouched file(s) (not checked)"
    )
    return {
        "ok": mine == 0,
        "exitCode": 0 if mine == 0 else 1,
        "output": output,
        "totalErrors": total,
        "changedFileErrors": mine,
        "preExistingErrors": other,
        "untouchedFiles": untouched,
        "message": msg,
    }

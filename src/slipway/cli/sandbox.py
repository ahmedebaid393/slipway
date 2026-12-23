"""Create or remove local sandbox rehearsal tickets (~/.slipway/SBX-<N>)."""

from __future__ import annotations

import json
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path


def _slipway_home(home: Path | None = None) -> Path:
    base = home or Path(os.environ.get("HOME", str(Path.home())))
    return base / ".slipway"


def _validate_sandbox_dir(target: Path) -> None:
    if target.exists():
        state_file = target / "state.json"
        try:
            data = json.loads(state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if data.get("sandbox") is not True:
            raise ValueError(
                f"refusing: {target} exists but isn't marked as a sandbox; leaving it alone"
            )


def create_sandbox(number: int = 1, home: Path | None = None) -> Path:
    """Create (or reset) ~/.slipway/SBX-<number> waiting at Gate 1."""
    if number < 1:
        raise ValueError("sandbox ticket number must be >= 1")
    key = f"SBX-{number}"
    target = _slipway_home(home) / key
    _validate_sandbox_dir(target)
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True, exist_ok=True)

    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    state = {
        "main": key,
        "sandbox": True,
        "type": "feature",
        "kind": "feat",
        "stage": "refine",
        "repos": ["api"],
        "subtasks": [],
        "work": {},
        "gates": {"ticket": None, "plan": None},
        "blocked": None,
    }
    (target / "state.json").write_text(json.dumps(state) + "\n", encoding="utf-8")

    (target / "context.md").write_text(
        "# Sandbox ticket context\n\n"
        "## Ticket\n"
        "- Key: SANDBOX, Story, priority Low, status To Do. Made up for testing Slipway; "
        "it is not in the tracker.\n"
        "- Summary: Demo: add a GET /demo/version endpoint that returns the app version.\n"
        "- Description: Support wants to see which version of the app is running without asking "
        "a developer.\n",
        encoding="utf-8",
    )

    (target / "refined.md").write_text(
        "# SANDBOX — Demo: add a GET /demo/version endpoint\n\n"
        "## What needs to be done\n"
        "Add a read-only endpoint that returns the running app version, so support can check "
        "it themselves.\n\n"
        '1. **New route** `GET /demo/version` returns `{ "version": "<semver>" }` from '
        "`package.json`.\n"
        "2. **No authentication**, because the version is not secret.\n"
        "3. **Cached** for 60 seconds, so the route never reads the file on every call.\n\n"
        "**Out of scope**\n"
        "- A frontend page for it.\n"
        "- Showing the git commit.\n\n"
        "## Why it needs to be done\n"
        'Support asks developers "which version is live?" several times a week.\n\n'
        "## Acceptance Criteria\n"
        '1. `GET /demo/version` returns 200 with `{ "version": "x.y.z" }`, matching '
        "`package.json`.\n"
        "2. The route needs no token.\n"
        "3. Two calls within 60 seconds read `package.json` only once.\n\n"
        "## Open Questions\n"
        "- [ ] Should the response also include the environment name (dev, staging, prod)?\n",
        encoding="utf-8",
    )

    (target / "spec.md").write_text(
        "# SANDBOX — spec\n\n"
        "## Acceptance criteria in detail\n"
        "| AC | Given | When | Then |\n"
        "|---|---|---|---|\n"
        '| 1 | the app runs version 1.2.3 | `GET /demo/version` | 200, body `{ "version": '
        '"1.2.3" }` |\n'
        "| 2 | no Authorization header | `GET /demo/version` | 200, not 401 |\n"
        "| 3 | two calls 10 s apart | both return | `package.json` was read once |\n\n"
        "## Edge cases\n"
        "- `package.json` has no `version` field: return 500 with a clear message.\n\n"
        "## Non-functional\n"
        "- Response time under 50 ms.\n",
        encoding="utf-8",
    )

    pending = {
        "type": "gate",
        "gate": "ticket",
        "docs": ["refined.md", "spec.md"],
        "at": now,
    }
    (target / "pending.json").write_text(json.dumps(pending) + "\n", encoding="utf-8")

    (target / "log.md").write_text(
        f"{now} sandbox: {key} created by slipway sandbox (made-up ticket for testing Slipway)\n"
        f"{now} refine: gate 1 waiting in Slipway\n",
        encoding="utf-8",
    )
    return target


def remove_sandbox(number: int = 1, home: Path | None = None) -> Path:
    """Remove ~/.slipway/SBX-<number> if it is marked as a sandbox."""
    if number < 1:
        raise ValueError("sandbox ticket number must be >= 1")
    target = _slipway_home(home) / f"SBX-{number}"
    _validate_sandbox_dir(target)
    if target.exists():
        shutil.rmtree(target)
    return target

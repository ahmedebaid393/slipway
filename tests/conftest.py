"""Shared pytest fixtures for isolated, zero-network Slipway tests.

Every test runs with HOME pointed at a fresh temporary directory and all in-memory
module caches cleared, guaranteeing real ~/.slipway and ~/.claude are never touched.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from slipway.chats import reset_cache as reset_chats_cache
from slipway.docs import clear_whoami_cache
from slipway.transcript import clear_cache as clear_transcript_cache

_ENV_VARS_TO_CLEAR = (
    "SLIPWAY_STATE_DIR",
    "SLIPWAY_RUNTIME",
    "SLIPWAY_MODEL_REASON",
    "SLIPWAY_MODEL_CODE",
    "SLIPWAY_MODEL_FAST",
    "SLIPWAY_LOCK_OWNER",
    "SLIPWAY_LOCK_PID",
    "SLIPWAY_LOCK_STALE_S",
    "SLIPWAY_GUARD_STOP_FILE",
    "SLIPWAY_GUARD_LOG",
    "SLIPWAY_GUARD_SLIPWAY_DIR",
    "SLIPWAY_UI_TEST_LOGIN",
    "SLIPWAY_REPO_ROOT",
)


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point HOME to tmp_path, clear Slipway env overrides, and reset caches."""
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    (home / ".slipway").mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("HOME", str(home))
    for var in _ENV_VARS_TO_CLEAR:
        monkeypatch.delenv(var, raising=False)

    clear_transcript_cache()
    clear_whoami_cache()
    reset_chats_cache()
    yield home
    clear_transcript_cache()
    clear_whoami_cache()
    reset_chats_cache()


@pytest.fixture
def write_config(isolated_home: Path) -> Callable[..., dict[str, Any]]:
    """Factory that writes ~/.claude/slipway.json inside the isolated HOME."""

    def _write(**overrides: Any) -> dict[str, Any]:
        default_repo = isolated_home / "repos" / "api"
        default_wt = isolated_home / "wt"
        cfg: dict[str, Any] = {
            "ghUser": "octocat",
            "repos": [{"name": "api", "path": str(default_repo)}],
            "worktrees": str(default_wt),
            "branches": {"targets": ["development", "main"]},
            "tracker": {
                "type": "jira",
                "jira": {"project": "PROJ", "site": "acme.atlassian.net"},
            },
        }
        cfg.update(overrides)
        cfg_file = isolated_home / ".claude" / "slipway.json"
        cfg_file.parent.mkdir(parents=True, exist_ok=True)
        cfg_file.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        return cfg

    return _write


@pytest.fixture
def make_git_repo(tmp_path: Path) -> Callable[..., Path]:
    """Create a real, isolated local Git repository with an initial commit."""

    def _make(
        path: Path | None = None,
        *,
        branch: str = "main",
        files: dict[str, str] | None = None,
    ) -> Path:
        repo = path if path is not None else (tmp_path / "repo")
        repo.mkdir(parents=True, exist_ok=True)
        _git(repo, "init", "-q", "-b", branch)
        _git(repo, "config", "user.name", "Slipway Test")
        _git(repo, "config", "user.email", "test@slipway.local")
        _git(repo, "config", "commit.gpgsign", "false")
        initial = files if files is not None else {"README.md": "# Test Repo\n"}
        for rel, content in initial.items():
            f = repo / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(content, encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "Initial commit")
        return repo

    return _make


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
        shell=False,
    )

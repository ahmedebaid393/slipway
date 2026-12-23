"""Shared helpers for Slipway server, WebSocket, runner, AI, and CLI tests."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from slipway.runners import conductor as default_conductor
from slipway.runners import jira
from slipway.server import collect, watcher
from slipway.server.app import COOKIE_NAME, create_app


def reset_app_singletons() -> None:
    """Reset in-memory caches and test doubles across runner/server modules."""
    default_conductor.reset()
    jira.set_runner(None)
    jira.set_cursor(runtime=None, bin_path="agent")
    jira.set_gh("gh")
    jira.clear_cache()
    collect.clear_caches()
    watcher.reset()


def make_dist_dir(base: Path) -> Path:
    """Create a minimal built dashboard dist directory with nonce meta placeholder."""
    dist = base / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    (dist / "index.html").write_text(
        '<!doctype html><html><head>'
        '<meta name="slipway-nonce" content="">'
        '<title>Slipway</title></head><body><div id="root"></div></body></html>\n',
        encoding="utf-8",
    )
    (assets / "app.js").write_text("console.log('slipway');\n", encoding="utf-8")
    (assets / "style.css").write_text("body { margin: 0; }\n", encoding="utf-8")
    (dist / "secret.txt").write_text("should not be served\n", encoding="utf-8")
    return dist


def make_test_app(
    tmp_path: Path,
    *,
    port: int = 4370,
    dist_dir: Path | None = None,
    conductor_instance: Any | None = None,
    new_link: bool = False,
    start_background: bool = False,
) -> FastAPI:
    """Build a FastAPI app configured for isolated TestClient testing."""
    resolved_dist = dist_dir if dist_dir is not None else make_dist_dir(tmp_path)
    return create_app(
        port=port,
        notify=False,
        new_link=new_link,
        dist_dir=resolved_dist,
        start_background=start_background,
        conductor_instance=conductor_instance,
    )


def make_client(app: FastAPI, *, port: int = 4370) -> TestClient:
    """Create a TestClient bound to `http://127.0.0.1:<port>` so Host checks pass."""
    return TestClient(app, base_url=f"http://127.0.0.1:{port}", raise_server_exceptions=False)


def authenticate_client(client: TestClient, token: str) -> None:
    """Perform the `GET /?t=<token>` cookie swap on `client`."""
    resp = client.get(f"/?t={token}", follow_redirects=False)
    assert resp.status_code == 302
    assert COOKIE_NAME in resp.cookies


def write_headers(action: str, *, port: int = 4370, content_type: str = "application/json") -> dict[str, str]:
    """Return valid CSRF/Origin/Action headers for Slipway write POST endpoints."""
    return {
        "Origin": f"http://127.0.0.1:{port}",
        "X-Slipway-Action": action,
        "Content-Type": content_type,
    }


def write_fake_script(path: Path, body: str) -> Path:
    """Write an executable Python script using the current venv interpreter."""
    path.parent.mkdir(parents=True, exist_ok=True)
    script = f"#!{sys.executable}\n{body.lstrip()}"
    path.write_text(script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def seed_ticket_state(
    home: Path,
    key: str,
    *,
    stage: str = "refine",
    repos: list[str] | None = None,
    work: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> Path:
    """Write a minimal valid `~/.slipway/<KEY>/state.json` and return the ticket dir."""
    tdir = home / ".slipway" / key
    tdir.mkdir(parents=True, exist_ok=True)
    state: dict[str, Any] = {
        "main": key,
        "type": "feature",
        "kind": "feat",
        "stage": stage,
        "repos": repos if repos is not None else ["api"],
        "subtasks": [],
        "work": work if work is not None else {},
        "gates": {"ticket": None, "plan": None},
        "blocked": None,
    }
    if extra:
        state.update(extra)
    (tdir / "state.json").write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    return tdir

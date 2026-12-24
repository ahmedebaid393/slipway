"""Shared constants, token/static helpers, and ServerContext for the Slipway FastAPI server."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import Request, Response, WebSocket
from fastapi.responses import JSONResponse, PlainTextResponse

from slipway.config import get_config, home_dir, slipway_dir
from slipway.docs import is_test_home
from slipway.providers import PROVIDERS
from slipway.server import collect, watcher
from slipway.server.telemetry import TelemetryHub
from slipway.server.terminal import TerminalManager

COOKIE_NAME = "slipway_ui"
TOKEN_RE = re.compile(r"^[\w-]{32}$")
MODEL_ID_RE = re.compile(r"^[\w./:-]{1,120}(\[[\w.=,-]{1,120}\])?$")
IMAGE_CT_RE = re.compile(r"^image/(png|jpeg|webp|gif)(?:\s*;.*)?$", re.IGNORECASE)
NONCE_META_RE = re.compile(r'<meta name="slipway-nonce" content="[^"]*"\s*/?>')
TIERS: tuple[str, ...] = ("reason", "code", "fast")
CLAUDE_MODELS: list[str] = list(PROVIDERS["claude"].presets)

STATIC_MIME: dict[str, str] = {
    ".js": "text/javascript",
    ".css": "text/css",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ico": "image/x-icon",
}

NOT_BUILT_HTML = (
    '<!doctype html><meta charset="utf-8"><title>Slipway</title>'
    '<body style="font:16px system-ui;max-width:40rem;margin:4rem auto;padding:0 1rem">'
    "<h1>Slipway UI isn't built yet</h1>"
    "<p>Run <code>npm ci &amp;&amp; npm run build</code> in <code>dashboard/</code> "
    "(<code>slipway install</code> does this), then reload.</p></body>"
)


def load_or_create_token(*, new_link: bool = False) -> str:
    """Read `~/.slipway/.ui-token` (requiring mode 0600, non-symlink) or atomically generate one."""
    token_file = slipway_dir() / ".ui-token"
    if not new_link:
        try:
            if not token_file.is_symlink():
                st = token_file.stat()
                val = token_file.read_text(encoding="utf-8").strip()
                if (st.st_mode & 0o077) == 0 and TOKEN_RE.fullmatch(val):
                    return val
        except OSError:
            pass
    token = secrets.token_urlsafe(24)
    token_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = token_file.parent / f".ui-token.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(f"{token}\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, token_file)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return token


def _compute_build_hash(dist_dir: Path) -> str:
    entries: list[str] = []
    if dist_dir.is_dir():
        for path in sorted(dist_dir.rglob("*")):
            if path.is_file():
                try:
                    st = path.stat()
                    entries.append(f"{path}:{st.st_size}:{int(st.st_mtime * 1000)}")
                except OSError:
                    continue
    return hashlib.sha1("|".join(entries).encode("utf-8")).hexdigest()[:12]


def _dist_file(dist_dir: Path, pathname: str) -> tuple[Path, str] | None:
    if not pathname.startswith("/") or "\x00" in pathname:
        return None
    rel = pathname.lstrip("/")
    if not rel:
        return None
    try:
        resolved_root = dist_dir.resolve()
        candidate = (resolved_root / rel).resolve()
        candidate.relative_to(resolved_root)
    except (OSError, ValueError):
        return None
    mime = STATIC_MIME.get(candidate.suffix.lower())
    if not mime or not candidate.is_file():
        return None
    return candidate, mime


def _find_cursor_bin() -> str | None:
    candidates = [
        str(home_dir() / ".local" / "bin" / "cursor"),
        "/usr/local/bin/cursor",
        "/opt/homebrew/bin/cursor",
        "/Applications/Cursor.app/Contents/Resources/app/bin/cursor",
    ]
    for cand in candidates:
        if Path(cand).is_file():
            return cand
    return None


@dataclass
class ServerContext:
    """Shared per-app runtime state and security helpers passed to route registrars."""

    token: str
    port: int
    resolved_dist: Path
    build_hash: str
    mac_notify_enabled: bool
    allowed_hosts: set[str]
    allowed_origins: set[str]
    base_csp: str
    base_headers: dict[str, str]
    cond: Any
    term_mgr: TerminalManager
    telemetry_hub: TelemetryHub
    whoami_fn: Callable[[], str | None]
    state_flags: dict[str, Any] = field(
        default_factory=lambda: {
            "restart_pending": False,
            "seen_alerts": None,
            "metrics_at": {},
            "bg_busy": False,
        }
    )

    def whoami(self) -> str | None:
        return self.whoami_fn()

    def same_token(self, candidate: str | None) -> bool:
        if not candidate:
            return False
        return hmac.compare_digest(str(candidate), self.token)

    def cookie_token_from_headers(self, headers: Any, cookies: Any = None) -> str:
        if cookies is not None and COOKIE_NAME in cookies:
            return str(cookies.get(COOKIE_NAME) or "")
        raw_cookie = str(headers.get("cookie") or "")
        m = re.search(rf"(?:^|;\s*){re.escape(COOKIE_NAME)}=([\w-]+)", raw_cookie)
        return m.group(1) if m else ""

    def can_write_request(self, request: Request) -> bool:
        return self.same_token(self.cookie_token_from_headers(request.headers, request.cookies))

    def can_write_ws(self, ws: WebSocket) -> bool:
        return self.same_token(self.cookie_token_from_headers(ws.headers, ws.cookies))

    def run_cwd(self) -> str | None:
        if is_test_home() and os.environ.get("SLIPWAY_UI_FAKE_RUNS"):
            return str(home_dir())
        repos = get_config().get("repos") or []
        return str(repos[0]["path"]) if repos and repos[0].get("path") else None

    def overview_now(self) -> dict[str, Any]:
        ov = collect.overview(control=self.cond.status)
        for t in ov["tickets"]:
            if t.get("control"):
                t["control"]["watch"] = watcher.status(t)
        ov["restartPending"] = self.state_flags["restart_pending"]
        ov["build"] = self.build_hash
        return ov

    async def push_telemetry(self, *, force: bool = False) -> None:
        if self.telemetry_hub.client_count == 0:
            return
        ov = await asyncio.to_thread(self.overview_now)
        await self.telemetry_hub.broadcast_overview(ov, force=force)

    def schedule_telemetry_push(self, force: bool = True) -> None:
        if self.telemetry_hub.client_count == 0:
            return
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.push_telemetry(force=force))
        except RuntimeError:
            pass

    async def read_write(
        self, request: Request, action: str
    ) -> tuple[dict[str, Any] | None, Response | None]:
        origin = request.headers.get("origin", "")
        hdr_action = request.headers.get("x-slipway-action", "")
        content_type = request.headers.get("content-type", "")
        if (
            origin not in self.allowed_origins
            or hdr_action != action
            or not content_type.startswith("application/json")
        ):
            return None, PlainTextResponse("forbidden", status_code=403)
        if not self.can_write_request(request):
            return None, JSONResponse(
                {
                    "error": (
                        "Open Slipway from the Slipway app, or the link slipway-dashboard printed "
                        "(it ends in ?t=…), to enable actions."
                    )
                },
                status_code=401,
            )
        raw = await request.body()
        if len(raw) > 16384:
            return None, JSONResponse({"error": "request body too large"}, status_code=413)
        try:
            data = json.loads(raw.decode("utf-8") if raw else "{}")
        except (ValueError, UnicodeDecodeError):
            return None, JSONResponse({"error": "bad JSON"}, status_code=400)
        if not isinstance(data, dict):
            return None, JSONResponse({"error": "bad JSON"}, status_code=400)
        return data, None

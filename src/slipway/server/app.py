"""Slipway local FastAPI console server, security middleware, REST API, and WebSockets.

Security invariants:
- Intended to bind strictly to 127.0.0.1.
- Rejects foreign Host headers (DNS rebinding defense).
- GET endpoints are read-only; private reads (transcripts, chats, screenshots, terminals, model list)
  and ALL write POST endpoints require the timing-safe HttpOnly SameSite=Strict `slipway_ui` cookie
  swapped from `GET /?t=<token>` (stored in `~/.slipway/.ui-token` with mode 0600).
- Every write POST requires: same Origin, matching `X-Slipway-Action` header, JSON body (or validated
  image MIME for `/api/attach`), and the launch-token cookie.
- Strict Content-Security-Policy with per-request nonce injected into `dashboard/dist/index.html` and
  `connect-src 'self' ws://127.0.0.1:<port> ws://localhost:<port>`.
- ETag / 304 Not Modified on `/api/doc` and `/api/agent`.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import signal
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, Response, WebSocket
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse

from slipway import APP_NAME, SlipwayError
from slipway import lock as run_lock
from slipway import notify as mac_notify
from slipway.ai.triage import assess_diff_risk
from slipway.chats import index as chats
from slipway.config import (
    config_path,
    get_config,
    home_dir,
    is_anthropic_model,
    raw_config,
    repo_root,
    resolve_model,
    resolve_runtime,
    slipway_dir,
)
from slipway.diff import get_ticket_diff
from slipway.docs import (
    IMAGE_MAX,
    add_comment,
    decide,
    edit_comment,
    get_doc,
    image_file,
    is_test_home,
    review_summary,
    save_image,
    whoami,
)
from slipway.keys import is_sandbox_key, is_valid_key, key_src, project
from slipway.metrics import compute_metrics
from slipway.policy import get_policy_status
from slipway.providers import (
    PROVIDER_ORDER,
    PROVIDERS,
    VALID_RUNTIMES,
    detect_available_providers,
    list_ollama_models,
    ollama_base_url,
    ollama_installed_models,
    serialize_providers,
)
from slipway.rounds import ROUND_KINDS
from slipway.runners import conductor as default_conductor
from slipway.runners import jira
from slipway.server import collect, watcher
from slipway.server.telemetry import TelemetryHub
from slipway.server.terminal import TerminalManager
from slipway.state import read_state, update_json, update_state, utc_now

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

_cursor_models_cache: dict[str, Any] = {"at": 0.0, "list": []}
_cursor_models_task: asyncio.Task[dict[str, list[str]]] | None = None


def load_or_create_token(*, new_link: bool = False) -> str:
    """Read `~/.slipway/.ui-token` (requiring mode 0600) or generate a fresh 32-char token."""
    token_file = slipway_dir() / ".ui-token"
    if not new_link:
        try:
            st = token_file.stat()
            val = token_file.read_text(encoding="utf-8").strip()
            if (st.st_mode & 0o077) == 0 and TOKEN_RE.fullmatch(val):
                return val
        except OSError:
            pass
    token = secrets.token_urlsafe(24)
    token_file.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(token_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(f"{token}\n")
    os.chmod(token_file, 0o600)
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


def _runtime_info() -> dict[str, Any]:
    raw = raw_config()
    configured = raw.get("models") if isinstance(raw.get("models"), dict) else {}
    auto_approve = default_conductor.is_auto_approve()
    base_url = ollama_base_url(raw)
    providers_meta = serialize_providers()
    models = {
        rt: {tier: resolve_model(tier, rt) for tier in TIERS}
        for rt in PROVIDER_ORDER
    }
    if is_test_home():
        explicit_rt = raw.get("runtime") if isinstance(raw.get("runtime"), str) else ""
        default_rt = explicit_rt if explicit_rt in VALID_RUNTIMES else "claude"
        return {
            "default": default_rt,
            "available": {rt: True for rt in PROVIDER_ORDER},
            "models": models,
            "configured": configured,
            "autoApprove": auto_approve,
            "providers": providers_meta,
            "ollamaBaseUrl": base_url,
            "ollamaInstalled": [],
        }
    return {
        "default": resolve_runtime(),
        "available": detect_available_providers(probe_ollama=True),
        "models": models,
        "configured": configured,
        "autoApprove": auto_approve,
        "providers": providers_meta,
        "ollamaBaseUrl": base_url,
        "ollamaInstalled": ollama_installed_models(base_url),
    }


async def _model_list() -> dict[str, list[str]]:
    global _cursor_models_task
    now = time.time()

    def _base_lists(cursor_list: list[str], ollama_live: list[str]) -> dict[str, list[str]]:
        merged_ollama = list(dict.fromkeys([*ollama_live, *PROVIDERS["ollama"].presets]))
        return {
            "ollama": merged_ollama,
            "claude": list(CLAUDE_MODELS),
            "cursor": list(cursor_list),
            "codex": list(PROVIDERS["codex"].presets),
            "gemini": list(PROVIDERS["gemini"].presets),
        }

    if is_test_home():
        return _base_lists(list(_cursor_models_cache["list"]), [])

    ollama_live = await list_ollama_models()

    if (now - _cursor_models_cache["at"]) < 3600:
        return _base_lists(list(_cursor_models_cache["list"]), ollama_live)

    if _cursor_models_task is None or _cursor_models_task.done():

        async def _fetch() -> dict[str, list[str]]:
            try:
                proc = await asyncio.create_subprocess_exec(
                    "agent",
                    "models",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=20.0)
                if proc.returncode == 0:
                    parsed: list[str] = []
                    for line in stdout.decode("utf-8", errors="replace").splitlines():
                        m = re.match(r"^([\w.-]+) - ", line)
                        if m:
                            parsed.append(m.group(1))
                    if parsed:
                        _cursor_models_cache["at"] = time.time()
                        _cursor_models_cache["list"] = parsed
            except (OSError, TimeoutError):
                pass
            return _base_lists(list(_cursor_models_cache["list"]), ollama_live)

        _cursor_models_task = asyncio.create_task(_fetch())
    return await _cursor_models_task


def _configure_test_fake_runs(cond: Any) -> None:
    """Install fake conductor/jira runners when running inside a temporary HOME with SLIPWAY_UI_FAKE_RUNS."""
    fake_mode = os.environ.get("SLIPWAY_UI_FAKE_RUNS", "")
    if not (is_test_home() and fake_mode):
        return

    async def _fake_claude(prompt: str, options: Any) -> AsyncIterator[dict[str, Any]]:
        yield {"type": "system", "subtype": "init", "session_id": f"fake-{int(time.time() * 1000)}"}
        if fake_mode == "ask" and getattr(options, "can_use_tool", None) is not None:
            decision = await options.can_use_tool(
                "AskUserQuestion",
                {
                    "questions": [
                        {
                            "question": "Which response format?",
                            "header": "Format",
                            "options": [
                                {"label": "JSON", "description": "version only"},
                                {"label": "JSON + env"},
                            ],
                        }
                    ]
                },
                {},
            )
            updated = getattr(decision, "updated_input", None) or (
                decision.get("updatedInput") if isinstance(decision, dict) else None
            )
            answers = updated.get("answers") if isinstance(updated, dict) else None
            msg = getattr(decision, "message", None) or (
                decision.get("message") if isinstance(decision, dict) else None
            )
            yield {
                "type": "result",
                "subtype": "success",
                "total_cost_usd": 0,
                "result": f"fake run answered: {json.dumps(answers or msg)}",
            }
            return
        yield {
            "type": "result",
            "subtype": "success",
            "total_cost_usd": 0,
            "result": f"fake run of {prompt}",
        }

    async def _fake_cursor(prompt: str = "", **_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        yield {
            "type": "system",
            "subtype": "init",
            "session_id": f"fake-cursor-{int(time.time() * 1000)}",
        }
        yield {
            "type": "result",
            "subtype": "success",
            "total_cost_usd": None,
            "result": f"fake Cursor run of {prompt}",
        }

    async def _fake_jira(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        yield {
            "type": "result",
            "subtype": "success",
            "result": (
                "PROJ-9001\tStory\tTo Do\tDemo: a made-up ticket\n"
                "not a ticket line\n"
                "PROJ-9002\tBug\tIn Progress\tDemo: another one"
            ),
        }

    cond.set_runner(_fake_claude)
    cond.set_cursor_runner(_fake_cursor, model=lambda _k: "fake-model")
    jira.set_cursor(runtime=lambda: "claude")
    jira.set_runner(_fake_jira)


def create_app(
    *,
    port: int = 4370,
    notify: bool | None = None,
    new_link: bool = False,
    dist_dir: Path | None = None,
    start_background: bool = True,
    conductor_instance: Any | None = None,
    extra_hosts: set[str] | None = None,
) -> FastAPI:
    """Create and configure a Slipway FastAPI application instance."""
    resolved_dist = dist_dir or (repo_root() / "dashboard" / "dist")
    token = load_or_create_token(new_link=new_link)
    build_hash = _compute_build_hash(resolved_dist)
    mac_notify_enabled = (not is_test_home()) if notify is None else (notify and not is_test_home())

    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    if extra_hosts:
        allowed_hosts |= set(extra_hosts)
    allowed_origins = {f"http://{h}" for h in allowed_hosts}

    base_csp = (
        "default-src 'none'; script-src 'self'; style-src 'self'; "
        f"connect-src 'self' ws://127.0.0.1:{port} ws://localhost:{port}; "
        "img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )
    base_headers = {
        "Content-Security-Policy": base_csp,
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-store",
        "X-Frame-Options": "DENY",
    }

    cond = conductor_instance or default_conductor
    _configure_test_fake_runs(cond)

    term_mgr = TerminalManager()
    telemetry_hub = TelemetryHub()
    state_flags: dict[str, Any] = {
        "restart_pending": False,
        "seen_alerts": None,
        "metrics_at": {},
        "bg_busy": False,
    }

    def same_token(candidate: str | None) -> bool:
        if not candidate:
            return False
        return hmac.compare_digest(str(candidate), token)

    def cookie_token_from_headers(headers: Any, cookies: Any = None) -> str:
        if cookies is not None and COOKIE_NAME in cookies:
            return str(cookies.get(COOKIE_NAME) or "")
        raw_cookie = str(headers.get("cookie") or "")
        m = re.search(rf"(?:^|;\s*){re.escape(COOKIE_NAME)}=([\w-]+)", raw_cookie)
        return m.group(1) if m else ""

    def can_write_request(request: Request) -> bool:
        return same_token(cookie_token_from_headers(request.headers, request.cookies))

    def can_write_ws(ws: WebSocket) -> bool:
        return same_token(cookie_token_from_headers(ws.headers, ws.cookies))

    def run_cwd() -> str | None:
        if is_test_home() and os.environ.get("SLIPWAY_UI_FAKE_RUNS"):
            return str(home_dir())
        repos = get_config().get("repos") or []
        return str(repos[0]["path"]) if repos and repos[0].get("path") else None

    def overview_now() -> dict[str, Any]:
        ov = collect.overview(control=cond.status)
        for t in ov["tickets"]:
            if t.get("control"):
                t["control"]["watch"] = watcher.status(t)
        ov["restartPending"] = state_flags["restart_pending"]
        ov["build"] = build_hash
        return ov

    async def push_telemetry(*, force: bool = False) -> None:
        if telemetry_hub.client_count == 0:
            return
        ov = await asyncio.to_thread(overview_now)
        await telemetry_hub.broadcast_overview(ov, force=force)

    def _schedule_telemetry_push(force: bool = True) -> None:
        if telemetry_hub.client_count == 0:
            return
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(push_telemetry(force=force))
        except RuntimeError:
            pass

    def _refresh_metrics(tickets: list[dict[str, Any]]) -> None:
        now_s = time.time()
        metrics_at: dict[str, float] = state_flags["metrics_at"]
        for t in tickets:
            if t.get("stage") not in ("in-review", "merged"):
                continue
            key = str(t.get("key") or "")
            if not key or (now_s - metrics_at.get(key, 0.0)) < 300.0:
                continue
            tdir = slipway_dir() / key
            fresh = False
            try:
                fresh = (tdir / "metrics.json").stat().st_mtime >= (tdir / "log.md").stat().st_mtime
            except OSError:
                fresh = False
            metrics_at[key] = now_s
            if not fresh:
                with contextlib.suppress(SlipwayError, OSError):
                    compute_metrics(key, write=True)

    watch_deps = {
        "start_run": lambda k: cond.start(k, "watch-tick", cwd=run_cwd(), reason="PR watch tick"),
        "log": lambda k, txt: default_conductor.log_line(k, txt),
        "stop_watch": lambda key, why: _stop_watch(key, why),
        "main_closed": lambda key, st: _main_closed(key, st),
    }

    def _stop_watch(key: str, why: str) -> None:
        now_iso = utc_now()

        def _upd(s: dict[str, Any]) -> dict[str, Any]:
            w = dict(s.get("watch") or {})
            w["cron"] = None
            w["stoppedAt"] = now_iso
            w["stopReason"] = why
            return {**s, "watch": w}

        with contextlib.suppress(SlipwayError, OSError):
            update_state(key, _upd)
        default_conductor.log_line(key, f"watch stopped: {why}")
        if mac_notify_enabled:
            mac_notify.show(f"{APP_NAME} · {key}", f"PR watch stopped: {why}")

    def _main_closed(key: str, st: Any) -> None:
        merged = str(st) == "MERGED"
        target = get_config()["mergeTarget"]
        why = f"the PR to {target} is {str(st).lower()}"
        now_iso = utc_now()

        def _upd(s: dict[str, Any]) -> dict[str, Any]:
            w = dict(s.get("watch") or {})
            w["cron"] = None
            w["stoppedAt"] = now_iso
            w["stopReason"] = why
            nxt = {**s, "watch": w}
            if merged:
                nxt["stage"] = "merged"
            return nxt

        with contextlib.suppress(SlipwayError, OSError):
            update_state(key, _upd)
        default_conductor.log_line(key, f"the PR to {target} is {str(st).lower()}; watch stopped")
        if mac_notify_enabled:
            msg = (
                f"PR to {target} merged: any deployment and Done are yours"
                if merged
                else f"PR to {target} closed"
            )
            mac_notify.show(f"{APP_NAME} · {key}", msg)

    async def _background_tick() -> None:
        if state_flags["bg_busy"]:
            return
        state_flags["bg_busy"] = True
        try:
            ov = await asyncio.to_thread(overview_now)
            started = await watcher.run_pass(ov["tickets"], watch_deps, stop_all=bool(ov["stop"]))
            for key in started:
                print(f"{utc_now()} {key} watch tick started", flush=True)
            await asyncio.to_thread(_refresh_metrics, ov["tickets"])
            diff = mac_notify.diff_notifications(state_flags["seen_alerts"], ov["tickets"])
            state_flags["seen_alerts"] = diff["ids"]
            if mac_notify_enabled:
                for item in mac_notify.format_lines(diff["fresh"]):
                    mac_notify.show(item["title"], item["text"])
            if telemetry_hub.client_count > 0:
                await telemetry_hub.broadcast_overview(ov)
        except Exception as exc:  # noqa: BLE001
            print(f"Slipway background: {exc}", flush=True)
        finally:
            state_flags["bg_busy"] = False

    async def _on_conductor_event(_event: dict[str, Any]) -> None:
        await push_telemetry(force=True)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        bg_tasks: list[asyncio.Task[Any]] = []
        listener_added = False

        if start_background:
            if hasattr(cond, "add_event_listener"):
                cond.add_event_listener(_on_conductor_event)
                listener_added = True

            # Warm initial caches without blocking startup
            bg_tasks.append(asyncio.create_task(asyncio.to_thread(collect.overview)))
            bg_tasks.append(asyncio.create_task(asyncio.to_thread(whoami)))
            bg_tasks.append(asyncio.create_task(_model_list()))

            async def _watch_loop() -> None:
                await asyncio.sleep(5.0)
                while True:
                    await _background_tick()
                    await asyncio.sleep(30.0)

            async def _telemetry_loop() -> None:
                last_ping = time.monotonic()
                while True:
                    await asyncio.sleep(2.0)
                    if state_flags["restart_pending"] and cond.active_count() == 0:
                        os.kill(os.getpid(), signal.SIGTERM)
                        return
                    if telemetry_hub.client_count > 0:
                        await push_telemetry(force=False)
                        now_m = time.monotonic()
                        if now_m - last_ping >= 20.0:
                            await telemetry_hub.broadcast_ping()
                            last_ping = now_m

            bg_tasks.append(asyncio.create_task(_watch_loop()))
            bg_tasks.append(asyncio.create_task(_telemetry_loop()))

            if hasattr(signal, "SIGUSR2"):
                try:
                    loop = asyncio.get_running_loop()
                    loop.add_signal_handler(
                        signal.SIGUSR2,
                        lambda: state_flags.__setitem__("restart_pending", True),
                    )
                except (NotImplementedError, RuntimeError, ValueError):
                    pass

        try:
            yield
        finally:
            if listener_added and hasattr(cond, "remove_event_listener"):
                cond.remove_event_listener(_on_conductor_event)
            for task in bg_tasks:
                task.cancel()
            for task in bg_tasks:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            with contextlib.suppress(Exception):
                procs = await default_conductor.ticket_processes()
                await cond.shutdown(procs)
            term_mgr.kill_all()
            await telemetry_hub.close_all()

    app = FastAPI(
        title=APP_NAME,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.token = token
    app.state.port = port
    app.state.terminal_manager = term_mgr
    app.state.telemetry_hub = telemetry_hub
    app.state.conductor = cond

    @app.middleware("http")
    async def security_middleware(request: Request, call_next: Any) -> Response:
        host = request.headers.get("host", "")
        if host not in allowed_hosts:
            return PlainTextResponse("forbidden host", status_code=403, headers=base_headers)
        if request.method not in ("GET", "POST"):
            return PlainTextResponse("not allowed", status_code=405, headers=base_headers)
        try:
            response = await call_next(request)
        except SlipwayError as exc:
            status = exc.code if 400 <= exc.code < 600 else 500
            response = JSONResponse({"error": exc.message}, status_code=status)
        except Exception as exc:  # noqa: BLE001
            code = getattr(exc, "code", 500)
            status = code if isinstance(code, int) and 400 <= code < 600 else 500
            response = JSONResponse({"error": str(exc)}, status_code=status)

        for hdr, val in base_headers.items():
            if hdr not in response.headers:
                response.headers[hdr] = val
        return response

    @app.exception_handler(SlipwayError)
    async def slipway_error_handler(_request: Request, exc: SlipwayError) -> JSONResponse:
        status = exc.code if 400 <= exc.code < 600 else 500
        return JSONResponse({"error": exc.message}, status_code=status, headers=base_headers)

    async def read_write(request: Request, action: str) -> tuple[dict[str, Any] | None, Response | None]:
        origin = request.headers.get("origin", "")
        hdr_action = request.headers.get("x-slipway-action", "")
        content_type = request.headers.get("content-type", "")
        if (
            origin not in allowed_origins
            or hdr_action != action
            or not content_type.startswith("application/json")
        ):
            return None, PlainTextResponse("forbidden", status_code=403)
        if not can_write_request(request):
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

    # ---------- GET API routes ----------

    @app.get("/api/session")
    async def api_session(request: Request) -> JSONResponse:
        cfg = get_config()
        writable = can_write_request(request)
        login = await asyncio.to_thread(whoami) if writable else None
        return JSONResponse(
            {
                "canWrite": writable,
                "login": login,
                "macNotify": mac_notify_enabled,
                "runtime": _runtime_info(),
                "restartPending": state_flags["restart_pending"],
                "project": project(),
                "tracker": cfg["tracker"],
                "targets": cfg["targets"],
                "mergeTarget": cfg["mergeTarget"],
                "repos": [r["name"] for r in cfg["repos"]],
            }
        )

    @app.get("/api/overview")
    async def api_overview() -> JSONResponse:
        ov = await asyncio.to_thread(overview_now)
        return JSONResponse(ov)

    @app.get("/api/docs")
    async def api_docs(key: str = "") -> JSONResponse:
        return JSONResponse(review_summary(key))

    @app.get("/api/doc")
    async def api_doc(
        request: Request,
        key: str = "",
        doc: str = "",
        v: str | None = None,
        compare: str = "0",
    ) -> Response:
        data = get_doc(key, doc, v, compare == "1")
        body_bytes = json.dumps(data, separators=(",", ":")).encode("utf-8")
        etag = f'"{hashlib.sha1(body_bytes).hexdigest()[:20]}"'
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={**base_headers, "ETag": etag})
        return Response(
            content=body_bytes,
            media_type="application/json; charset=utf-8",
            headers={"ETag": etag},
        )

    @app.get("/api/agent")
    async def api_agent(request: Request, id: str = "") -> Response:
        if not can_write_request(request):
            return JSONResponse(
                {"error": "Open the launch link to read agent transcripts."}, status_code=401
            )
        data = collect.agent(id)
        if data is None:
            return JSONResponse({"error": "unknown agent"}, status_code=404)
        counts = data.get("counts") or {}
        etag = f'"{data.get("total")}-{data.get("lastAt")}-{counts.get("errors")}-{counts.get("tools")}"'
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={**base_headers, "ETag": etag})
        return JSONResponse(data, headers={"ETag": etag})

    @app.get("/api/attachment")
    async def api_attachment(request: Request, key: str = "", id: str = "") -> Response:
        if not can_write_request(request):
            return JSONResponse(
                {"error": "Open the launch link to see screenshots."}, status_code=401
            )
        img = None
        with contextlib.suppress(SlipwayError):
            img = image_file(key, id)
        if not img:
            return PlainTextResponse("not found", status_code=404)
        return Response(
            content=Path(img["file"]).read_bytes(),
            media_type=img["type"],
            headers={
                "Cache-Control": "private, max-age=86400, immutable",
                "Content-Disposition": "inline",
            },
        )

    @app.get("/api/chats")
    async def api_chats(request: Request) -> JSONResponse:
        if not can_write_request(request):
            return JSONResponse(
                {"error": "Open the launch link to see your chats."}, status_code=401
            )
        return JSONResponse(await chats.list_all())

    @app.get("/api/chat")
    async def api_chat(request: Request, source: str = "", id: str = "") -> JSONResponse:
        if not can_write_request(request):
            return JSONResponse(
                {"error": "Open the launch link to see your chats."}, status_code=401
            )
        item = await chats.chat(source, id)
        if item is None:
            return JSONResponse({"error": "no such chat"}, status_code=404)
        return JSONResponse(item)

    @app.get("/api/model-list")
    async def api_model_list(request: Request) -> JSONResponse:
        if not can_write_request(request):
            return JSONResponse(
                {"error": "Open the launch link to change models."}, status_code=401
            )
        return JSONResponse(await _model_list())

    @app.get("/api/terms")
    async def api_terms(request: Request) -> JSONResponse:
        if not can_write_request(request):
            return JSONResponse(
                {"error": "Open the launch link to use terminals."}, status_code=401
            )
        return JSONResponse({"terms": term_mgr.list(), "max": term_mgr.max_terms})

    @app.get("/api/diff")
    async def api_diff(
        key: str = "",
        repo: str = "",
        mode: str = "branch",
        explain: str = "0",
    ) -> JSONResponse:
        diff_data = await asyncio.to_thread(get_ticket_diff, key, repo, mode)
        if explain.lower() in ("1", "true", "yes"):
            assessment = await assess_diff_risk(diff_data)
            diff_data["riskTier"] = assessment.tier
            diff_data["riskSummary"] = assessment.summary
        return JSONResponse(diff_data)

    @app.get("/api/policy")
    async def api_policy() -> JSONResponse:
        return JSONResponse(await asyncio.to_thread(get_policy_status))

    # ---------- POST write API routes ----------

    @app.post("/api/run")
    async def api_run(request: Request) -> Response:
        body, err = await read_write(request, "run")
        if err or body is None:
            return err or PlainTextResponse("forbidden", status_code=403)
        key = str(body.get("key") or "")
        op = str(body.get("op") or "")
        sub = str(body.get("sub") or "")
        if is_sandbox_key(key) and not (slipway_dir() / key / "state.json").exists():
            return JSONResponse(
                {"error": "sandbox tickets are created with `slipway sandbox`"}, status_code=400
            )
        if is_sandbox_key(key) and op == "start" and sub not in ("", "status"):
            return JSONResponse(
                {"error": "sandbox tickets end after gate 2: they have no PRs to fix, watch or merge"},
                status_code=400,
            )
        cwd = run_cwd()
        if op == "start":
            res = cond.start(
                key,
                sub,
                cwd=cwd,
                reason=f"{sub} from {APP_NAME}" if sub else f"started by you in {APP_NAME}",
            )
            _schedule_telemetry_push(force=True)
            return JSONResponse(res)
        if op == "stop":
            procs = await default_conductor.ticket_processes()
            res = cond.stop(key, procs)
            _schedule_telemetry_push(force=True)
            return JSONResponse(res)
        if op == "resume":
            res = cond.resume(key, cwd=cwd)
            _schedule_telemetry_push(force=True)
            return JSONResponse(res)
        if op == "unblock":
            if is_sandbox_key(key):
                return JSONResponse({"error": "sandbox tickets end after gate 2"}, status_code=400)
            res = cond.unblock(key, cwd=cwd)
            _schedule_telemetry_push(force=True)
            return JSONResponse(res)
        return JSONResponse({"error": "op must be start, stop, resume or unblock"}, status_code=400)

    @app.post("/api/answer")
    async def api_answer(request: Request) -> Response:
        body, err = await read_write(request, "answer")
        if err or body is None:
            return err or PlainTextResponse("forbidden", status_code=403)
        res = cond.answer(str(body.get("key") or ""), str(body.get("id") or ""), body)
        _schedule_telemetry_push(force=True)
        return JSONResponse(res)

    @app.post("/api/comment")
    async def api_comment(request: Request) -> Response:
        body, err = await read_write(request, "comment")
        if err or body is None:
            return err or PlainTextResponse("forbidden", status_code=403)
        by = await asyncio.to_thread(whoami)
        if not by:
            return JSONResponse(
                {"error": "cannot read your GitHub login (gh api user); is gh logged in?"},
                status_code=503,
            )
        op = str(body.get("op") or "")
        key = str(body.get("key") or "")
        doc = str(body.get("doc") or "")
        if op == "add":
            res = add_comment(key, doc, body, by)
            _schedule_telemetry_push(force=True)
            return JSONResponse(res)
        if op in ("edit", "delete"):
            res = edit_comment(key, doc, str(body.get("id") or ""), body, by, remove=(op == "delete"))
            _schedule_telemetry_push(force=True)
            return JSONResponse(res)
        return JSONResponse({"error": "op must be add, edit or delete"}, status_code=400)

    @app.post("/api/gate")
    async def api_gate(request: Request) -> Response:
        body, err = await read_write(request, "gate")
        if err or body is None:
            return err or PlainTextResponse("forbidden", status_code=403)
        key = str(body.get("key") or "")
        gate = str(body.get("gate") or "")
        decision = str(body.get("decision") or "")
        seen = body.get("seen")
        note = body.get("note")
        by = await asyncio.to_thread(whoami)
        entry = decide(key, gate, decision, seen, by, note)
        print(f"{entry['at']} {key} {gate} gate: {entry['decision']} by {entry['by']}", flush=True)
        continued: Any = None
        try:
            gate_num = "gate 1" if gate == "ticket" else "gate 2"
            continued = cond.start_or_queue(
                key, "", cwd=run_cwd(), reason=f"after your {gate_num} decision"
            )
        except Exception as exc:  # noqa: BLE001
            continued = {"error": str(exc)}
        _schedule_telemetry_push(force=True)
        return JSONResponse({**entry, "continued": continued})

    @app.post("/api/lock-takeover")
    async def api_lock_takeover(request: Request) -> Response:
        body, err = await read_write(request, "lock-takeover")
        if err or body is None:
            return err or PlainTextResponse("forbidden", status_code=403)
        key = str(body.get("key") or "")
        if not is_valid_key(key):
            return JSONResponse({"error": "bad ticket key"}, status_code=400)
        if (cond.status(key).get("run") or {}).get("status") == "running":
            return JSONResponse(
                {"error": f"{key} has a {APP_NAME} run going: stop it first"}, status_code=409
            )
        was = run_lock.take_over(key)
        default_conductor.log_line(
            key,
            f"took over the run lock from {was['owner']}"
            if was
            else "took over the run lock (nobody held it)",
        )
        _schedule_telemetry_push(force=True)
        return JSONResponse({"key": key, "was": was["owner"] if was else None})

    @app.post("/api/override")
    async def api_override(request: Request) -> Response:
        body, err = await read_write(request, "override")
        if err or body is None:
            return err or PlainTextResponse("forbidden", status_code=403)
        key = str(body.get("key") or "")
        kind = str(body.get("kind") or "")
        if not is_valid_key(key):
            return JSONResponse({"error": "bad ticket key"}, status_code=400)
        if kind not in ROUND_KINDS:
            return JSONResponse(
                {"error": f"kind must be one of {', '.join(ROUND_KINDS)}"}, status_code=400
            )
        override_path = slipway_dir() / key / "override.json"

        def _inc(cur: Any) -> dict[str, Any]:
            base = dict(cur) if isinstance(cur, dict) else {}
            base[kind] = int(base.get(kind) or 0) + 1
            return base

        nxt = update_json(override_path, _inc)
        default_conductor.log_line(key, f"allowed one more {kind} round ({nxt[kind]} extra in total)")
        _schedule_telemetry_push(force=True)
        return JSONResponse({"key": key, "override": nxt})

    @app.post("/api/open")
    async def api_open(request: Request) -> Response:
        body, err = await read_write(request, "open")
        if err or body is None:
            return err or PlainTextResponse("forbidden", status_code=403)
        what = str(body.get("what") or "")
        home_str = str(home_dir())
        if what == "chat":
            c = await chats.chat(str(body.get("source") or ""), str(body.get("id") or ""))
            if not c:
                return JSONResponse({"error": "no such chat"}, status_code=404)
            folder = (c["item"].get("open") or {}).get("folder") or c["item"].get("cwd")
            if is_test_home():
                return JSONResponse({"opened": folder or "Cursor", "test": True})
            cursor_bin = _find_cursor_bin()
            if folder and Path(folder).exists():
                cmd = [cursor_bin, folder] if cursor_bin else ["open", "-a", "Cursor", folder]
                await asyncio.create_subprocess_exec(
                    *cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
                )
                return JSONResponse({"opened": str(folder).replace(home_str, "~", 1)})
            await asyncio.create_subprocess_exec(
                "open",
                "-a",
                "Cursor",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            return JSONResponse(
                {"opened": "Cursor (this chat has no folder: find it in Cursor's chat history)"}
            )

        key = str(body.get("key") or "")
        if not is_valid_key(key):
            return JSONResponse({"error": "bad ticket key"}, status_code=400)
        tdir = slipway_dir() / key
        target: Path | None = None
        if what == "folder":
            target = tdir
        elif what == "doc":
            doc_name = str(body.get("doc") or "")
            docs_meta = review_summary(key).get("docs") or []
            if any(d.get("doc") == doc_name for d in docs_meta):
                target = tdir / f"{doc_name}.md"
        elif what == "worktree":
            st = read_state(key) or {}
            repo_name = str(body.get("repo") or "")
            wt = ((st.get("work") or {}).get(repo_name) or {}).get("worktree")
            wt_root = Path(get_config()["worktrees"]).resolve()
            if wt:
                cand = Path(wt).resolve()
                try:
                    cand.relative_to(wt_root)
                    target = cand
                except ValueError:
                    target = None

        if target is None or not target.exists():
            return JSONResponse({"error": "nothing to open there"}, status_code=404)
        if is_test_home():
            return JSONResponse({"opened": str(target), "test": True})
        cursor_bin = _find_cursor_bin()
        if not cursor_bin:
            return JSONResponse(
                {
                    "error": (
                        "the cursor command is not installed "
                        "(Cursor → Command Palette → Install 'cursor' command)"
                    )
                },
                status_code=503,
            )
        argv = [cursor_bin, "-r", str(target)] if what == "doc" else [cursor_bin, str(target)]
        await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
        )
        return JSONResponse({"opened": str(target).replace(home_str, "~", 1)})

    @app.post("/api/attach")
    async def api_attach(request: Request, key: str = "") -> Response:
        origin = request.headers.get("origin", "")
        hdr_action = request.headers.get("x-slipway-action", "")
        content_type = request.headers.get("content-type", "")
        if (
            origin not in allowed_origins
            or hdr_action != "attach"
            or not IMAGE_CT_RE.match(content_type)
        ):
            return PlainTextResponse("forbidden", status_code=403)
        if not can_write_request(request):
            return JSONResponse(
                {
                    "error": (
                        "Open Slipway from the Slipway app, or the link slipway-dashboard printed, "
                        "to enable actions."
                    )
                },
                status_code=401,
            )
        raw = await request.body()
        if len(raw) > IMAGE_MAX:
            return JSONResponse(
                {"error": f"an image must be at most {IMAGE_MAX // (1024 * 1024)} MB"},
                status_code=413,
            )
        return JSONResponse(save_image(key, raw))

    @app.post("/api/my-tickets")
    async def api_my_tickets(request: Request) -> Response:
        body, err = await read_write(request, "tickets")
        if err or body is None:
            return err or PlainTextResponse("forbidden", status_code=403)
        try:
            tickets = await jira.my_tickets(refresh=bool(body.get("refresh")))
            return JSONResponse({"tickets": tickets, "jql": jira.query_description()})
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": f"Couldn't read your tickets: {exc}"}, status_code=502)

    @app.post("/api/runtime")
    async def api_runtime(request: Request) -> Response:
        body, err = await read_write(request, "runtime")
        if err or body is None:
            return err or PlainTextResponse("forbidden", status_code=403)
        cfg_file = config_path()
        scope = body.get("scope")
        if scope == "global" and isinstance(body.get("autoApprove"), bool) and "runtime" not in body:
            auto_val = body["autoApprove"]
            update_json(cfg_file, lambda cur: {**(cur if isinstance(cur, dict) else {}), "autoApprove": auto_val})
            print(f"{utc_now()} auto-approve mode: {'on' if auto_val else 'off'}", flush=True)
            return JSONResponse(_runtime_info())

        if scope == "global" and isinstance(body.get("ollamaBaseUrl"), str) and "runtime" not in body:
            raw_url = body["ollamaBaseUrl"].strip()
            if raw_url and not re.match(r"^https?://[^\s]{1,200}$", raw_url):
                return JSONResponse({"error": "ollamaBaseUrl must be an http(s) URL"}, status_code=400)

            def _upd_ollama(cur: Any) -> dict[str, Any]:
                base = dict(cur) if isinstance(cur, dict) else {}
                provs = dict(base.get("providers")) if isinstance(base.get("providers"), dict) else {}
                ol = dict(provs.get("ollama")) if isinstance(provs.get("ollama"), dict) else {}
                if raw_url:
                    ol["baseUrl"] = raw_url.rstrip("/")
                    provs["ollama"] = ol
                    base["providers"] = provs
                else:
                    ol.pop("baseUrl", None)
                    if ol:
                        provs["ollama"] = ol
                    else:
                        provs.pop("ollama", None)
                    if provs:
                        base["providers"] = provs
                    else:
                        base.pop("providers", None)
                return base

            update_json(cfg_file, _upd_ollama)
            return JSONResponse(_runtime_info())

        valid_str = ", ".join(PROVIDER_ORDER)
        rt = None if body.get("runtime") is None else str(body.get("runtime"))
        if rt is not None and rt not in VALID_RUNTIMES:
            return JSONResponse({"error": f"runtime must be one of: {valid_str}"}, status_code=400)
        if scope == "global":
            if not rt:
                return JSONResponse(
                    {"error": f"the default runtime must be one of: {valid_str}"}, status_code=400
                )

            def _upd_rt_global(cur: Any) -> dict[str, Any]:
                base = dict(cur) if isinstance(cur, dict) else {}
                base["runtime"] = rt
                if isinstance(body.get("ollamaBaseUrl"), str):
                    raw_url = body["ollamaBaseUrl"].strip()
                    provs = dict(base.get("providers")) if isinstance(base.get("providers"), dict) else {}
                    ol = dict(provs.get("ollama")) if isinstance(provs.get("ollama"), dict) else {}
                    if raw_url:
                        ol["baseUrl"] = raw_url.rstrip("/")
                        provs["ollama"] = ol
                        base["providers"] = provs
                    else:
                        ol.pop("baseUrl", None)
                        if ol:
                            provs["ollama"] = ol
                        else:
                            provs.pop("ollama", None)
                        if provs:
                            base["providers"] = provs
                        else:
                            base.pop("providers", None)
                return base

            update_json(cfg_file, _upd_rt_global)
            print(f"{utc_now()} default runtime: {rt}", flush=True)
            return JSONResponse(_runtime_info())

        key = str(body.get("key") or "")
        if not is_valid_key(key):
            return JSONResponse({"error": "bad ticket key"}, status_code=400)
        if (cond.status(key).get("run") or {}).get("status") == "running":
            return JSONResponse(
                {"error": f"{key} has a run going: change its runtime when it has stopped"},
                status_code=409,
            )
        if not read_state(key):
            return JSONResponse(
                {"error": f"{key} has no state.json yet: it uses the default"}, status_code=404
            )

        def _upd(s: dict[str, Any]) -> dict[str, Any]:
            nxt = dict(s)
            if rt:
                nxt["runtime"] = rt
            else:
                nxt.pop("runtime", None)
            return nxt

        update_state(key, _upd)
        default_conductor.log_line(key, f"runtime {rt or 'back to the default'} for this ticket")
        _schedule_telemetry_push(force=True)
        return JSONResponse({"key": key, "runtime": rt})

    @app.post("/api/models")
    async def api_models(request: Request) -> Response:
        body, err = await read_write(request, "models")
        if err or body is None:
            return err or PlainTextResponse("forbidden", status_code=403)

        def _merge_models(cur: Any) -> dict[str, Any] | None:
            if body.get("reset") is True:
                return None
            out: dict[str, dict[str, str]] = (
                json.loads(json.dumps(cur)) if isinstance(cur, dict) else {}
            )
            incoming = body.get("models") if isinstance(body.get("models"), dict) else {}
            for rt in PROVIDER_ORDER:
                rt_in = incoming.get(rt)
                if not isinstance(rt_in, dict):
                    continue
                for tier in TIERS:
                    if tier not in rt_in:
                        continue
                    v = str("" if rt_in[tier] is None else rt_in[tier]).strip()
                    if v and not MODEL_ID_RE.fullmatch(v):
                        raise SlipwayError(f"not a model id: {v[:60]}", code=400)
                    if v and rt == "claude" and not is_anthropic_model(v):
                        raise SlipwayError(
                            f"Claude runs on Anthropic models only: {v[:60]} is not an Anthropic "
                            "model (use opus, sonnet, haiku or a claude-... id, optionally [1m])",
                            code=400,
                        )
                    out.setdefault(rt, {})
                    if v:
                        out[rt][tier] = v
                    else:
                        out[rt].pop(tier, None)
                if rt in out and not out[rt]:
                    out.pop(rt, None)
            return out if out else None

        if body.get("scope") == "global":
            merged_holder: dict[str, Any] = {"models": None}

            def _upd_global(cur: Any) -> dict[str, Any]:
                base = dict(cur) if isinstance(cur, dict) else {}
                models = _merge_models(base.get("models"))
                merged_holder["models"] = models
                if models:
                    base["models"] = models
                else:
                    base.pop("models", None)
                return base

            update_json(config_path(), _upd_global)
            print(
                f"{utc_now()} models for every ticket: {json.dumps(merged_holder['models'] or 'the defaults')}",
                flush=True,
            )
            return JSONResponse(_runtime_info())

        key = str(body.get("key") or "")
        if not is_valid_key(key):
            return JSONResponse({"error": "bad ticket key"}, status_code=400)
        if (cond.status(key).get("run") or {}).get("status") == "running":
            return JSONResponse(
                {"error": f"{key} has a run going: change its models when it has stopped"},
                status_code=409,
            )
        st = read_state(key)
        if not st:
            return JSONResponse(
                {"error": f"{key} has no state.json yet: it uses the models of every ticket"},
                status_code=404,
            )
        models = _merge_models(st.get("models"))

        def _upd_ticket(s: dict[str, Any]) -> dict[str, Any]:
            nxt = dict(s)
            if models:
                nxt["models"] = models
            else:
                nxt.pop("models", None)
            return nxt

        update_state(key, _upd_ticket)
        default_conductor.log_line(
            key,
            f"models for this ticket: {json.dumps(models) if models else 'the ones of every ticket'}",
        )
        _schedule_telemetry_push(force=True)
        return JSONResponse({"key": key, "models": models})

    # ---------- WebSocket routes ----------

    @app.websocket("/api/ws/telemetry")
    async def ws_telemetry(ws: WebSocket) -> None:
        host = ws.headers.get("host", "")
        origin = ws.headers.get("origin", "")
        if host not in allowed_hosts or (origin and origin not in allowed_origins):
            await ws.close(code=1008)
            return
        if not origin:
            # Browser WS connections always send Origin; reject missing Origin for strict parity
            await ws.close(code=1008)
            return
        await telemetry_hub.serve(ws, lambda: asyncio.to_thread(overview_now))

    @app.websocket("/api/term")
    async def ws_term(ws: WebSocket) -> None:
        host = ws.headers.get("host", "")
        origin = ws.headers.get("origin", "")
        if host not in allowed_hosts or origin not in allowed_origins:
            await ws.close(code=1008)
            return
        if not can_write_ws(ws):
            await ws.close(code=1008)
            return
        raw_proto = ws.headers.get("sec-websocket-protocol", "")
        header_protos = [p.strip() for p in raw_proto.split(",") if p.strip()]
        scope_protos = [str(p).strip() for p in (ws.scope.get("subprotocols") or [])]
        if "slipway-term" not in header_protos and "slipway-term" not in scope_protos:
            await ws.close(code=1008)
            return
        await ws.accept(subprotocol="slipway-term")
        await term_mgr.attach(ws)

    # ---------- Root & static UI assets ----------

    @app.get("/")
    async def root_page(request: Request, t: str | None = None, r: str | None = None) -> Response:
        if t is not None:
            if not same_token(t):
                return PlainTextResponse(
                    "This link is from an earlier slipway-dashboard run. "
                    "Use the link it printed this time.",
                    status_code=403,
                )
            route_re = re.compile(rf"^#/({key_src()}(/[\w-]+){{0,2}})?$")
            back = r if (r and route_re.fullmatch(r)) else ""
            resp = RedirectResponse(url=f"/{back}", status_code=302)
            resp.set_cookie(
                key=COOKIE_NAME,
                value=token,
                httponly=True,
                samesite="strict",
                path="/",
            )
            return resp

        index_file = resolved_dist / "index.html"
        if not index_file.is_file():
            return Response(content=NOT_BUILT_HTML, status_code=503, media_type="text/html; charset=utf-8")

        nonce = secrets.token_urlsafe(16)
        html_text = index_file.read_text(encoding="utf-8")
        html_text = NONCE_META_RE.sub(f'<meta name="slipway-nonce" content="{nonce}">', html_text, count=1)
        csp = base_csp.replace("style-src 'self'", f"style-src 'self' 'nonce-{nonce}'")
        return Response(
            content=html_text,
            status_code=200,
            media_type="text/html; charset=utf-8",
            headers={**base_headers, "Content-Security-Policy": csp},
        )

    @app.get("/{asset_path:path}")
    async def static_asset(asset_path: str) -> Response:
        found = _dist_file(resolved_dist, f"/{asset_path}")
        if not found:
            return PlainTextResponse("not found", status_code=404)
        file_path, mime = found
        return Response(content=file_path.read_bytes(), media_type=mime)

    return app

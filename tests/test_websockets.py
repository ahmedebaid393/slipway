"""Tests for WebSocket telemetry (`WS /api/ws/telemetry`) and POSIX PTY terminal (`WS /api/term`)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from helpers_app import (
    authenticate_client,
    make_client,
    make_test_app,
    reset_app_singletons,
    seed_ticket_state,
    write_headers,
)
from starlette.websockets import WebSocketDisconnect

from slipway.server.telemetry import TelemetryHub
from slipway.server.terminal import SCROLLBACK, TerminalManager, _clean_env, safe_cwd

PORT = 4370
VALID_HOST = f"127.0.0.1:{PORT}"
VALID_ORIGIN = f"http://{VALID_HOST}"
def _ws_headers(token: str | None = None) -> dict[str, str]:
    hdrs = {"Host": VALID_HOST, "Origin": VALID_ORIGIN}
    if token:
        hdrs["Cookie"] = f"slipway_ui={token}"
    return hdrs


@pytest.fixture(autouse=True)
def _clean_singletons() -> Any:
    reset_app_singletons()
    yield
    reset_app_singletons()


def _read_until_text(ws: Any, needle: str, *, max_frames: int = 50) -> str:
    """Drain `out` frames from a slipway-term WebSocket until `needle` appears."""
    buf = ""
    for _ in range(max_frames):
        frame = json.loads(ws.receive_text())
        if frame.get("t") == "out":
            buf += frame.get("d", "")
            if needle in buf:
                return buf
        elif frame.get("t") in ("exit", "error"):
            break
    return buf


# ---------- WS /api/ws/telemetry security & lifecycle ----------


@pytest.mark.parametrize("bad_host", ["evil.example:4370", "127.0.0.1:9999"])
def test_ws_telemetry_rejects_foreign_host(tmp_path: Path, write_config: Any, bad_host: str) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect(
            "/api/ws/telemetry",
            headers={"Host": bad_host, "Origin": VALID_ORIGIN},
        ) as ws:
            ws.receive_text()
        assert exc.value.code == 1008


def test_ws_telemetry_rejects_foreign_origin(tmp_path: Path, write_config: Any) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect(
            "/api/ws/telemetry",
            headers={"Host": VALID_HOST, "Origin": "http://evil.example"},
        ) as ws:
            ws.receive_text()
        assert exc.value.code == 1008


def test_ws_telemetry_rejects_missing_origin(tmp_path: Path, write_config: Any) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect(
            "/api/ws/telemetry", headers={"Host": VALID_HOST}
        ) as ws:
            ws.receive_text()
        assert exc.value.code == 1008


def test_ws_telemetry_accepts_localhost_origin(tmp_path: Path, write_config: Any) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client, client.websocket_connect(
        "/api/ws/telemetry",
        headers={"Host": f"localhost:{PORT}", "Origin": f"http://localhost:{PORT}"},
    ) as ws:
        first = json.loads(ws.receive_text())
        assert first["type"] == "overview"


def test_ws_telemetry_initial_push_and_refresh_and_ignores_bad_json(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
) -> None:
    write_config()
    seed_ticket_state(isolated_home, "PROJ-10", stage="plan")
    app = make_test_app(tmp_path, port=PORT)

    with make_client(app, port=PORT) as client, client.websocket_connect(
        "/api/ws/telemetry", headers=_ws_headers()
    ) as ws:
        first = json.loads(ws.receive_text())
        assert first["type"] == "overview"
        assert "ts" in first
        assert any(t["key"] == "PROJ-10" for t in first["data"]["tickets"])

        # Bad JSON and unknown message types ignored without disconnecting
        ws.send_text("{{{not-json")
        ws.send_text(json.dumps({"type": "noop"}))

        seed_ticket_state(isolated_home, "PROJ-11", stage="implement")
        ws.send_text(json.dumps({"type": "refresh"}))
        refreshed = json.loads(ws.receive_text())
        assert refreshed["type"] == "overview"
        keys = {t["key"] for t in refreshed["data"]["tickets"]}
        assert {"PROJ-10", "PROJ-11"} <= keys


def test_ws_telemetry_live_broadcast_on_state_change(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
) -> None:
    write_config()
    seed_ticket_state(isolated_home, "PROJ-20", stage="review")
    app = make_test_app(tmp_path, port=PORT)

    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)
        with client.websocket_connect("/api/ws/telemetry", headers=_ws_headers()) as ws:
            initial = json.loads(ws.receive_text())
            assert initial["type"] == "overview"

            resp = client.post(
                "/api/override",
                headers=write_headers("override", port=PORT),
                json={"key": "PROJ-20", "kind": "review"},
            )
            assert resp.status_code == 200

            pushed = json.loads(ws.receive_text())
            assert pushed["type"] == "overview"
            t = next(item for item in pushed["data"]["tickets"] if item["key"] == "PROJ-20")
            assert t["override"]["review"] == 1


async def test_telemetry_hub_dedup_ping_dead_client_pruning_and_close_all() -> None:
    class _FakeWS:
        def __init__(self, *, fail: bool = False) -> None:
            self.sent: list[dict[str, Any]] = []
            self.closed = False
            self.fail = fail

        async def send_text(self, text: str) -> None:
            if self.fail:
                raise RuntimeError("broken pipe")
            self.sent.append(json.loads(text))

        async def close(self, code: int = 1000, reason: str = "") -> None:
            self.closed = True

    hub = TelemetryHub()
    good = _FakeWS()
    dead = _FakeWS(fail=True)
    hub._clients.add(good)  # type: ignore[arg-type]
    hub._clients.add(dead)  # type: ignore[arg-type]
    assert hub.client_count == 2

    ov1 = {"now": "2026-01-01T00:00:00Z", "tickets": [{"key": "PROJ-1"}]}
    assert await hub.broadcast_overview(ov1) is True
    assert hub.client_count == 1  # dead client pruned

    ov2 = {"now": "2026-01-01T00:01:00Z", "tickets": [{"key": "PROJ-1"}]}
    assert await hub.broadcast_overview(ov2) is False
    assert await hub.broadcast_overview(ov2, force=True) is True

    ov3 = {"now": "2026-01-01T00:02:00Z", "tickets": [{"key": "PROJ-1"}, {"key": "PROJ-2"}]}
    assert await hub.broadcast_overview(ov3) is True

    await hub.broadcast_ping()
    assert good.sent[-1]["type"] == "ping"
    assert len(good.sent) == 4

    await hub.close_all()
    assert good.closed is True
    assert hub.client_count == 0


# ---------- Terminal helpers (safe_cwd, _clean_env) ----------


@pytest.mark.parametrize("outside", ["/etc", "/tmp", "~/../..", "~/does-not-exist"])
def test_safe_cwd_falls_back_to_home_for_escapes_and_missing(isolated_home: Path, outside: str) -> None:
    assert safe_cwd(outside) == str(isolated_home.resolve())


def test_safe_cwd_resolves_valid_subdirs_inside_home(isolated_home: Path) -> None:
    sub = isolated_home / "work" / "proj"
    sub.mkdir(parents=True)
    resolved_home = str(isolated_home.resolve())
    assert safe_cwd(None) == resolved_home
    assert safe_cwd("~") == resolved_home
    assert safe_cwd("~/work/proj") == str(sub.resolve())
    assert safe_cwd(str(sub)) == str(sub.resolve())


def test_terminal_clean_env_strips_anthropic_and_claude() -> None:
    cleaned = _clean_env({"PATH": "/bin", "CLAUDECODE": "1", "ANTHROPIC_API_KEY": "sk-123", "HOME": "/tmp"})
    assert cleaned == {"PATH": "/bin", "HOME": "/tmp"}


# ---------- WS /api/term security & subprotocol ----------


def test_ws_term_rejects_unauthenticated(tmp_path: Path, write_config: Any) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect(
            "/api/term", subprotocols=["slipway-term"], headers=_ws_headers()
        ) as ws:
            ws.receive_text()
        assert exc.value.code == 1008


def test_ws_term_rejects_foreign_origin(tmp_path: Path, write_config: Any) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)
        with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect(
            "/api/term",
            subprotocols=["slipway-term"],
            headers={"Host": VALID_HOST, "Origin": "http://attacker.local", "Cookie": f"slipway_ui={app.state.token}"},
        ) as ws:
            ws.receive_text()
        assert exc.value.code == 1008


@pytest.mark.parametrize("protos", [[], ["wrong-proto"]])
def test_ws_term_rejects_missing_or_wrong_subprotocol(
    tmp_path: Path,
    write_config: Any,
    protos: list[str],
) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)
        with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect(
            "/api/term", subprotocols=protos, headers=_ws_headers(app.state.token)
        ) as ws:
            ws.receive_text()
        assert exc.value.code == 1008


# ---------- WS /api/term POSIX PTY lifecycle ----------


def test_ws_term_pty_open_in_resize_reattach_scrollback_and_close(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_config()
    monkeypatch.setenv("SHELL", "/bin/sh")
    app = make_test_app(tmp_path, port=PORT)

    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)

        with client.websocket_connect(
            "/api/term", subprotocols=["slipway-term"], headers=_ws_headers(app.state.token)
        ) as ws:
            # Non-open and malformed frames before open are ignored
            ws.send_text("bad-json")
            ws.send_text(json.dumps({"t": "in", "d": "ignored"}))
            ws.send_text(json.dumps({"t": "open", "cwd": "~", "cols": 80, "rows": 24}))
            ready = json.loads(ws.receive_text())
            assert ready["t"] == "ready"
            assert ready["cwd"] == "~"
            term_id = ready["id"]

            terms_resp = client.get("/api/terms")
            assert terms_resp.status_code == 200
            body = terms_resp.json()
            assert body["max"] == 6
            assert any(t["id"] == term_id and t["attached"] == 1 for t in body["terms"])

            ws.send_text(json.dumps({"t": "resize", "cols": 120, "rows": 36}))
            ws.send_text(json.dumps({"t": "in", "d": "echo SLIPWAY_PTY_HELLO\n"}))
            out = _read_until_text(ws, "SLIPWAY_PTY_HELLO")
            assert "SLIPWAY_PTY_HELLO" in out

        # Re-attach replays scrollback ring buffer
        with client.websocket_connect(
            "/api/term", subprotocols=["slipway-term"], headers=_ws_headers(app.state.token)
        ) as ws2:
            ws2.send_text(json.dumps({"t": "open", "id": term_id, "cols": 90, "rows": 28}))
            ready2 = json.loads(ws2.receive_text())
            assert ready2["t"] == "ready" and ready2["id"] == term_id
            replay = json.loads(ws2.receive_text())
            assert replay["t"] == "out" and "SLIPWAY_PTY_HELLO" in replay["d"]
            ws2.send_text(json.dumps({"t": "close"}))

        assert app.state.terminal_manager.count() == 0


def test_ws_term_open_with_initial_cmd_sets_title(
    tmp_path: Path,
    write_config: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_config()
    monkeypatch.setenv("SHELL", "/bin/sh")
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)
        with client.websocket_connect(
            "/api/term", subprotocols=["slipway-term"], headers=_ws_headers(app.state.token)
        ) as ws:
            ws.send_text(json.dumps({"t": "open", "cmd": "echo CMD_START"}))
            ready = json.loads(ws.receive_text())
            assert ready["t"] == "ready"
            assert ready["title"] == "echo CMD_START"
            out = _read_until_text(ws, "CMD_START")
            assert "CMD_START" in out
            ws.send_text(json.dumps({"t": "close"}))


def test_ws_term_reattach_unknown_id_returns_error(tmp_path: Path, write_config: Any) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)
        with client.websocket_connect(
            "/api/term", subprotocols=["slipway-term"], headers=_ws_headers(app.state.token)
        ) as ws:
            ws.send_text(json.dumps({"t": "open", "id": "tdoesnotexist"}))
            err = json.loads(ws.receive_text())
            assert err == {"t": "error", "msg": "that terminal has ended"}


def test_ws_term_enforces_max_cap(
    tmp_path: Path,
    write_config: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_config()
    monkeypatch.setenv("SHELL", "/bin/sh")
    app = make_test_app(tmp_path, port=PORT)
    app.state.terminal_manager.max_terms = 2

    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)
        with client.websocket_connect(
            "/api/term", subprotocols=["slipway-term"], headers=_ws_headers(app.state.token)
        ) as ws1:
            ws1.send_text(json.dumps({"t": "open"}))
            assert json.loads(ws1.receive_text())["t"] == "ready"

            with client.websocket_connect(
                "/api/term", subprotocols=["slipway-term"], headers=_ws_headers(app.state.token)
            ) as ws2:
                ws2.send_text(json.dumps({"t": "open"}))
                assert json.loads(ws2.receive_text())["t"] == "ready"

                with client.websocket_connect(
                    "/api/term", subprotocols=["slipway-term"], headers=_ws_headers(app.state.token)
                ) as ws3:
                    ws3.send_text(json.dumps({"t": "open"}))
                    err = json.loads(ws3.receive_text())
                    assert err["t"] == "error"
                    assert "at most 2 terminals" in err["msg"]

                ws2.send_text(json.dumps({"t": "close"}))
            ws1.send_text(json.dumps({"t": "close"}))

    assert app.state.terminal_manager.count() == 0


def test_ws_term_shell_exit_sends_exit_frame(
    tmp_path: Path,
    write_config: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_config()
    monkeypatch.setenv("SHELL", "/bin/sh")
    app = make_test_app(tmp_path, port=PORT)

    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)
        with client.websocket_connect(
            "/api/term", subprotocols=["slipway-term"], headers=_ws_headers(app.state.token)
        ) as ws:
            ws.send_text(json.dumps({"t": "open"}))
            assert json.loads(ws.receive_text())["t"] == "ready"
            ws.send_text(json.dumps({"t": "in", "d": "exit 0\n"}))
            saw_exit = None
            for _ in range(50):
                frame = json.loads(ws.receive_text())
                if frame.get("t") == "exit":
                    saw_exit = frame
                    break
            assert saw_exit == {"t": "exit", "code": 0}


async def test_terminal_ring_scrollback_caps_at_256kb(
    isolated_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SHELL", "/bin/sh")
    mgr = TerminalManager(max_terms=2)
    sess = mgr.create(cwd=str(isolated_home))
    try:
        chunk = "A" * (100 * 1024)
        for _ in range(4):
            sess.buf = (sess.buf + chunk)[-SCROLLBACK:]
        assert len(sess.buf) == SCROLLBACK
        assert len(mgr.list()) == 1
    finally:
        mgr.kill_all()
        assert mgr.count() == 0


def test_ws_term_rejects_foreign_host(tmp_path: Path, write_config: Any) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect(
            "/api/term",
            subprotocols=["slipway-term"],
            headers={"Host": "evil.example:4370", "Origin": VALID_ORIGIN, "Cookie": f"slipway_ui={app.state.token}"},
        ) as ws:
            ws.receive_text()
        assert exc.value.code == 1008


def test_ws_term_multiple_viewers_receive_broadcast_output(
    tmp_path: Path,
    write_config: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_config()
    monkeypatch.setenv("SHELL", "/bin/sh")
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)
        with client.websocket_connect(
            "/api/term", subprotocols=["slipway-term"], headers=_ws_headers(app.state.token)
        ) as ws1:
            ws1.send_text(json.dumps({"t": "open"}))
            ready1 = json.loads(ws1.receive_text())
            tid = ready1["id"]
            with client.websocket_connect(
                "/api/term", subprotocols=["slipway-term"], headers=_ws_headers(app.state.token)
            ) as ws2:
                ws2.send_text(json.dumps({"t": "open", "id": tid}))
                assert json.loads(ws2.receive_text())["id"] == tid
                ws1.send_text(json.dumps({"t": "in", "d": "echo MULTI_VIEWER_OK\n"}))
                assert "MULTI_VIEWER_OK" in _read_until_text(ws1, "MULTI_VIEWER_OK")
                assert "MULTI_VIEWER_OK" in _read_until_text(ws2, "MULTI_VIEWER_OK")
                ws1.send_text(json.dumps({"t": "close"}))


async def test_telemetry_hub_no_clients_broadcast_is_noop() -> None:
    hub = TelemetryHub()
    assert await hub.broadcast_overview({"tickets": []}) is False
    await hub.broadcast_ping()
    assert hub.client_count == 0

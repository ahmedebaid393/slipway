"""Unit and integration tests for ``slipway.egress_proxy``, ``slipway.egress_policy``, and fail-closed launch."""

from __future__ import annotations

import asyncio
import http.server
import socket
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from slipway import egress_policy, sandbox_exec
from slipway.egress_proxy import (
    PROVIDER_ALLOWED_HOSTS,
    EgressAllowlistProxy,
    EgressProxyError,
    is_allowed_host,
    is_forbidden_ip,
    normalize_host,
    resolve_safe_ip,
)
from slipway.runners import sandbox_launch


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("GitHub.COM.", "github.com"),
        ("user@api.github.com:443", "api.github.com"),
        ("github.com@evil.com", "evil.com"),
        ("[::1]:8080", "::1"),
    ],
)
def test_normalize_host(raw: str, expected: str) -> None:
    assert normalize_host(raw) == expected


@pytest.mark.parametrize(
    ("host", "allowed", "expected"),
    [
        ("evilgithub.com", ("github.com",), False),
        ("github.com.attacker", ("github.com",), False),
        ("github.com.evil.test", ("github.com",), False),
        ("github.com@evil.com", ("github.com",), False),
        ("api.github.com", ("github.com",), True),
        ("github.com", ("github.com",), True),
        ("evil.localhost", ("localhost",), False),
        ("evil.127.0.0.1", ("127.0.0.1",), False),
        ("0177.0.0.1", ("github.com",), False),
        ("2130706433", ("github.com",), False),
        ("0x7f000001", ("github.com",), False),
        ("api.openai.com", PROVIDER_ALLOWED_HOSTS["codex"], True),
        ("generativelanguage.googleapis.com", PROVIDER_ALLOWED_HOSTS["codex"], False),
        ("generativelanguage.googleapis.com", PROVIDER_ALLOWED_HOSTS["gemini"], True),
        ("api.openai.com", PROVIDER_ALLOWED_HOSTS["gemini"], False),
    ],
)
def test_is_allowed_host_strict_rules(
    host: str, allowed: tuple[str, ...], expected: bool
) -> None:
    assert is_allowed_host(host, allowed) is expected


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "127.1",
        "0177.0.0.1",
        "0x7f000001",
        "2130706433",
        "::1",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
        "::ffff:169.254.169.254",
        "2002:7f00:0001::1",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.5",
        "100.64.0.1",
        "169.254.169.254",
        "fe80::1",
        "fc00::1",
        "fd12:3456::1",
        "0.0.0.0",
        "::",
    ],
)
def test_is_forbidden_ip_blocks_private_loopback_metadata_and_alt_encodings(ip: str) -> None:
    assert is_forbidden_ip(ip) is True


def test_is_forbidden_ip_allows_public_ipv4_and_ipv6() -> None:
    assert is_forbidden_ip("93.184.216.34") is False
    assert is_forbidden_ip("2606:2800:220:1:248:1893:25c8:1946") is False


def test_resolve_safe_ip_rejects_mixed_record_dns_rebinding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If ANY A/AAAA record resolves to a forbidden address, reject the entire host."""

    def _mixed_getaddrinfo(host: str, port: int, type: int = 0) -> list[Any]:
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port)),
        ]

    monkeypatch.setattr(egress_policy.socket, "getaddrinfo", _mixed_getaddrinfo)
    assert resolve_safe_ip("api.openai.com", 443, allow_loopback=False) is None


def test_resolve_safe_ip_rejects_ipv6_mapped_loopback_from_dns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _v6_rebind(host: str, port: int, type: int = 0) -> list[Any]:
        return [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::ffff:169.254.169.254", port, 0, 0))]

    monkeypatch.setattr(egress_policy.socket, "getaddrinfo", _v6_rebind)
    assert resolve_safe_ip("api.openai.com", 443, allow_loopback=False) is None


def test_proxy_fails_closed_on_empty_allowlist_and_bind_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(EgressProxyError):
        EgressAllowlistProxy(())

    async def _boom(*args: Any, **kwargs: Any) -> Any:
        raise OSError("address already in use")

    monkeypatch.setattr(asyncio, "start_server", _boom)
    proxy = EgressAllowlistProxy(("api.openai.com",))
    with pytest.raises(EgressProxyError, match="address already in use"):
        proxy.start()


def test_seatbelt_profile_network_modes_fail_closed(tmp_path: Path) -> None:
    wt, tdir = tmp_path / "wt", tmp_path / "ticket"
    # Default mode disables all network access
    default_sb = sandbox_exec.build_seatbelt_profile(worktree=wt, ticket_dir=tdir)
    assert "(deny network*)" in default_sb

    # Unrestricted mode CANNOT be enabled accidentally via allow_network=True or network_mode="unrestricted"
    with pytest.raises(sandbox_exec.SandboxUnavailableError):
        sandbox_exec.build_seatbelt_profile(worktree=wt, ticket_dir=tdir, allow_network=True)
    with pytest.raises(sandbox_exec.SandboxUnavailableError):
        sandbox_exec.build_seatbelt_profile(worktree=wt, ticket_dir=tdir, network_mode="unrestricted")

    # Explicit opt-in succeeds
    unrestricted_sb = sandbox_exec.build_seatbelt_profile(
        worktree=wt,
        ticket_dir=tdir,
        network_mode="unrestricted",
        allow_unrestricted_network=True,
    )
    assert "(deny network*)" not in unrestricted_sb

    # Proxy mode requires valid integer port in 1..65535
    for bad_port in (None, 0, -1, 65536, True):
        with pytest.raises(sandbox_exec.SandboxUnavailableError):
            sandbox_exec.build_seatbelt_profile(
                worktree=wt,
                ticket_dir=tdir,
                network_mode="proxy",
                proxy_port=bad_port,  # type: ignore[arg-type]
            )

    proxy_sb = sandbox_exec.build_seatbelt_profile(
        worktree=wt, ticket_dir=tdir, network_mode="proxy", proxy_port=43210
    )
    assert "(deny network*)" in proxy_sb
    assert '(allow network-outbound (remote tcp "localhost:43210"))' in proxy_sb


async def test_run_proxied_sandboxed_provider_fails_closed_when_proxy_fails(
    isolated_home: Path, tmp_path: Path
) -> None:
    called = False

    class _FailingProxy(EgressAllowlistProxy):
        def start(self) -> int:
            raise OSError("cannot bind loopback port")

    async def _runner(**kwargs: Any) -> Any:
        nonlocal called
        called = True
        yield {"type": "result", "subtype": "success", "is_error": False, "result": "should not run"}

    events = [
        m
        async for m in sandbox_launch.run_proxied_sandboxed_provider(
            runtime="codex",
            key="PROJ-501",
            prompt="hello",
            model="gpt-5-codex",
            cwd=tmp_path,
            env={},
            runner_fn=_runner,
            proxy_cls=_FailingProxy,
        )
    ]
    assert called is False
    assert len(events) == 1
    assert events[0]["is_error"] is True
    assert "fail-closed" in events[0]["result"]


async def test_run_proxied_sandboxed_provider_fails_closed_for_unlisted_runtime(
    tmp_path: Path,
) -> None:
    called = False

    async def _runner(**kwargs: Any) -> Any:
        nonlocal called
        called = True
        yield {"type": "result", "subtype": "success", "is_error": False, "result": "bad"}

    events = [
        m
        async for m in sandbox_launch.run_proxied_sandboxed_provider(
            runtime="unknown-provider",
            key="PROJ-502",
            prompt="hello",
            model="m",
            cwd=tmp_path,
            env={},
            runner_fn=_runner,
        )
    ]
    assert called is False
    assert events[0]["is_error"] is True
    assert "no allowlisted hosts" in events[0]["result"]


def test_proxy_allows_allowlisted_blocks_disallowed_redirects_and_smuggling() -> None:
    class _Upstream(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/redirect-evil":
                self.send_response(302)
                self.send_header("Location", f"http://evil.test:{port}/secret")
                self.end_headers()
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"allowed-ok")

        def log_message(self, *args: object) -> None:
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        with EgressAllowlistProxy(
            ("127.0.0.1",), allow_loopback_upstream=True, allowed_ports=(port,)
        ) as proxy:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": f"http://127.0.0.1:{proxy.port}"})
            )
            # Allowed host succeeds
            with opener.open(f"http://127.0.0.1:{port}/ok", timeout=5) as resp:
                assert resp.status == 200
                assert resp.read() == b"allowed-ok"

            # Disallowed host returns 403
            with pytest.raises(urllib.error.HTTPError) as exc_evil:
                opener.open(f"http://evil.test:{port}/steal", timeout=5)
            assert exc_evil.value.code == 403

            # Redirect from allowed host to disallowed host is blocked (403)
            with pytest.raises(urllib.error.HTTPError) as exc_redir:
                opener.open(f"http://127.0.0.1:{port}/redirect-evil", timeout=5)
            assert exc_redir.value.code == 403

            # Host-header mismatch smuggling on plain HTTP returns 403
            with socket.create_connection(("127.0.0.1", proxy.port), timeout=5) as sock:
                sock.sendall(
                    f"GET http://127.0.0.1:{port}/ok HTTP/1.1\r\nHost: evil.test:{port}\r\n\r\n".encode()
                )
                resp_bytes = sock.recv(1024)
            assert b"403 Forbidden" in resp_bytes

            # Host-header mismatch smuggling on CONNECT returns 403
            with socket.create_connection(("127.0.0.1", proxy.port), timeout=5) as sock:
                sock.sendall(
                    f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\nHost: evil.test:{port}\r\n\r\n".encode()
                )
                resp_bytes = sock.recv(1024)
            assert b"403 Forbidden" in resp_bytes

            # Userinfo in CONNECT target returns 403
            with socket.create_connection(("127.0.0.1", proxy.port), timeout=5) as sock:
                sock.sendall(
                    f"CONNECT user@127.0.0.1:{port} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode()
                )
                resp_bytes = sock.recv(1024)
            assert b"403 Forbidden" in resp_bytes

            # CONNECT tunnel to disallowed host returns 403
            with socket.create_connection(("127.0.0.1", proxy.port), timeout=5) as sock:
                sock.sendall(b"CONNECT evil.test:443 HTTP/1.1\r\nHost: evil.test:443\r\n\r\n")
                resp_bytes = sock.recv(1024)
            assert b"403 Forbidden" in resp_bytes
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.parametrize(
    "target",
    [
        "127.0.0.1:80",
        "0177.0.0.1:80",
        "2130706433:80",
        "0x7f000001:80",
        "[::1]:80",
        "[::ffff:127.0.0.1]:80",
        "169.254.169.254:80",
    ],
)
def test_proxy_blocks_loopback_and_private_ssrf_targets_by_default(target: str) -> None:
    with EgressAllowlistProxy(
        ("127.0.0.1", "::1", "169.254.169.254"),
        allow_loopback_upstream=False,
        allowed_ports=(80,),
    ) as proxy:
        with socket.create_connection(("127.0.0.1", proxy.port), timeout=5) as sock:
            sock.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
            resp_bytes = sock.recv(1024)
        assert b"403 Forbidden" in resp_bytes

"""Unit and integration tests for ``slipway.egress_proxy`` and ``slipway.egress_policy``."""

from __future__ import annotations

import http.server
import socket
import threading
import urllib.error
import urllib.request

import pytest

from slipway.egress_proxy import (
    PROVIDER_ALLOWED_HOSTS,
    EgressAllowlistProxy,
    is_allowed_host,
    is_forbidden_ip,
    normalize_host,
)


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
    ["127.0.0.1", "::1", "10.0.0.1", "192.168.1.5", "169.254.169.254", "0.0.0.0"],
)
def test_is_forbidden_ip_blocks_private_loopback_and_metadata(ip: str) -> None:
    assert is_forbidden_ip(ip) is True


def test_proxy_allows_allowlisted_blocks_disallowed_and_blocks_redirects() -> None:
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
        # Map localhost only for our loopback test server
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

            # CONNECT tunnel to disallowed host returns 403
            with socket.create_connection(("127.0.0.1", proxy.port), timeout=5) as sock:
                sock.sendall(b"CONNECT evil.test:443 HTTP/1.1\r\nHost: evil.test:443\r\n\r\n")
                resp_bytes = sock.recv(1024)
            assert b"403 Forbidden" in resp_bytes
    finally:
        srv.shutdown()
        srv.server_close()


def test_proxy_blocks_loopback_ssrf_by_default() -> None:
    with EgressAllowlistProxy(("127.0.0.1",), allow_loopback_upstream=False, allowed_ports=(80,)) as proxy:
        with socket.create_connection(("127.0.0.1", proxy.port), timeout=5) as sock:
            sock.sendall(b"CONNECT 127.0.0.1:80 HTTP/1.1\r\nHost: 127.0.0.1:80\r\n\r\n")
            resp_bytes = sock.recv(1024)
        assert b"403 Forbidden" in resp_bytes

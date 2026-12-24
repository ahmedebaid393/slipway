"""Local HTTP/HTTPS CONNECT egress allowlist proxy for Seatbelt-sandboxed providers.

Runs in the parent Slipway process (outside the sandbox) bound strictly to
``127.0.0.1:<ephemeral-port>``. The Seatbelt profile denies ALL direct network
access (TCP/UDP/DNS/IPv4/IPv6/raw sockets) except TCP connections to this single
loopback port, so sandboxed processes cannot bypass destination allowlisting via
Python sockets, Node, curl ``--noproxy``, or direct DNS/IP lookups.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from typing import Self
from urllib.parse import urlsplit

from slipway.egress_policy import (
    PROVIDER_ALLOWED_HOSTS,
    EgressProxyError,
    filter_forward_headers,
    is_allowed_host,
    is_forbidden_ip,
    is_ip_literal,
    normalize_host,
    parse_host_port,
    parse_http_headers,
    resolve_safe_ip,
    validate_host_header,
)

__all__ = [
    "PROVIDER_ALLOWED_HOSTS",
    "EgressAllowlistProxy",
    "EgressProxyError",
    "is_allowed_host",
    "is_forbidden_ip",
    "is_ip_literal",
    "normalize_host",
    "parse_host_port",
    "resolve_safe_ip",
]

_MAX_HTTP_BODY_BYTES = 16 * 1024 * 1024


def _send_error(writer: asyncio.StreamWriter, status: str, message: str) -> None:
    body = f"{message}\n".encode()
    resp = (
        f"HTTP/1.1 {status}\r\n"
        f"Content-Type: text/plain\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode() + body
    writer.write(resp)


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            data = await reader.read(65536)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except (OSError, ConnectionError, asyncio.CancelledError):
        pass
    finally:
        with contextlib.suppress(OSError):
            writer.close()


class EgressAllowlistProxy:
    """Threaded asyncio HTTP/CONNECT proxy enforcing destination hostname allowlists."""

    def __init__(
        self,
        allowed_hosts: tuple[str, ...],
        *,
        allow_loopback_upstream: bool = False,
        allowed_ports: tuple[int, ...] = (80, 443),
    ) -> None:
        self.allowed_hosts = tuple(h for h in allowed_hosts if isinstance(h, str) and h.strip())
        if not self.allowed_hosts:
            raise EgressProxyError("EgressAllowlistProxy requires a non-empty allowed_hosts list")
        self.allow_loopback_upstream = allow_loopback_upstream
        self.allowed_ports = tuple(allowed_ports)
        self.port: int = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server: asyncio.AbstractServer | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._start_error: BaseException | None = None
        self._stop_event: asyncio.Event | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    def proxy_env(self) -> dict[str, str]:
        url = f"http://127.0.0.1:{self.port}"
        return {
            "HTTP_PROXY": url,
            "HTTPS_PROXY": url,
            "ALL_PROXY": url,
            "http_proxy": url,
            "https_proxy": url,
            "all_proxy": url,
            "NO_PROXY": "",
            "no_proxy": "",
        }

    def start(self) -> int:
        if self._thread is not None:
            return self.port
        self._thread = threading.Thread(target=self._run_loop, name="slipway-egress-proxy", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=5.0) or self.port == 0:
            err = self._start_error
            raise EgressProxyError(f"Failed to start Slipway egress allowlist proxy: {err or 'timeout'}")
        return self.port

    def stop(self) -> None:
        loop, stop_ev = self._loop, self._stop_event
        if loop is not None and stop_ev is not None and not loop.is_closed():
            loop.call_soon_threadsafe(stop_ev.set)
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.stop()

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._serve())
        finally:
            loop.close()

    def _on_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.create_task(self._handle(reader, writer))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _serve(self) -> None:
        self._stop_event = asyncio.Event()
        try:
            self._server = await asyncio.start_server(self._on_client, "127.0.0.1", 0)
            self.port = int(self._server.sockets[0].getsockname()[1])
        except BaseException as exc:  # noqa: BLE001
            self._start_error = exc
            self._ready.set()
            return
        self._ready.set()
        await self._stop_event.wait()
        self._server.close()
        for t in list(self._tasks):
            t.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        with contextlib.suppress(OSError):
            await self._server.wait_closed()

    async def _resolve_ip(self, host: str, port: int) -> str | None:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            None, lambda: resolve_safe_ip(host, port, allow_loopback=self.allow_loopback_upstream)
        )

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10.0)
        except (OSError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.CancelledError):
            with contextlib.suppress(OSError):
                writer.close()
            return

        parsed_head = parse_http_headers(head)
        if parsed_head is None:
            _send_error(writer, "400 Bad Request", "Malformed proxy request")
            return await self._close_writer(writer)
        (method, target, version), headers = parsed_head

        if method == "CONNECT":
            if "@" in target:
                _send_error(writer, "403 Forbidden", "Userinfo not permitted in CONNECT target")
                return await self._close_writer(writer)
            try:
                host, port = parse_host_port(target, 443)
            except ValueError:
                _send_error(writer, "400 Bad Request", "Invalid CONNECT target")
                return await self._close_writer(writer)
            if not validate_host_header(headers, host, port, 443):
                _send_error(writer, "403 Forbidden", "Host header mismatch")
                return await self._close_writer(writer)
            return await self._handle_tunnel(reader, writer, host, port, connect_reply=True)

        parsed = urlsplit(target)
        if parsed.scheme != "http" or not parsed.netloc:
            _send_error(writer, "403 Forbidden", "Proxy requires absolute http:// URL or CONNECT")
            return await self._close_writer(writer)
        try:
            port = parsed.port or 80
        except ValueError:
            _send_error(writer, "400 Bad Request", "Invalid URL port")
            return await self._close_writer(writer)

        host = parsed.hostname or ""
        if not validate_host_header(headers, host, port, 80):
            _send_error(writer, "403 Forbidden", "Host header mismatch")
            return await self._close_writer(writer)
        if not is_allowed_host(parsed.netloc, self.allowed_hosts) or port not in self.allowed_ports:
            _send_error(writer, "403 Forbidden", f"Blocked by Slipway egress allowlist: {normalize_host(parsed.netloc)}")
            return await self._close_writer(writer)

        filtered = filter_forward_headers(headers)
        if filtered is None:
            _send_error(writer, "400 Bad Request", "Unsupported Transfer-Encoding or invalid Content-Length")
            return await self._close_writer(writer)
        fwd_headers, content_length = filtered
        if content_length > _MAX_HTTP_BODY_BYTES:
            _send_error(writer, "413 Payload Too Large", "Request body exceeds proxy limit")
            return await self._close_writer(writer)

        safe_ip = await self._resolve_ip(host, port)
        if not safe_ip:
            _send_error(writer, "403 Forbidden", f"Blocked upstream IP resolution: {host}")
            return await self._close_writer(writer)

        body = b""
        if content_length > 0:
            try:
                body = await asyncio.wait_for(reader.readexactly(content_length), timeout=15.0)
            except (OSError, TimeoutError, asyncio.IncompleteReadError):
                _send_error(writer, "400 Bad Request", "Incomplete request body")
                return await self._close_writer(writer)

        path = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
        payload = ("\r\n".join([f"{method} {path} {version}", *fwd_headers]) + "\r\n\r\n").encode("latin-1") + body
        try:
            up_r, up_w = await asyncio.wait_for(asyncio.open_connection(safe_ip, port), timeout=10.0)
            up_w.write(payload)
            await up_w.drain()
            if up_w.can_write_eof():
                up_w.write_eof()
        except (OSError, TimeoutError) as exc:
            _send_error(writer, "502 Bad Gateway", f"Upstream connection failed: {exc}")
            return await self._close_writer(writer)

        await _pipe(up_r, writer)
        with contextlib.suppress(OSError):
            up_w.close()

    async def _handle_tunnel(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        host: str,
        port: int,
        *,
        connect_reply: bool,
    ) -> None:
        if not is_allowed_host(host, self.allowed_hosts) or port not in self.allowed_ports:
            _send_error(writer, "403 Forbidden", f"Blocked by Slipway egress allowlist: {normalize_host(host)}")
            return await self._close_writer(writer)
        safe_ip = await self._resolve_ip(host, port)
        if not safe_ip:
            _send_error(writer, "403 Forbidden", f"Blocked upstream IP resolution: {host}")
            return await self._close_writer(writer)
        try:
            up_r, up_w = await asyncio.wait_for(asyncio.open_connection(safe_ip, port), timeout=10.0)
        except (OSError, TimeoutError) as exc:
            _send_error(writer, "502 Bad Gateway", f"Upstream connection failed: {exc}")
            return await self._close_writer(writer)
        if connect_reply:
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
        await asyncio.gather(_pipe(reader, up_w), _pipe(up_r, writer))

    @staticmethod
    async def _close_writer(writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(OSError):
            await writer.drain()
        with contextlib.suppress(OSError):
            writer.close()

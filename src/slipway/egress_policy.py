"""Hostname, port, and SSRF-safe IP allowlist policies for Slipway egress proxying."""

from __future__ import annotations

import ipaddress
import socket

PROVIDER_ALLOWED_HOSTS: dict[str, tuple[str, ...]] = {
    "ollama": (),
    "codex": ("api.openai.com", "chatgpt.com", "auth.openai.com", "github.com", "api.github.com"),
    "gemini": (
        "generativelanguage.googleapis.com",
        "oauth2.googleapis.com",
        "accounts.google.com",
        "cloudcode-pa.googleapis.com",
        "github.com",
        "api.github.com",
    ),
}


def normalize_host(authority: str) -> str:
    """Return lowercase hostname stripped of userinfo, port, IPv6 brackets, and trailing dot."""
    host = authority.rsplit("@", 1)[-1].strip()
    if host.startswith("[") and "]" in host:
        host = host[1 : host.index("]")]
    else:
        host = host.split(":", 1)[0]
    return host.lower().rstrip(".")


def is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def is_allowed_host(authority: str, allowed_hosts: tuple[str, ...]) -> bool:
    """Exact match for localhost/IP literals; strict dot-boundary match for domains."""
    host = normalize_host(authority)
    if not host:
        return False
    for raw_allowed in allowed_hosts:
        allowed = raw_allowed.lower().rstrip(".")
        if not allowed:
            continue
        if host == allowed:
            return True
        if allowed != "localhost" and not is_ip_literal(allowed) and host.endswith("." + allowed):
            return True
    return False


def is_forbidden_ip(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_unspecified
        or ip.is_reserved
    )


def parse_host_port(target: str, default_port: int) -> tuple[str, int]:
    t = target.strip()
    if t.startswith("[") and "]" in t:
        end = t.index("]")
        host = t[1:end]
        rest = t[end + 1 :]
        port = int(rest[1:]) if rest.startswith(":") and rest[1:].isdigit() else default_port
        return host, port
    if ":" in t:
        host, port_s = t.rsplit(":", 1)
        if port_s.isdigit():
            return host, int(port_s)
    return t, default_port


def resolve_safe_ip(host: str, port: int, *, allow_loopback: bool) -> str | None:
    """Resolve host in parent process and reject SSRF/private IPs unless explicitly allowed."""
    norm = normalize_host(host)
    if not norm:
        return None
    try:
        infos = socket.getaddrinfo(norm, port, type=socket.SOCK_STREAM)
    except OSError:
        return None
    for _, _, _, _, sockaddr in infos:
        ip_str = str(sockaddr[0])
        if allow_loopback and ip_str in ("127.0.0.1", "::1"):
            return ip_str
        if not is_forbidden_ip(ip_str):
            return ip_str
    return None

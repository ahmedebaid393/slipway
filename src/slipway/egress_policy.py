"""Hostname, port, alternate-IP, and SSRF-safe DNS policies for Slipway egress proxying."""

from __future__ import annotations

import ipaddress
import socket

from slipway import SlipwayError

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

# Carrier-grade NAT (RFC 6598) and other non-global ranges that must never be reached.
_EXTRA_FORBIDDEN_NETS: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = (
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("2002::/16"),
    ipaddress.ip_network("2001::/32"),
)


class EgressProxyError(SlipwayError):
    """Raised when the local egress allowlist proxy fails to configure or start (fail-closed)."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code=503)


def normalize_host(authority: str) -> str:
    """Return lowercase hostname stripped of userinfo, port, IPv6 brackets, and trailing dot."""
    host = authority.rsplit("@", 1)[-1].strip()
    if host.startswith("[") and "]" in host:
        host = host[1 : host.index("]")]
    else:
        host = host.split(":", 1)[0]
    return host.lower().rstrip(".")


def parse_ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse standard AND alternate IP encodings (decimal, hex, octal, shorthand IPv4, IPv6)."""
    clean = host.strip().strip("[]").split("%", 1)[0]
    if not clean:
        return None
    try:
        return ipaddress.ip_address(clean)
    except ValueError:
        pass
    # Catch octal (0177.0.0.1), hex (0x7f000001), decimal (2130706433), and shorthand (127.1).
    try:
        packed = socket.inet_aton(clean)
        return ipaddress.IPv4Address(packed)
    except OSError:
        return None


def is_ip_literal(host: str) -> bool:
    return parse_ip_literal(host) is not None


def is_allowed_host(authority: str, allowed_hosts: tuple[str, ...]) -> bool:
    """Exact match for localhost/IP literals; strict dot-boundary match for domains."""
    host = normalize_host(authority)
    if not host:
        return False
    parsed_ip = parse_ip_literal(host)
    for raw_allowed in allowed_hosts:
        allowed = raw_allowed.lower().rstrip(".")
        if not allowed:
            continue
        allowed_ip = parse_ip_literal(allowed)
        if parsed_ip is not None or allowed_ip is not None:
            if parsed_ip is not None and allowed_ip is not None and parsed_ip == allowed_ip:
                return True
            continue
        if host == allowed:
            return True
        if allowed != "localhost" and host.endswith("." + allowed):
            return True
    return False


def _is_forbidden_obj(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None and _is_forbidden_obj(ip.ipv4_mapped):
            return True
        if ip.sixtofour is not None and _is_forbidden_obj(ip.sixtofour):
            return True
        if ip.teredo is not None:
            return True
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_unspecified
        or ip.is_reserved
        or not ip.is_global
    ):
        return True
    return any(ip in net for net in _EXTRA_FORBIDDEN_NETS if ip.version == net.version)


def is_forbidden_ip(ip_str: str) -> bool:
    """Return True if an IP (including IPv4-mapped IPv6 & alternate encodings) is prohibited."""
    parsed = parse_ip_literal(ip_str)
    if parsed is None:
        return True
    return _is_forbidden_obj(parsed)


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
    """Resolve host in parent process and validate ALL returned IPs (blocks DNS rebinding/SSRF).

    If ANY resolved A or AAAA record points to a prohibited IP range, the entire
    resolution is rejected so a dual-record or rebinding response cannot slip through.
    """
    norm = normalize_host(host)
    if not norm:
        return None
    literal = parse_ip_literal(norm)
    if literal is not None:
        canonical = str(literal)
        if allow_loopback and canonical in ("127.0.0.1", "::1"):
            return canonical
        return None if _is_forbidden_obj(literal) else canonical

    try:
        infos = socket.getaddrinfo(norm, port, type=socket.SOCK_STREAM)
    except OSError:
        return None
    if not infos:
        return None

    chosen: str | None = None
    for _, _, _, _, sockaddr in infos:
        ip_str = str(sockaddr[0])
        if allow_loopback and ip_str in ("127.0.0.1", "::1"):
            chosen = chosen or ip_str
            continue
        if is_forbidden_ip(ip_str):
            return None
        chosen = chosen or ip_str
    return chosen

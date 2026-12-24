"""Hostname, port, alternate-IP, header-parsing, and SSRF-safe DNS policies for Slipway egress proxying."""

from __future__ import annotations

import ipaddress
import re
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

_EXTRA_FORBIDDEN_NETS: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = (
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("2002::/16"),
    ipaddress.ip_network("2001::/32"),
)

_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_HOP_BY_HOP_HEADERS = frozenset({
    "connection",
    "keep-alive",
    "proxy-connection",
    "proxy-authorization",
    "proxy-authenticate",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
})


class EgressProxyError(SlipwayError):
    """Raised when the local egress allowlist proxy fails to configure or start (fail-closed)."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code=503)


def normalize_host(authority: str) -> str:
    """Return lowercase hostname stripped of userinfo, port, IPv6 brackets, and trailing dot."""
    host = authority.rsplit("@", 1)[-1].strip()
    if host.startswith("[") and "]" in host:
        host = host[1 : host.index("]")]
    elif host.count(":") == 1:
        host = host.split(":", 1)[0]
    # Note: if host contains >=2 colons, it is an unbracketed IPv6 literal — do NOT split on ':'.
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
        if rest == "":
            return host, default_port
        if rest.startswith(":") and rest[1:].isdigit():
            return host, int(rest[1:])
        raise ValueError(f"invalid port in target: {target!r}")
    if t.count(":") == 1:
        host, port_s = t.rsplit(":", 1)
        if not port_s.isdigit():
            raise ValueError(f"invalid port in target: {target!r}")
        return host, int(port_s)
    return t, default_port


def parse_http_headers(
    raw_head: bytes,
) -> tuple[tuple[str, str, str], list[tuple[str, str]]] | None:
    """Strictly parse an HTTP/1.x request head; reject bare CR/LF, obs-fold, or malformed names."""
    if not raw_head.endswith(b"\r\n\r\n"):
        return None
    body = raw_head[:-4]
    # Reject bare CR or bare LF anywhere outside valid CRLF separators.
    if b"\r" in body.replace(b"\r\n", b"") or b"\n" in body.replace(b"\r\n", b""):
        return None
    lines = body.decode("latin-1").split("\r\n")
    if not lines:
        return None
    parts = lines[0].split(" ")
    if len(parts) != 3 or parts[2] not in ("HTTP/1.0", "HTTP/1.1"):
        return None
    headers: list[tuple[str, str]] = []
    for line in lines[1:]:
        if not line or line[0] in (" ", "\t") or ":" not in line:
            return None
        name, val = line.split(":", 1)
        if not _HEADER_NAME_RE.fullmatch(name):
            return None
        headers.append((name, val.strip()))
    return (parts[0].upper(), parts[1], parts[2]), headers


def validate_host_header(
    headers: list[tuple[str, str]], expected_host: str, expected_port: int, default_port: int
) -> bool:
    """Verify at most one Host header exists, is non-empty, and matches target host (and port)."""
    host_vals = [val for name, val in headers if name.lower() == "host"]
    if len(host_vals) > 1:
        return False
    if not host_vals:
        return True
    raw_val = host_vals[0]
    if not raw_val or "@" in raw_val:
        return False
    try:
        hdr_host, hdr_port = parse_host_port(raw_val, default_port)
    except ValueError:
        return False
    norm_hdr = normalize_host(hdr_host)
    if not norm_hdr or norm_hdr != normalize_host(expected_host):
        return False
    return not (":" in raw_val and not raw_val.endswith("]") and hdr_port != expected_port)


def filter_forward_headers(headers: list[tuple[str, str]]) -> tuple[list[str], int] | None:
    """Strip hop-by-hop headers, reject Transfer-Encoding, and validate Content-Length."""
    content_length = 0
    seen_cl = False
    out: list[str] = []
    for name, val in headers:
        lname = name.lower()
        if lname == "transfer-encoding":
            return None
        if lname == "content-length":
            if seen_cl or not val.isdigit():
                return None
            seen_cl = True
            content_length = int(val)
            out.append(f"{name}: {val}")
            continue
        if lname in _HOP_BY_HOP_HEADERS:
            continue
        out.append(f"{name}: {val}")
    out.append("Connection: close")
    return out, content_length


def resolve_safe_ip(host: str, port: int, *, allow_loopback: bool) -> str | None:
    """Resolve host in parent process and validate ALL returned IPs (blocks DNS rebinding/SSRF)."""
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

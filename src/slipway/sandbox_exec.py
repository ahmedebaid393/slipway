"""Fail-closed macOS Seatbelt (``/usr/bin/sandbox-exec``) containment wrapper.

Provides real OS-level filesystem and network isolation for execution paths that
do not have their own built-in Seatbelt wrapper (Ollama's ``run_shell`` tool, plus
OpenAI Codex and Google Gemini conductor and headless subprocess runs).

Network modes (fail-closed by default):
- ``"disabled"`` (default): emits ``(deny network*)``, blocking all TCP, UDP,
  DNS, IPv4, IPv6, and raw sockets.
- ``"proxy"``: requires a valid ``proxy_port`` (1..65535); emits ``(deny network*)``
  plus ``(allow network-outbound (remote ip "localhost:<proxy_port>"))`` so child
  processes can only reach Slipway's parent allowlist proxy.
- ``"unrestricted"``: requires explicit ``allow_unrestricted_network=True`` opt-in;
  cannot be reached accidentally.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Literal

from slipway import SlipwayError
from slipway.config import home_dir, slipway_dir

SANDBOX_EXEC_PATH = "/usr/bin/sandbox-exec"
NetworkMode = Literal["disabled", "proxy", "unrestricted"]

HUMAN_ONLY_TICKET_FILES: tuple[str, ...] = (
    "state.json",
    "log.md",
    "approvals.json",
    "override.json",
    "run.lock",
    "STOP",
    "sessions.json",
    "waiting.json",
    "review",
    "transcripts",
)

APPROVED_ENV_TEMPLATES: tuple[str, ...] = (
    ".env.example",
    ".env.sample",
    ".env.dist",
    ".env.template",
)

_SECRET_SUBPATHS: tuple[str, ...] = (".ssh", ".aws", ".config/gh", "Library/Keychains")
_SECRET_FILES: tuple[str, ...] = (".npmrc", ".netrc", ".git-credentials")

_ENV_SECRET_REGEX = r'/\.([Ee][Nn][Vv]([Rr][Cc]|\.[^/]*)?)$'
_NPMRC_REGEX = r'/\.[Nn][Pp][Mm][Rr][Cc]$'
_ENV_TEMPLATE_REGEX = (
    r'/\.[Ee][Nn][Vv]\.'
    r'([Ee][Xx][Aa][Mm][Pp][Ll][Ee]|[Ss][Aa][Mm][Pp][Ll][Ee]|[Dd][Ii][Ss][Tt]|[Tt][Ee][Mm][Pp][Ll][Aa][Tt][Ee])$'
)


class SandboxUnavailableError(SlipwayError):
    """Raised when OS Seatbelt sandboxing cannot be initialized (fail-closed)."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code=503)


def _sbpl_escape(path_str: str) -> str:
    return path_str.replace("\\", "\\\\").replace('"', '\\"')


def _path_variants(raw: str | Path) -> list[str]:
    p = Path(raw)
    variants: list[str] = []
    for candidate in (str(p), str(p.resolve(strict=False))):
        if candidate and candidate not in variants:
            variants.append(candidate)
    return variants


def resolve_sandbox_exec(bin_path: str = SANDBOX_EXEC_PATH) -> str:
    """Return path to macOS ``sandbox-exec``, or raise ``SandboxUnavailableError``."""
    if sys.platform != "darwin":
        raise SandboxUnavailableError(
            "OS Seatbelt sandboxing requires macOS (/usr/bin/sandbox-exec)"
        )
    if os.path.isfile(bin_path) and os.access(bin_path, os.X_OK):
        return bin_path
    found = shutil.which(bin_path)
    if found:
        return found
    raise SandboxUnavailableError(f"sandbox-exec not found or not executable: {bin_path}")


def _append_secret_rules(lines: list[str], home: Path) -> None:
    """Append kernel-enforced secret read/move/link denials (symlinks resolve to target)."""
    ui_token = slipway_dir() / ".ui-token"
    for variant in _path_variants(ui_token):
        lines.append(f'(deny file-read* (literal "{_sbpl_escape(variant)}"))')

    for rel_dir in _SECRET_SUBPATHS:
        for variant in _path_variants(home / rel_dir):
            lines.append(f'(deny file-read* (subpath "{_sbpl_escape(variant)}"))')

    for rel_file in _SECRET_FILES:
        for variant in _path_variants(home / rel_file):
            lines.append(f'(deny file-read* (literal "{_sbpl_escape(variant)}"))')

    # Deny reading AND renaming/linking/modifying ALL .env, .env.* variants, .envrc, and .npmrc.
    # Last matching rule wins in SBPL: re-allow reads only for explicitly approved templates.
    lines.append(f'(deny file-read* (regex #"{_ENV_SECRET_REGEX}"))')
    lines.append(f'(deny file-write* (regex #"{_ENV_SECRET_REGEX}"))')
    lines.append(f'(deny file-read* (regex #"{_NPMRC_REGEX}"))')
    lines.append(f'(deny file-write* (regex #"{_NPMRC_REGEX}"))')
    lines.append(f'(allow file-read* (regex #"{_ENV_TEMPLATE_REGEX}"))')
    # Block Keychain IPC lookups (prevents `/usr/bin/security` credential extraction).
    lines.append('(deny mach-lookup (global-name "com.apple.SecurityServer") (global-name "com.apple.securityd"))')


def _append_network_rules(
    lines: list[str],
    *,
    network_mode: NetworkMode,
    proxy_port: int | None,
    allow_network: bool,
    allow_loopback: bool,
    allow_unrestricted_network: bool,
) -> None:
    """Append fail-closed SBPL network rules; unrestricted requires explicit opt-in."""
    effective_mode = network_mode
    if proxy_port is not None and effective_mode == "disabled":
        effective_mode = "proxy"
    elif allow_network and effective_mode == "disabled":
        effective_mode = "unrestricted"

    if effective_mode == "proxy":
        if proxy_port is None or not isinstance(proxy_port, int) or isinstance(proxy_port, bool):
            raise SandboxUnavailableError("Proxy-restricted sandbox requires a valid integer proxy_port")
        if not (1 <= proxy_port <= 65535):
            raise SandboxUnavailableError(f"Invalid egress proxy port: {proxy_port}")
        lines.append("; Proxy-restricted egress: block all direct TCP/UDP/DNS/IPv4/IPv6/raw sockets.")
        lines.append("(deny network*)")
        lines.append(f'(allow network-outbound (remote tcp "localhost:{proxy_port}"))')
        return

    if effective_mode == "unrestricted":
        if not allow_unrestricted_network:
            raise SandboxUnavailableError(
                "Unrestricted Seatbelt networking requires explicit allow_unrestricted_network=True opt-in"
            )
        lines.append("; EXPLICIT OPT-IN: unrestricted network access enabled by caller.")
        return

    if effective_mode != "disabled":
        raise SandboxUnavailableError(f"Unknown Seatbelt network_mode: {effective_mode!r}")

    lines.append("(deny network*)")
    if allow_loopback:
        lines.append('(allow network-outbound (remote ip "localhost:*"))')


def build_seatbelt_profile(
    *,
    worktree: str | Path,
    ticket_dir: str | Path | None = None,
    repo_gits: Iterable[str | Path] = (),
    extra_write_paths: Iterable[str | Path] = (),
    read_only: bool = False,
    network_mode: NetworkMode = "disabled",
    allow_network: bool = False,
    allow_loopback: bool = False,
    allow_unrestricted_network: bool = False,
    proxy_port: int | None = None,
) -> str:
    """Build a macOS SBPL profile restricting filesystem writes, secret reads, and network."""
    lines: list[str] = [
        "(version 1)",
        "(allow default)",
        "; Deny all filesystem writes by default; allowlist only explicit paths below.",
        "(deny file-write*)",
        '(allow file-write* (literal "/dev/null") (literal "/dev/tty") (literal "/dev/zero"))',
    ]

    write_roots: list[str | Path] = ["/tmp", "/private/tmp"]
    if not read_only:
        write_roots.extend([worktree, *repo_gits, *extra_write_paths])
        if ticket_dir is not None:
            write_roots.append(ticket_dir)

    seen_writes: set[str] = set()
    for root in write_roots:
        for variant in _path_variants(root):
            if variant not in seen_writes:
                seen_writes.add(variant)
                lines.append(f'(allow file-write* (subpath "{_sbpl_escape(variant)}"))')

    if ticket_dir is not None:
        for rel in HUMAN_ONLY_TICKET_FILES:
            target = Path(ticket_dir) / rel
            for variant in _path_variants(target):
                esc = _sbpl_escape(variant)
                if rel in ("review", "transcripts"):
                    lines.append(f'(deny file-write* (subpath "{esc}"))')
                else:
                    lines.append(f'(deny file-write* (literal "{esc}"))')

    _append_secret_rules(lines, home_dir())

    for variant in _path_variants(slipway_dir() / "STOP"):
        lines.append(f'(deny file-write* (literal "{_sbpl_escape(variant)}"))')

    _append_network_rules(
        lines,
        network_mode=network_mode,
        proxy_port=proxy_port,
        allow_network=allow_network,
        allow_loopback=allow_loopback,
        allow_unrestricted_network=allow_unrestricted_network,
    )
    return "\n".join(lines) + "\n"


def write_temp_profile(profile_text: str) -> Path:
    """Persist an SBPL profile to a private temporary file (caller removes after exit)."""
    fd, raw_path = tempfile.mkstemp(prefix="slipway-seatbelt-", suffix=".sb")
    try:
        os.chmod(raw_path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(profile_text)
    except Exception:
        Path(raw_path).unlink(missing_ok=True)
        raise
    return Path(raw_path)


def wrap_command(
    argv: Sequence[str],
    profile_path: str | Path,
    *,
    sandbox_exec_bin: str = SANDBOX_EXEC_PATH,
) -> list[str]:
    """Wrap an argv command inside macOS Seatbelt (fail-closed)."""
    if not argv:
        raise SandboxUnavailableError("Cannot sandbox an empty command")
    sb_bin = resolve_sandbox_exec(sandbox_exec_bin)
    prof = Path(profile_path)
    if not prof.is_file():
        raise SandboxUnavailableError(f"Seatbelt profile file missing: {prof}")
    return [sb_bin, "-f", str(prof), *argv]

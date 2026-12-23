"""Fail-closed macOS Seatbelt (``/usr/bin/sandbox-exec``) containment wrapper.

Provides real OS-level filesystem and network isolation for execution paths that
do not have their own built-in Seatbelt wrapper (Ollama's ``run_shell`` tool, plus
OpenAI Codex and Google Gemini headless subprocess runs).

Network modes:
- **Disabled** (default: ``allow_network=False, proxy_port=None``): denies all
  outbound and inbound network access (TCP/UDP/DNS/IPv4/IPv6/raw sockets).
- **Proxy-restricted** (``proxy_port=<int>``): denies all network access EXCEPT
  TCP connections to the parent process's local allowlist proxy on
  ``127.0.0.1:<proxy_port>``. Sandboxed processes cannot bypass DNS, redirect,
  or IP checks via Python sockets, Node, or raw sockets.
- **Unrestricted** (``allow_network=True`` and ``proxy_port=None``): explicit
  opt-in only; adds no Seatbelt network restrictions.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from collections.abc import Iterable, Sequence
from pathlib import Path

from slipway import SlipwayError
from slipway.config import home_dir, slipway_dir

SANDBOX_EXEC_PATH = "/usr/bin/sandbox-exec"

HUMAN_ONLY_TICKET_FILES: tuple[str, ...] = (
    "state.json",
    "log.md",
    "approvals.json",
    "override.json",
    "run.lock",
    "STOP",
    "sessions.json",
    "review",
)

APPROVED_ENV_TEMPLATES: tuple[str, ...] = (
    ".env.example",
    ".env.sample",
    ".env.dist",
    ".env.template",
)

_SECRET_SUBPATHS: tuple[str, ...] = (".ssh", ".aws")
_SECRET_FILES: tuple[str, ...] = (".npmrc",)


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
    """Append kernel-enforced secret read denials (symlinks resolve to target in Seatbelt)."""
    ui_token = slipway_dir() / ".ui-token"
    for variant in _path_variants(ui_token):
        lines.append(f'(deny file-read* (literal "{_sbpl_escape(variant)}"))')

    for rel_dir in _SECRET_SUBPATHS:
        for variant in _path_variants(home / rel_dir):
            lines.append(f'(deny file-read* (subpath "{_sbpl_escape(variant)}"))')

    for rel_file in _SECRET_FILES:
        for variant in _path_variants(home / rel_file):
            lines.append(f'(deny file-read* (literal "{_sbpl_escape(variant)}"))')

    # Deny reading ALL .env, .env.* variants (.env.production, .env.development,
    # .env.staging, .env.test, .env.local, nested dirs, symlinks) and .envrc.
    # Last matching rule wins in SBPL: re-allow only explicitly approved templates.
    lines.append(r'(deny file-read* (regex #"/\.[Ee][Nn][Vv]([Rr][Cc]|\.[^/]*)?$"))')
    lines.append(
        r'(allow file-read* (regex #"/\.[Ee][Nn][Vv]\.'
        r'([Ee][Xx][Aa][Mm][Pp][Ll][Ee]|[Ss][Aa][Mm][Pp][Ll][Ee]|[Dd][Ii][Ss][Tt]|[Tt][Ee][Mm][Pp][Ll][Aa][Tt][Ee])$"))'
    )


def build_seatbelt_profile(
    *,
    worktree: str | Path,
    ticket_dir: str | Path | None = None,
    repo_gits: Iterable[str | Path] = (),
    extra_write_paths: Iterable[str | Path] = (),
    allow_network: bool = False,
    allow_loopback: bool = False,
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

    write_roots: list[str | Path] = [
        worktree,
        "/tmp",
        "/private/tmp",
        *repo_gits,
        *extra_write_paths,
    ]
    if ticket_dir is not None:
        write_roots.append(ticket_dir)

    seen_writes: set[str] = set()
    for root in write_roots:
        for variant in _path_variants(root):
            if variant not in seen_writes:
                seen_writes.add(variant)
                lines.append(f'(allow file-write* (subpath "{_sbpl_escape(variant)}"))')

    # Last matching rule wins in SBPL: protect human-only files inside ticket_dir.
    if ticket_dir is not None:
        for rel in HUMAN_ONLY_TICKET_FILES:
            target = Path(ticket_dir) / rel
            for variant in _path_variants(target):
                esc = _sbpl_escape(variant)
                if rel == "review":
                    lines.append(f'(deny file-write* (subpath "{esc}"))')
                else:
                    lines.append(f'(deny file-write* (literal "{esc}"))')

    _append_secret_rules(lines, home_dir())

    # Global STOP switch cannot be removed or modified by any sandboxed process.
    for variant in _path_variants(slipway_dir() / "STOP"):
        lines.append(f'(deny file-write* (literal "{_sbpl_escape(variant)}"))')

    if proxy_port is not None:
        port = int(proxy_port)
        if not (1 <= port <= 65535):
            raise SandboxUnavailableError(f"Invalid egress proxy port: {proxy_port}")
        lines.append("; Proxy-restricted egress: block all direct network (TCP/UDP/DNS/IPv4/IPv6/raw).")
        lines.append("(deny network*)")
        lines.append(f'(allow network-outbound (remote ip "localhost:{port}"))')
    elif not allow_network:
        lines.append("(deny network*)")
        if allow_loopback:
            lines.append('(allow network-outbound (remote ip "localhost:*"))')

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

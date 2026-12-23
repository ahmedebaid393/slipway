"""Fail-closed macOS Seatbelt (``/usr/bin/sandbox-exec``) containment wrapper.

Provides real OS-level filesystem and network isolation for execution paths that
do not have their own built-in Seatbelt wrapper (Ollama's ``run_shell`` tool, plus
OpenAI Codex and Google Gemini headless subprocess runs).

Security invariant: if ``sandbox-exec`` is unavailable or profile generation fails,
``SandboxUnavailableError`` is raised — execution never silently falls back to
running unsandboxed.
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


def build_seatbelt_profile(
    *,
    worktree: str | Path,
    ticket_dir: str | Path | None = None,
    repo_gits: Iterable[str | Path] = (),
    extra_write_paths: Iterable[str | Path] = (),
    allow_network: bool = False,
    allow_loopback: bool = False,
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

    # Protect secrets from read access.
    home = home_dir()
    ui_token = slipway_dir() / ".ui-token"
    for variant in _path_variants(ui_token):
        lines.append(f'(deny file-read* (literal "{_sbpl_escape(variant)}"))')

    for rel_dir in _SECRET_SUBPATHS:
        for variant in _path_variants(home / rel_dir):
            lines.append(f'(deny file-read* (subpath "{_sbpl_escape(variant)}"))')

    for rel_file in _SECRET_FILES:
        for variant in _path_variants(home / rel_file):
            lines.append(f'(deny file-read* (literal "{_sbpl_escape(variant)}"))')

    # Block reading local .env secrets (.env, .env.local, .env.*.local) anywhere on disk,
    # matching worktree-sandbox.json while leaving committed templates like .env.dist readable.
    lines.append(r'(deny file-read* (regex #"/\.env(\.local|\.[^/]*\.local)?$"))')

    # Global STOP switch cannot be removed or modified by any sandboxed process.
    for variant in _path_variants(slipway_dir() / "STOP"):
        lines.append(f'(deny file-write* (literal "{_sbpl_escape(variant)}"))')

    if not allow_network:
        lines.append("(deny network-outbound)")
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

"""Symlink management for `slipway install` (skills, agents, hooks, guard_lib, security, bins)."""

from __future__ import annotations

import os
from pathlib import Path

from slipway.cli.install_settings import _backup_move


def link_item(src: Path, dst: Path, backup_root: Path, home: Path) -> bool:
    """Create symlink dst -> src, backing up any conflicting entry. Returns True if changed."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_symlink() and os.readlink(dst) == str(src):
        return False
    if dst.exists() or dst.is_symlink():
        _backup_move(dst, backup_root, home)
        print(f"  backed up {dst}")
    os.symlink(str(src), str(dst))
    print(f"  linked {dst}")
    return True


def install_symlinks(
    repo: Path,
    claude_dir: Path,
    home: Path,
    backup_root: Path,
) -> tuple[list[str], bool]:
    """Link Slipway skills, agents, hooks (including guard_lib), security docs, and CLI shims."""
    links: list[str] = []
    changed = False

    def _add(src: Path, dst: Path) -> None:
        nonlocal changed
        if link_item(src, dst, backup_root, home):
            changed = True
        links.append(str(dst))

    print("== links")
    skills_dir = repo / "skills"
    if skills_dir.is_dir():
        for d in sorted(p for p in skills_dir.iterdir() if p.is_dir()):
            _add(d, claude_dir / "skills" / d.name)

    agents_dir = repo / "agents"
    if agents_dir.is_dir():
        for f in sorted(agents_dir.glob("*.md")):
            _add(f, claude_dir / "agents" / f.name)

    hooks_dir = repo / "hooks"
    if hooks_dir.is_dir():
        for entry in sorted(hooks_dir.iterdir()):
            if entry.is_file() or (entry.is_dir() and entry.name == "guard_lib"):
                _add(entry, claude_dir / "hooks" / entry.name)

    for sec_name in ("claude-security-guidance.md", "security-patterns.json"):
        src = repo / "security" / sec_name
        if src.is_file():
            _add(src, claude_dir / sec_name)

    local_bin = home / ".local" / "bin"
    venv_bin = repo / ".venv" / "bin"
    for bin_name in ("slipway", "slipway-dashboard"):
        cand = venv_bin / bin_name
        if cand.is_file():
            _add(cand, local_bin / bin_name)

    return links, changed

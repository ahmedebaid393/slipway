"""Slipway installer orchestrator (`slipway install` / `slipway uninstall`).

Links skills, agents, hooks (including guard_lib), security docs, and CLI shims into ~/.claude
and ~/.local/bin, writes ~/.claude/slipway.json on first run, merges hook entries into
~/.claude/settings.json and ~/.cursor/hooks.json, records everything added in
~/.claude/slipway-installed.json, and cleanly reverts it on uninstall.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from slipway.cli.app_bundle import build_app_bundle
from slipway.cli.install_cursor import configure_cursor_jira
from slipway.cli.install_cursor import merge_cursor_hooks as _merge_cursor_hooks
from slipway.cli.install_settings import (
    _home,
    _read_json,
    _repo_root,
    _write_json_atomic,
    write_initial_config,
)
from slipway.cli.install_settings import merge_claude_settings as _merge_claude_settings
from slipway.cli.install_symlinks import install_symlinks
from slipway.cli.install_uninstall import run_uninstall

__all__ = ["_merge_claude_settings", "_merge_cursor_hooks", "run_install", "run_uninstall"]


def _check_prereqs() -> bool:
    for tool in ("git", "gh"):
        if shutil.which(tool) is None:
            print(f"install: missing {tool}", file=sys.stderr)
            return False
    from slipway.providers import detect_available_providers

    avail = detect_available_providers(probe_ollama=True)
    if not any(avail.values()):
        print(
            "install: no coding agent provider detected yet — Slipway will default to free local Ollama.\n"
            "  To install Ollama: brew install ollama && brew services start ollama && ollama pull qwen2.5-coder:14b\n"
            "  Or install Claude Code, Cursor CLI (agent), Codex CLI, or Gemini CLI.",
            file=sys.stderr,
        )
    gh_auth = subprocess.run(
        ["gh", "auth", "status"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if gh_auth.returncode != 0:
        print("install: gh is not logged in; run: gh auth login", file=sys.stderr)
        return False
    return True


def _build_dashboard_and_services(repo: Path, *, chats_ask: bool) -> None:
    dash_dir = repo / "dashboard"
    if (dash_dir / "package.json").is_file() and shutil.which("npm"):
        print("== Slipway console UI build (dashboard/dist)")
        ci = subprocess.run(
            [
                "npm",
                "ci",
                "--registry",
                "https://registry.npmjs.org/",
                "--ignore-scripts",
                "--no-audit",
                "--no-fund",
                "--silent",
            ],
            cwd=str(dash_dir),
            check=False,
        )
        if ci.returncode == 0:
            bld = subprocess.run(["npm", "run", "build", "--silent"], cwd=str(dash_dir), check=False)
            if bld.returncode == 0:
                print("  built dashboard/dist")
            else:
                print("  WARNING: npm run build failed in dashboard/")
        else:
            print("  WARNING: npm ci failed in dashboard/")

    print("== chats (Slipway Chats tab)")
    try:
        from slipway.chats import setup as chats_setup

        chats_setup.setup_chats(ask=chats_ask)
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        print(f"  WARNING: could not set up the Chats tab ({exc}); rerun `slipway install --chats`")

    if sys.platform == "darwin":
        print("== Slipway background service (LaunchAgent + Slipway.app)")
        try:
            from slipway.cli.dashboard import service_install

            service_install(dev=False, stable=False, port=None)
        except (SystemExit, OSError, RuntimeError) as exc:
            print(f"  WARNING: could not install LaunchAgent ({exc}); run: slipway-dashboard service install")
        try:
            app_path = build_app_bundle(repo_root=repo)
            if app_path:
                print(f"  Slipway.app installed: {app_path}")
        except (OSError, RuntimeError) as exc:
            print(f"  WARNING: could not build Slipway.app ({exc})")


def _setup_plugin_and_hints(
    home: Path,
    claude_settings: Path,
    cfg_raw: dict[str, Any],
    gateway_url: str,
) -> tuple[bool, bool]:
    """Install/disable security-guidance plugin and print Keychain/Jira hints. Returns (plugin_installed, changed)."""
    plugin_installed = False
    changed = False
    if shutil.which("claude"):
        print("== security-guidance plugin")
        pl = subprocess.run(["claude", "plugin", "list"], capture_output=True, text=True, check=False)
        if "security-guidance@claude-plugins-official" not in (pl.stdout or ""):
            ins = subprocess.run(
                ["claude", "plugin", "install", "security-guidance@claude-plugins-official", "--scope", "user"],
                check=False,
            )
            if ins.returncode == 0:
                changed = True
                plugin_installed = True
        cur_s = _read_json(claude_settings, {})
        enabled = (cur_s.get("enabledPlugins") or {}).get("security-guidance@claude-plugins-official")
        if enabled is not False:
            subprocess.run(
                ["claude", "plugin", "disable", "security-guidance@claude-plugins-official", "--scope", "user"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )

    if gateway_url and sys.platform == "darwin":
        kc_service = str(((cfg_raw.get("gateway") or {}).get("keychainService")) or "ANTHROPIC_API_KEY")
        user_name = os.environ.get("USER") or ""
        r = subprocess.run(
            ["security", "find-generic-password", "-s", kc_service, "-a", user_name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if r.returncode == 0:
            print("== gateway key: present in Keychain")
        else:
            print(
                f"== gateway key: MISSING. Add it with:\n"
                f"    security add-generic-password -s {kc_service} -a {user_name} -w"
            )

    tracker_type = str(((cfg_raw.get("tracker") or {}).get("type")) or "jira")
    if tracker_type == "jira":
        claude_json = _read_json(home / ".claude.json", {})
        if not ((claude_json.get("mcpServers") or {}).get("atlassian")):
            print(
                "== Jira MCP: MISSING. Run:\n"
                "    claude mcp add --transport http --scope user atlassian https://mcp.atlassian.com/v2/mcp"
            )
    return plugin_installed, changed


def run_install(
    *,
    chats_ask: bool = False,
    uninstall: bool = False,
    purge: bool = False,
    light: bool | None = None,
    repo_root: Path | None = None,
) -> int:
    """Install or update Slipway into ~/.claude and ~/.local/bin."""
    if purge and not uninstall:
        print("install: --purge goes with --uninstall", file=sys.stderr)
        return 2
    if uninstall:
        return run_uninstall(purge=purge, repo_root=repo_root)

    is_light = bool(os.environ.get("SLIPWAY_INSTALL_LIGHT")) if light is None else light
    if not is_light and sys.platform != "darwin":
        print("install: Slipway needs macOS (launchd, Keychain, Slipway.app)", file=sys.stderr)
        return 1

    home = _home()
    repo = (repo_root or _repo_root()).resolve()
    claude_dir = home / ".claude"
    manifest_path = claude_dir / "slipway-installed.json"
    backup_root = claude_dir / "slipway-backup" / datetime.now().strftime("%Y%m%d-%H%M%S")

    if not is_light and not _check_prereqs():
        return 1

    cfg_path = claude_dir / "slipway.json"
    ok, changed = write_initial_config(cfg_path, home, is_light=is_light)
    if not ok:
        return 1

    cfg_raw = _read_json(cfg_path, {})
    gateway_url = str(((cfg_raw.get("gateway") or {}).get("anthropicBaseUrl")) or "")
    links, links_changed = install_symlinks(repo, claude_dir, home, backup_root)
    changed = changed or links_changed

    if not is_light:
        _build_dashboard_and_services(repo, chats_ask=chats_ask)

    print("== settings.json (merge, our entries only)")
    claude_settings = claude_dir / "settings.json"
    if not claude_settings.exists():
        _write_json_atomic(claude_settings, {})
    added_settings, s_changed = _merge_claude_settings(
        claude_settings, repo / "settings" / "claude-hooks.json", gateway_url, backup_root, home
    )
    print(f"  merged (previous copy in {backup_root})" if s_changed else "  already up to date")
    changed = changed or s_changed

    print("== Cursor hooks (~/.cursor/hooks.json)")
    cursor_dir = home / ".cursor"
    cursor_hooks_file = cursor_dir / "hooks.json"
    cursor_tpl = repo / "settings" / "cursor-hooks.json"
    try:
        if not cursor_tpl.is_file():
            raise OSError(f"missing Cursor hooks template: {cursor_tpl}")
        cursor_dir.mkdir(parents=True, exist_ok=True)
        if not cursor_hooks_file.exists():
            _write_json_atomic(cursor_hooks_file, {"version": 1, "hooks": {}})
        added_cursor_hooks, ch_changed = _merge_cursor_hooks(
            cursor_hooks_file, cursor_tpl, backup_root, home
        )
        if not added_cursor_hooks:
            raise ValueError("Cursor hooks template did not produce any security hook entries")
    except (OSError, ValueError) as exc:
        print(f"install: failed to configure Cursor security hooks ({exc})", file=sys.stderr)
        return 1
    print(f"  merged (previous copy in {backup_root})" if ch_changed else "  already up to date")
    changed = changed or ch_changed

    plugin_installed = cursor_mcp = cursor_allow = False
    if not is_light:
        plugin_installed, p_changed = _setup_plugin_and_hints(home, claude_settings, cfg_raw, gateway_url)
        tracker_type = str(((cfg_raw.get("tracker") or {}).get("type")) or "jira")
        cursor_mcp, cursor_allow, c_changed = configure_cursor_jira(cursor_dir, tracker_type)
        changed = changed or p_changed or c_changed

    print("== record what was added (~/.claude/slipway-installed.json)")
    old = _read_json(manifest_path, {})
    if not isinstance(old, dict):
        old = {}
    old_settings = old.get("settings") or {}

    def _uniq(a: list[str] | None, b: list[str] | None) -> list[str]:
        return sorted(set(a or []) | set(b or []))

    _write_json_atomic(manifest_path, {
        "repo": str(repo),
        "links": _uniq(old.get("links"), links),
        "settings": {
            "apiKeyHelper": bool(old_settings.get("apiKeyHelper")) or bool(added_settings["apiKeyHelper"]),
            "env": _uniq(old_settings.get("env"), added_settings["env"]),
            "skillOverrides": _uniq(old_settings.get("skillOverrides"), added_settings["skillOverrides"]),
            "hooks": _uniq(old_settings.get("hooks"), added_settings["hooks"]),
        },
        "cursorHooks": _uniq(old.get("cursorHooks"), added_cursor_hooks),
        "cursorMcp": bool(old.get("cursorMcp")) or cursor_mcp,
        "cursorAllow": bool(old.get("cursorAllow")) or cursor_allow,
        "plugin": bool(old.get("plugin")) or plugin_installed,
    })
    print("  written")
    print("Done. Restart Claude Code to load the changes." if changed else "Done. Nothing changed.")
    return 0

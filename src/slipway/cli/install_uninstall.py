"""Uninstaller for `slipway uninstall` (reverts everything recorded in slipway-installed.json)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from slipway.cli.install_settings import _home, _read_json, _repo_root, _write_json_atomic


def run_uninstall(*, purge: bool = False, repo_root: Path | None = None) -> int:
    """Undo everything recorded in ~/.claude/slipway-installed.json."""
    home = _home()
    repo = (repo_root or _repo_root()).resolve()
    claude_dir = home / ".claude"
    manifest_path = claude_dir / "slipway-installed.json"

    if not manifest_path.is_file():
        print(
            f"uninstall: {manifest_path} not found, so there is nothing recorded to remove",
            file=sys.stderr,
        )
        return 1

    manifest = _read_json(manifest_path, {})
    print(f"== uninstall (removes only what {manifest_path} records)")

    if sys.platform == "darwin":
        try:
            from slipway.cli.dashboard import service_uninstall

            service_uninstall()
        except (SystemExit, OSError, RuntimeError):
            # Best-effort LaunchAgent teardown during uninstall
            pass
        app_path = Path(os.environ.get("SLIPWAY_APP_DIR", str(home / "Applications"))) / "Slipway.app"
        if app_path.exists():
            shutil.rmtree(app_path, ignore_errors=True)
            print("  removed Slipway.app")

    repo_prefix = str(repo) + os.sep
    for link_str in manifest.get("links") or []:
        link_path = Path(link_str)
        if link_path.is_symlink():
            target = os.readlink(link_path)
            if target.startswith(repo_prefix) or target == str(repo):
                link_path.unlink(missing_ok=True)
                print(f"  unlinked {link_path}")

    settings_path = claude_dir / "settings.json"
    if settings_path.is_file():
        s_data = _read_json(settings_path, None)
        if isinstance(s_data, dict):
            added = manifest.get("settings") or {}
            if added.get("apiKeyHelper") is True and s_data.get("apiKeyHelper") == "~/.claude/hooks/gateway-token.sh":
                s_data.pop("apiKeyHelper", None)
            if isinstance(s_data.get("env"), dict):
                for k in added.get("env") or []:
                    s_data["env"].pop(k, None)
                if not s_data["env"]:
                    s_data.pop("env", None)
            if isinstance(s_data.get("skillOverrides"), dict):
                for k in added.get("skillOverrides") or []:
                    s_data["skillOverrides"].pop(k, None)
                if not s_data["skillOverrides"]:
                    s_data.pop("skillOverrides", None)
            if isinstance(s_data.get("hooks"), dict):
                hook_cmds = set(added.get("hooks") or [])
                new_hooks: dict[str, Any] = {}
                for ev, entries in s_data["hooks"].items():
                    if not isinstance(entries, list):
                        continue
                    kept = [
                        e
                        for e in entries
                        if not (
                            isinstance(e, dict)
                            and isinstance(e.get("hooks"), list)
                            and e["hooks"]
                            and e["hooks"][0].get("command") in hook_cmds
                        )
                    ]
                    if kept:
                        new_hooks[ev] = kept
                if new_hooks:
                    s_data["hooks"] = new_hooks
                else:
                    s_data.pop("hooks", None)
            _write_json_atomic(settings_path, s_data)
            print("  removed our entries from settings.json")

    cursor_hooks = home / ".cursor" / "hooks.json"
    if cursor_hooks.is_file():
        ch_data = _read_json(cursor_hooks, None)
        if isinstance(ch_data, dict) and isinstance(ch_data.get("hooks"), dict):
            added_ch = set(manifest.get("cursorHooks") or [])
            new_ch_hooks: dict[str, Any] = {}
            for ev, entries in ch_data["hooks"].items():
                if not isinstance(entries, list):
                    continue
                kept = [
                    e for e in entries if not (isinstance(e, dict) and e.get("command") in added_ch)
                ]
                if kept:
                    new_ch_hooks[ev] = kept
            ch_data["hooks"] = new_ch_hooks
            _write_json_atomic(cursor_hooks, ch_data)
            print("  removed our entries from ~/.cursor/hooks.json")

    if manifest.get("cursorMcp") is True:
        mcp_path = home / ".cursor" / "mcp.json"
        if mcp_path.is_file():
            mcp_data = _read_json(mcp_path, None)
            if isinstance(mcp_data, dict) and isinstance(mcp_data.get("mcpServers"), dict):
                mcp_data["mcpServers"].pop("atlassian", None)
                _write_json_atomic(mcp_path, mcp_data)
                print("  removed the Atlassian MCP we added to ~/.cursor/mcp.json")

    if manifest.get("cursorAllow") is True:
        cli_cfg_path = home / ".cursor" / "cli-config.json"
        if cli_cfg_path.is_file():
            cli_data = _read_json(cli_cfg_path, None)
            if isinstance(cli_data, dict) and isinstance(cli_data.get("permissions"), dict):
                allow = cli_data["permissions"].get("allow")
                if isinstance(allow, list):
                    cli_data["permissions"]["allow"] = [x for x in allow if x != "Mcp(atlassian:*)"]
                    _write_json_atomic(cli_cfg_path, cli_data)
                    print("  removed the Jira allow rule we added to ~/.cursor/cli-config.json")

    if manifest.get("plugin") is True and shutil.which("claude"):
        r = subprocess.run(
            ["claude", "plugin", "uninstall", "security-guidance@claude-plugins-official", "--scope", "user"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if r.returncode == 0:
            print("  removed the security-guidance plugin")

    manifest_path.unlink(missing_ok=True)
    if purge:
        shutil.rmtree(home / ".slipway", ignore_errors=True)
        (claude_dir / "slipway.json").unlink(missing_ok=True)
        shutil.rmtree(claude_dir / "slipway-backup", ignore_errors=True)
        print("  PURGED ~/.slipway, slipway.json and the backups")
    else:
        print(
            "  kept ~/.slipway (your tickets), ~/.claude/slipway.json and ~/.claude/slipway-backup "
            "(add --purge to remove them)"
        )
    print(f"Done. Restart Claude Code. This checkout ({repo}) is untouched; delete it yourself if you want it gone.")
    return 0

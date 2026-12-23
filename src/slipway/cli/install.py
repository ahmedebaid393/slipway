"""Slipway installer and uninstaller (`slipway install` / `slipway uninstall`).

Links skills, agents, hooks, security docs, and CLI shims into ~/.claude and ~/.local/bin,
writes ~/.claude/slipway.json on first run, merges hook entries into ~/.claude/settings.json
and ~/.cursor/hooks.json, records everything added in ~/.claude/slipway-installed.json, and
cleanly reverts it on uninstall.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from slipway.cli.app_bundle import build_app_bundle

_REPO_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*=")


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _home() -> Path:
    return Path(os.environ.get("HOME", str(Path.home())))


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _ask(prompt: str, default: str = "") -> str:
    if not sys.stdin.isatty():
        return default
    try:
        shown = default or "none"
        ans = input(f"  {prompt} [{shown}]: ").strip()
        return ans or default
    except EOFError:
        return default


def _backup_move(dst: Path, backup_root: Path, home: Path) -> None:
    try:
        rel = dst.relative_to(home)
    except ValueError:
        rel = Path(dst.name)
    target = backup_root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(dst), str(target))


def _backup_copy(src: Path, backup_root: Path, home: Path) -> None:
    try:
        rel = src.relative_to(home)
    except ValueError:
        rel = Path(src.name)
    target = backup_root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, target)


def _merge_claude_settings(
    settings_path: Path,
    template_path: Path,
    gateway_url: str,
    backup_root: Path,
    home: Path,
) -> tuple[dict[str, Any], bool]:
    """Merge Slipway's hooks and env entries into ~/.claude/settings.json."""
    cur = _read_json(settings_path, {})
    if not isinstance(cur, dict):
        cur = {}

    ours = _read_json(template_path, {})
    if not isinstance(ours, dict):
        ours = {}

    ours_env = dict(ours.get("env") or {})
    ours_hooks = dict(ours.get("hooks") or {})
    api_key_helper: str | None = None
    if gateway_url:
        api_key_helper = "~/.claude/hooks/gateway-token.sh"
        ours_env["ANTHROPIC_BASE_URL"] = gateway_url
        ours_env["CLAUDE_CODE_API_KEY_HELPER_TTL_MS"] = "3600000"

    cur_env = dict(cur.get("env") or {}) if isinstance(cur.get("env"), dict) else {}
    added_api_helper = bool(
        api_key_helper and (cur.get("apiKeyHelper") in (None, api_key_helper))
    )
    added_env = [
        k for k, v in ours_env.items() if cur_env.get(k, v) == v
    ]
    added_hooks: list[str] = []
    for entries in ours_hooks.values():
        if isinstance(entries, list):
            for entry in entries:
                hooks_list = entry.get("hooks") if isinstance(entry, dict) else None
                if isinstance(hooks_list, list) and hooks_list:
                    cmd = hooks_list[0].get("command")
                    if isinstance(cmd, str):
                        added_hooks.append(cmd)

    added_manifest = {
        "apiKeyHelper": added_api_helper,
        "env": added_env,
        "skillOverrides": [],
        "hooks": added_hooks,
    }

    nxt = json.loads(json.dumps(cur))
    if api_key_helper and not nxt.get("apiKeyHelper"):
        nxt["apiKeyHelper"] = api_key_helper
    merged_env = dict(ours_env)
    merged_env.update(nxt.get("env") or {})
    nxt["env"] = merged_env

    nxt_hooks = dict(nxt.get("hooks") or {})
    for event_name, entries in ours_hooks.items():
        if not isinstance(entries, list):
            continue
        existing_entries = list(nxt_hooks.get(event_name) or [])
        existing_cmds: set[str] = set()
        for item in existing_entries:
            if isinstance(item, dict) and isinstance(item.get("hooks"), list):
                for h in item["hooks"]:
                    if isinstance(h, dict) and isinstance(h.get("command"), str):
                        existing_cmds.add(h["command"])
        for entry in entries:
            hooks_list = entry.get("hooks") if isinstance(entry, dict) else None
            cmd = hooks_list[0].get("command") if isinstance(hooks_list, list) and hooks_list else None
            if cmd and cmd not in existing_cmds:
                existing_entries.append(entry)
                existing_cmds.add(cmd)
        nxt_hooks[event_name] = existing_entries
    nxt["hooks"] = nxt_hooks

    changed = nxt != cur
    if changed:
        if settings_path.exists():
            _backup_copy(settings_path, backup_root, home)
        _write_json_atomic(settings_path, nxt)
    return added_manifest, changed


def _merge_cursor_hooks(
    cursor_hooks_path: Path,
    template_path: Path,
    backup_root: Path,
    home: Path,
) -> tuple[list[str], bool]:
    cur = _read_json(cursor_hooks_path, {"version": 1, "hooks": {}})
    if not isinstance(cur, dict):
        cur = {"version": 1, "hooks": {}}
    tpl = _read_json(template_path, {"hooks": {}})
    tpl_hooks = tpl.get("hooks") if isinstance(tpl, dict) else {}

    home_str = str(home)
    added_cmds: list[str] = []
    nxt = json.loads(json.dumps(cur))
    nxt.setdefault("version", 1)
    nxt_hooks = dict(nxt.get("hooks") or {})

    if isinstance(tpl_hooks, dict):
        for event_name, entries in tpl_hooks.items():
            if not isinstance(entries, list):
                continue
            existing = list(nxt_hooks.get(event_name) or [])
            existing_cmds = {
                item.get("command")
                for item in existing
                if isinstance(item, dict) and isinstance(item.get("command"), str)
            }
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                expanded = dict(entry)
                cmd = str(expanded.get("command", ""))
                if cmd.startswith("~/"):
                    cmd = home_str + cmd[1:]
                    expanded["command"] = cmd
                if cmd:
                    added_cmds.append(cmd)
                if cmd and cmd not in existing_cmds:
                    existing.append(expanded)
                    existing_cmds.add(cmd)
            nxt_hooks[event_name] = existing

    nxt["hooks"] = nxt_hooks
    changed = nxt != cur
    if changed:
        if cursor_hooks_path.exists():
            _backup_copy(cursor_hooks_path, backup_root, home)
        _write_json_atomic(cursor_hooks_path, nxt)
    return added_cmds, changed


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
                    cli_data["permissions"]["allow"] = [
                        x for x in allow if x != "Mcp(atlassian:*)"
                    ]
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
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_root = claude_dir / "slipway-backup" / ts

    changed = False
    links: list[str] = []
    added_cursor_hooks: list[str] = []
    cursor_mcp = False
    cursor_allow = False
    plugin_installed = False

    if not is_light:
        for tool in ("git", "gh"):
            if shutil.which(tool) is None:
                print(f"install: missing {tool}", file=sys.stderr)
                return 1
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
            return 1

    print("== config (~/.claude/slipway.json: your repos, tracker, target branches, GitHub login)")
    cfg_path = claude_dir / "slipway.json"
    if cfg_path.is_file():
        print("  kept the existing one")
    else:
        login = os.environ.get("SLIPWAY_GH_LOGIN", "")
        if not login and not is_light:
            r = subprocess.run(
                ["gh", "api", "user", "--jq", ".login"],
                capture_output=True,
                text=True,
                check=False,
            )
            if r.returncode != 0 or not r.stdout.strip():
                print("install: cannot read your GitHub login", file=sys.stderr)
                return 1
            login = r.stdout.strip()

        raw_repos = os.environ.get("SLIPWAY_REPOS", "")
        if not raw_repos and sys.stdin.isatty():
            print(
                "  The repos Slipway works on. One per line as name=path "
                "(e.g. api=~/code/api); empty line to finish."
            )
            collected: list[str] = []
            while True:
                entry = _ask("repo", "")
                if not entry:
                    break
                collected.append(entry)
            raw_repos = ",".join(collected)

        repos_list: list[dict[str, str]] = []
        for item in raw_repos.split(","):
            item = item.strip()
            if not item or not _REPO_NAME_RE.match(item):
                continue
            name, path_val = item.split("=", 1)
            if path_val.startswith("~/"):
                path_val = str(home / path_val[2:])
            elif path_val == "~":
                path_val = str(home)
            repos_list.append({"name": name, "path": path_val})

        first_parent = str(Path(repos_list[0]["path"]).parent) if repos_list else str(home)
        wt = os.environ.get("SLIPWAY_WORKTREES") or _ask(
            "worktrees folder (the agents' checkouts)", f"{first_parent}/slipway-wt"
        )
        tracker_type = os.environ.get("SLIPWAY_TRACKER") or _ask("tracker: jira or github", "jira")
        if tracker_type == "github":
            gh_repo = os.environ.get("SLIPWAY_GH_ISSUES_REPO") or _ask(
                "GitHub repo of the issues (owner/repo)", ""
            )
            tracker_obj: dict[str, Any] = {"type": "github", "github": {"repo": gh_repo}}
        else:
            site = os.environ.get("SLIPWAY_JIRA_SITE") or _ask(
                "Jira site (e.g. acme.atlassian.net)", ""
            )
            proj = os.environ.get("SLIPWAY_JIRA_PROJECT") or _ask("Jira project key", "PROJ")
            tracker_obj = {"type": "jira", "jira": {"site": site, "project": proj}}

        targets_str = os.environ.get("SLIPWAY_TARGETS") or _ask(
            "target branches, the last one is merged (e.g. main, or development main)", "main"
        )
        approval_str = os.environ.get("SLIPWAY_REQUIRE_APPROVAL") or _ask(
            "require a teammate's approval before merging (true|false)", "true"
        )
        gateway_url = os.environ.get("SLIPWAY_GATEWAY_URL") or _ask(
            "Anthropic gateway URL (empty: Anthropic directly)", ""
        )

        cfg_data: dict[str, Any] = {
            "ghUser": login,
            "repos": repos_list,
            "worktrees": wt,
            "tracker": tracker_obj,
            "branches": {"targets": [t for t in targets_str.split() if t] or ["main"]},
            "merge": {"requireApproval": approval_str.lower() != "false"},
        }
        if gateway_url:
            cfg_data["gateway"] = {"anthropicBaseUrl": gateway_url}

        _write_json_atomic(cfg_path, cfg_data)
        print("  written")
        changed = True

    cfg_raw = _read_json(cfg_path, {})
    gateway_url = str(((cfg_raw.get("gateway") or {}).get("anthropicBaseUrl")) or "")

    def link(src: Path, dst: Path) -> None:
        nonlocal changed
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.is_symlink() and os.readlink(dst) == str(src):
            return
        if dst.exists() or dst.is_symlink():
            _backup_move(dst, backup_root, home)
            print(f"  backed up {dst}")
        os.symlink(str(src), str(dst))
        print(f"  linked {dst}")
        changed = True

    print("== links")
    skills_dir = repo / "skills"
    if skills_dir.is_dir():
        for d in sorted(p for p in skills_dir.iterdir() if p.is_dir()):
            dst = claude_dir / "skills" / d.name
            link(d, dst)
            links.append(str(dst))

    agents_dir = repo / "agents"
    if agents_dir.is_dir():
        for f in sorted(agents_dir.glob("*.md")):
            dst = claude_dir / "agents" / f.name
            link(f, dst)
            links.append(str(dst))

    hooks_dir = repo / "hooks"
    if hooks_dir.is_dir():
        for f in sorted(p for p in hooks_dir.iterdir() if p.is_file()):
            dst = claude_dir / "hooks" / f.name
            link(f, dst)
            links.append(str(dst))

    for sec_name in ("claude-security-guidance.md", "security-patterns.json"):
        src = repo / "security" / sec_name
        if src.is_file():
            dst = claude_dir / sec_name
            link(src, dst)
            links.append(str(dst))

    local_bin = home / ".local" / "bin"
    venv_bin = repo / ".venv" / "bin"
    for bin_name in ("slipway", "slipway-dashboard"):
        cand = venv_bin / bin_name
        if cand.is_file():
            dst = local_bin / bin_name
            link(cand, dst)
            links.append(str(dst))

    if not is_light:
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

    print("== settings.json (merge, our entries only)")
    claude_settings = claude_dir / "settings.json"
    if not claude_settings.exists():
        _write_json_atomic(claude_settings, {})
    added_settings, s_changed = _merge_claude_settings(
        claude_settings, repo / "settings" / "claude-hooks.json", gateway_url, backup_root, home
    )
    if s_changed:
        print(f"  merged (previous copy in {backup_root})")
        changed = True
    else:
        print("  already up to date")

    print("== Cursor hooks (~/.cursor/hooks.json)")
    cursor_dir = home / ".cursor"
    if cursor_dir.is_dir():
        cursor_hooks_file = cursor_dir / "hooks.json"
        if not cursor_hooks_file.exists():
            _write_json_atomic(cursor_hooks_file, {"version": 1, "hooks": {}})
        added_cursor_hooks, ch_changed = _merge_cursor_hooks(
            cursor_hooks_file, repo / "settings" / "cursor-hooks.json", backup_root, home
        )
        if ch_changed:
            print(f"  merged (previous copy in {backup_root})")
            changed = True
        else:
            print("  already up to date")
    else:
        print("  no ~/.cursor: skipped")

    if not is_light:
        if shutil.which("claude"):
            print("== security-guidance plugin")
            pl = subprocess.run(
                ["claude", "plugin", "list"],
                capture_output=True,
                text=True,
                check=False,
            )
            if "security-guidance@claude-plugins-official" not in (pl.stdout or ""):
                ins = subprocess.run(
                    [
                        "claude",
                        "plugin",
                        "install",
                        "security-guidance@claude-plugins-official",
                        "--scope",
                        "user",
                    ],
                    check=False,
                )
                if ins.returncode == 0:
                    changed = True
                    plugin_installed = True
            cur_s = _read_json(claude_settings, {})
            enabled = (cur_s.get("enabledPlugins") or {}).get("security-guidance@claude-plugins-official")
            if enabled is not False:
                subprocess.run(
                    [
                        "claude",
                        "plugin",
                        "disable",
                        "security-guidance@claude-plugins-official",
                        "--scope",
                        "user",
                    ],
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

        if shutil.which("agent") and tracker_type == "jira":
            cursor_dir.mkdir(parents=True, exist_ok=True)
            mcp_file = cursor_dir / "mcp.json"
            mcp_data = _read_json(mcp_file, {})
            if not isinstance(mcp_data, dict):
                mcp_data = {}
            if not ((mcp_data.get("mcpServers") or {}).get("atlassian")):
                cursor_mcp = True
                mcp_data.setdefault("mcpServers", {})["atlassian"] = {
                    "url": "https://mcp.atlassian.com/v2/mcp"
                }
                _write_json_atomic(mcp_file, mcp_data)
                changed = True

            cli_cfg_file = cursor_dir / "cli-config.json"
            cli_data = _read_json(cli_cfg_file, {})
            if not isinstance(cli_data, dict):
                cli_data = {}
            perms = cli_data.setdefault("permissions", {})
            allow_list = list(perms.get("allow") or [])
            if "Mcp(atlassian:*)" not in allow_list:
                cursor_allow = True
                allow_list.append("Mcp(atlassian:*)")
                perms["allow"] = sorted(set(allow_list))
                perms.setdefault("deny", [])
                cli_data.setdefault("version", 1)
                _write_json_atomic(cli_cfg_file, cli_data)
                changed = True

    print("== record what was added (~/.claude/slipway-installed.json)")
    old = _read_json(manifest_path, {})
    if not isinstance(old, dict):
        old = {}
    old_settings = old.get("settings") or {}

    def _uniq(a: list[str] | None, b: list[str] | None) -> list[str]:
        return sorted(set(a or []) | set(b or []))

    new_manifest = {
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
    }
    _write_json_atomic(manifest_path, new_manifest)
    print("  written")

    print("Done. Restart Claude Code to load the changes." if changed else "Done. Nothing changed.")
    return 0

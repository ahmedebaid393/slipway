"""Shared JSON, backup, initial config, and Claude settings helpers for `slipway install`."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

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


def write_initial_config(cfg_path: Path, home: Path, *, is_light: bool) -> tuple[bool, bool]:
    """Ensure ~/.claude/slipway.json exists. Returns (ok, changed)."""
    print("== config (~/.claude/slipway.json: your repos, tracker, target branches, GitHub login)")
    if cfg_path.is_file():
        print("  kept the existing one")
        return True, False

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
            return False, False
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
    return True, True


def merge_claude_settings(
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
    added_env = [k for k, v in ours_env.items() if cur_env.get(k, v) == v]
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

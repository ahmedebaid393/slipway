"""Machine configuration loader (~/.claude/slipway.json), model/runtime resolution, and sandbox rendering.

Reads ~/.claude/slipway.json fresh on every call so runtime changes and test overrides
(via HOME env var) take effect immediately without restarting.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from slipway.config_models import (
    _TIER_ALIASES,
    ANTHROPIC_MODEL_RE,
    GH_REPO_RE,
    JIRA_PROJECT_RE,
    JIRA_SITE_RE,
    REPO_NAME_RE,
    TICKET_PARTS_RE,
    RepoConfig,
    SlipwayConfig,
    TrackerConfig,
    _as_dict,
    _read_ticket_state_raw,
    is_anthropic_model,
    normalize_result_file,
    resolve_effort,
    resolve_model,
    resolve_runtime,
    resolve_tier,
)
from slipway.config_sandbox import (
    render_sandbox_settings,
    sandbox_template_path,
    write_cursor_sandbox,
    write_sandbox_settings,
)
from slipway.providers import DEFAULT_MODELS, VALID_RUNTIMES, resolve_default_runtime

__all__ = [
    "ANTHROPIC_MODEL_RE",
    "DEFAULT_MODELS",
    "GH_REPO_RE",
    "JIRA_PROJECT_RE",
    "JIRA_SITE_RE",
    "REPO_NAME_RE",
    "TICKET_PARTS_RE",
    "VALID_RUNTIMES",
    "_TIER_ALIASES",
    "RepoConfig",
    "SlipwayConfig",
    "TrackerConfig",
    "_as_dict",
    "_extract_host",
    "_parse_repos",
    "_parse_tracker",
    "_read_ticket_state_raw",
    "config",
    "config_hosts",
    "config_path",
    "expand_path",
    "get_config",
    "get_typed_config",
    "home_dir",
    "is_anthropic_model",
    "is_repo",
    "normalize_result_file",
    "raw_config",
    "render_sandbox_settings",
    "repo_names",
    "repo_of_worktree",
    "repo_path",
    "repo_profile",
    "repo_root",
    "resolve_default_runtime",
    "resolve_effort",
    "resolve_model",
    "resolve_runtime",
    "resolve_tier",
    "sandbox_template_path",
    "slipway_dir",
    "ticket_url",
    "write_cursor_sandbox",
    "write_sandbox_settings",
]


def home_dir() -> Path:
    """Return the active user's home directory, respecting HOME overrides."""
    env_home = os.environ.get("HOME")
    if env_home:
        return Path(env_home)
    return Path.home()


def slipway_dir() -> Path:
    """Return the Slipway state directory (~/.slipway or SLIPWAY_STATE_DIR)."""
    override = os.environ.get("SLIPWAY_STATE_DIR")
    if override:
        return Path(override)
    return home_dir() / ".slipway"


def config_path() -> Path:
    """Return path to ~/.claude/slipway.json."""
    return home_dir() / ".claude" / "slipway.json"


def repo_root() -> Path:
    """Locate the Slipway repository root containing skills/ and settings/."""
    candidate = Path(__file__).resolve().parent.parent.parent
    if (candidate / "skills" / "slipway" / "settings").is_dir() or (candidate / "settings").is_dir():
        return candidate
    env_root = os.environ.get("SLIPWAY_REPO_ROOT")
    if env_root:
        return Path(env_root)
    return Path.cwd()


def expand_path(value: Any) -> str | None:
    """Expand leading ~ against the current HOME directory."""
    if not isinstance(value, str) or not value:
        return None
    h = str(home_dir())
    if value == "~":
        return h
    if value.startswith("~/"):
        return str(Path(h) / value[2:])
    return value


def raw_config() -> dict[str, Any]:
    """Read raw JSON dict from ~/.claude/slipway.json, returning {} if missing or invalid."""
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _parse_repos(raw: dict[str, Any]) -> list[dict[str, str | None]]:
    repos_val = raw.get("repos")
    if isinstance(repos_val, list):
        items = repos_val
    elif isinstance(repos_val, dict):
        items = [{"name": k, "path": v} for k, v in repos_val.items()]
    else:
        items = []

    out: list[dict[str, str | None]] = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        path = entry.get("path")
        if isinstance(name, str) and REPO_NAME_RE.fullmatch(name) and isinstance(path, str):
            abs_path = expand_path(path)
            if abs_path:
                out.append(
                    {
                        "name": name,
                        "path": abs_path,
                        "profile": expand_path(entry.get("profile")),
                    }
                )
    return out


def _parse_tracker(raw: dict[str, Any]) -> dict[str, str | None]:
    t = _as_dict(raw.get("tracker"))
    if t.get("type") == "github":
        gh = _as_dict(t.get("github"))
        repo = gh.get("repo")
        valid_repo = repo if isinstance(repo, str) and GH_REPO_RE.fullmatch(repo) else None
        return {"type": "github", "project": "GH", "repo": valid_repo, "site": None}

    jira = _as_dict(t.get("jira"))
    proj = jira.get("project")
    project = proj if isinstance(proj, str) and JIRA_PROJECT_RE.fullmatch(proj) else "PROJ"
    site_val = jira.get("site")
    site = (
        site_val.lower()
        if isinstance(site_val, str) and JIRA_SITE_RE.fullmatch(site_val)
        else None
    )
    return {"type": "jira", "project": project, "site": site, "repo": None}


_SAFE_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,120}$")


def get_config() -> dict[str, Any]:
    """Read and normalize ~/.claude/slipway.json."""
    raw = raw_config()
    branches = _as_dict(raw.get("branches"))
    raw_targets = branches.get("targets")
    targets = (
        [
            b
            for b in raw_targets
            if isinstance(b, str) and _SAFE_BRANCH_RE.fullmatch(b) and ".." not in b
        ]
        if isinstance(raw_targets, list)
        else []
    )
    if not targets:
        targets = ["main"]

    merge_cfg = _as_dict(raw.get("merge"))
    wt = expand_path(raw.get("worktrees")) or str(home_dir() / "slipway-wt")
    gh_user = raw.get("ghUser") if isinstance(raw.get("ghUser"), str) else None

    return {
        "ghUser": gh_user,
        "repos": _parse_repos(raw),
        "worktrees": wt,
        "targets": targets,
        "mergeTarget": targets[-1],
        "requireApproval": merge_cfg.get("requireApproval") is not False,
        "tracker": _parse_tracker(raw),
    }


# Convenience alias matching legacy JS naming
config = get_config


def get_typed_config() -> SlipwayConfig:
    """Return validated Pydantic model of the normalized configuration."""
    return SlipwayConfig.model_validate(get_config())


def repo_names(cfg: dict[str, Any] | None = None) -> list[str]:
    c = cfg if cfg is not None else get_config()
    return [r["name"] for r in c.get("repos", []) if isinstance(r.get("name"), str)]


def repo_path(name: str, cfg: dict[str, Any] | None = None) -> str | None:
    c = cfg if cfg is not None else get_config()
    for r in c.get("repos", []):
        if r.get("name") == name:
            return r.get("path")
    return None


def repo_profile(name: str, cfg: dict[str, Any] | None = None) -> str | None:
    c = cfg if cfg is not None else get_config()
    for r in c.get("repos", []):
        if r.get("name") == name:
            return r.get("profile")
    return None


def is_repo(name: str, cfg: dict[str, Any] | None = None) -> bool:
    return name in repo_names(cfg)


def repo_of_worktree(worktree_path: str | Path, cfg: dict[str, Any] | None = None) -> str | None:
    """Extract configured repo name from a worktree path `<worktrees>/<repo>/<KEY>`."""
    name = Path(worktree_path).parent.name
    return name if is_repo(name, cfg) else None


def ticket_url(key: str | None, cfg: dict[str, Any] | None = None) -> str | None:
    """Return the external tracker URL for a real ticket key, or None for sandbox/unconfigured."""
    c = cfg if cfg is not None else get_config()
    m = TICKET_PARTS_RE.fullmatch(str(key or ""))
    if not m or m.group(1) != c["tracker"]["project"]:
        return None
    if c["tracker"]["type"] == "github":
        repo = c["tracker"].get("repo")
        return f"https://github.com/{repo}/issues/{m.group(2)}" if repo else None
    site = c["tracker"].get("site")
    return f"https://{site}/browse/{key}" if site else None


def _extract_host(url_or_host: Any) -> str | None:
    if not isinstance(url_or_host, str):
        return None
    stripped = re.sub(r"^https?://", "", url_or_host.strip())
    host = re.split(r"[/:]", stripped, maxsplit=1)[0].lower()
    return host or None


def config_hosts(raw: dict[str, Any] | None = None) -> list[str]:
    """Return deduplicated sorted hostnames configured for tracker/gateway allowlisting."""
    c = raw if raw is not None else raw_config()
    tracker = _as_dict(c.get("tracker"))
    jira = _as_dict(tracker.get("jira"))
    gw = _as_dict(c.get("gateway"))
    extra = gw.get("extraAllowedHosts")
    candidates: list[Any] = [jira.get("site"), gw.get("anthropicBaseUrl")]
    if isinstance(extra, list):
        candidates.extend(extra)
    hosts = {h for h in (_extract_host(x) for x in candidates) if h}
    return sorted(hosts)

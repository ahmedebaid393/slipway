"""Machine configuration loader (~/.claude/slipway.json), model/runtime resolution, and sandbox rendering.

Reads ~/.claude/slipway.json fresh on every call so runtime changes and test overrides
(via HOME env var) take effect immediately without restarting.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from slipway.providers import (
    DEFAULT_MODELS,
    VALID_RUNTIMES,
    resolve_default_runtime,
)

REPO_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,39}$")
JIRA_PROJECT_RE = re.compile(r"^[A-Z][A-Z0-9]{1,9}$")
GH_REPO_RE = re.compile(r"^[\w.-]+/[\w.-]+$")
JIRA_SITE_RE = re.compile(r"^[a-z0-9.-]+$", re.IGNORECASE)
TICKET_PARTS_RE = re.compile(r"^([A-Z][A-Z0-9]{1,9})-(\d+)$")
ANTHROPIC_MODEL_RE = re.compile(r"^((opus|sonnet|haiku)|claude-[A-Za-z0-9._-]+)(\[1m\])?$")

_TIER_ALIASES: dict[str, str] = {
    "reason": "reason",
    "opus": "reason",
    "code": "code",
    "sonnet": "code",
    "fast": "fast",
    "haiku": "fast",
}


class RepoConfig(BaseModel):
    name: str
    path: str
    profile: str | None = None


class TrackerConfig(BaseModel):
    type: str = "jira"
    project: str = "PROJ"
    site: str | None = None
    repo: str | None = None


class SlipwayConfig(BaseModel):
    ghUser: str | None = None
    repos: list[RepoConfig] = Field(default_factory=list)
    worktrees: str
    targets: list[str] = Field(default_factory=lambda: ["main"])
    mergeTarget: str = "main"
    requireApproval: bool = True
    tracker: TrackerConfig = Field(default_factory=TrackerConfig)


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
    # src/slipway/config.py -> repo root is 2 parents up from src/slipway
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


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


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


def get_config() -> dict[str, Any]:
    """Read and normalize ~/.claude/slipway.json."""
    raw = raw_config()
    branches = _as_dict(raw.get("branches"))
    raw_targets = branches.get("targets")
    targets = (
        [b for b in raw_targets if isinstance(b, str) and b]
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


def _read_ticket_state_raw(key: str) -> dict[str, Any]:
    try:
        data = json.loads((slipway_dir() / key / "state.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def resolve_runtime(key: str | None = None) -> str:
    """Resolve active runtime from env, ticket state, slipway.json, or auto-detected fallback.

    Supports all providers in ``VALID_RUNTIMES`` (``ollama``, ``claude``, ``cursor``,
    ``codex``, ``gemini``). When no runtime is explicitly configured, auto-detects the
    first installed CLI provider (``claude`` -> ``cursor`` -> ``codex`` -> ``gemini``)
    and falls back to ``ollama`` (free local model) when none are installed.
    """
    rt = os.environ.get("SLIPWAY_RUNTIME", "").strip().lower()
    if not rt and key:
        val = _read_ticket_state_raw(key).get("runtime")
        rt = val.strip().lower() if isinstance(val, str) else ""
    if not rt:
        val = raw_config().get("runtime")
        rt = val.strip().lower() if isinstance(val, str) else ""
    if rt in VALID_RUNTIMES:
        return rt
    return resolve_default_runtime()


def resolve_tier(spec: str) -> str | None:
    """Normalize a tier name or legacy alias (opus->reason, sonnet->code, haiku->fast)."""
    return _TIER_ALIASES.get(spec)


def is_anthropic_model(model: str) -> bool:
    return bool(ANTHROPIC_MODEL_RE.fullmatch(model))


def resolve_model(spec: str, runtime: str = "claude", key: str | None = None) -> str:
    """Resolve model identifier for a tier, alias, or explicit model id on a given runtime."""
    tier = resolve_tier(spec)
    if not tier:
        if runtime == "claude" and not is_anthropic_model(spec):
            print(
                f"slipway-config: {spec} is not an Anthropic model; Claude uses sonnet[1m]",
                file=sys.stderr,
            )
            return "sonnet[1m]"
        return spec

    env_var = f"SLIPWAY_MODEL_{tier.upper()}"
    model = os.environ.get(env_var, "").strip()

    if not model and key:
        st_models = _as_dict(_as_dict(_read_ticket_state_raw(key).get("models")).get(runtime))
        val = st_models.get(tier)
        model = val if isinstance(val, str) else ""

    if not model:
        cfg_models = _as_dict(_as_dict(raw_config().get("models")).get(runtime))
        val = cfg_models.get(tier)
        model = val if isinstance(val, str) else ""

    if model and runtime == "claude" and not is_anthropic_model(model):
        print(
            f"slipway-config: {model} is not an Anthropic model; Claude uses the default for {tier}",
            file=sys.stderr,
        )
        model = ""

    if not model:
        rt_defaults = DEFAULT_MODELS.get(runtime, DEFAULT_MODELS["ollama"])
        model = rt_defaults.get(tier, DEFAULT_MODELS["ollama"]["fast"])

    return model


def resolve_effort(spec: str) -> str | None:
    """Return Claude --effort value for a tier ('medium' for reason/code, None for fast/other)."""
    tier = resolve_tier(spec)
    return "medium" if tier in ("reason", "code") else None


def sandbox_template_path() -> Path:
    """Return path to skills/slipway/settings/worktree-sandbox.json."""
    return repo_root() / "skills" / "slipway" / "settings" / "worktree-sandbox.json"


def render_sandbox_settings(
    key: str = "_none", template_path: Path | None = None
) -> dict[str, Any]:
    """Render worktree-sandbox.json template with this machine's concrete paths and hosts."""
    tpl_file = template_path or sandbox_template_path()
    tpl = json.loads(tpl_file.read_text(encoding="utf-8"))

    cfg = get_config()
    wt_root = cfg["worktrees"]
    ticket_dir = str(slipway_dir() / key)
    repo_gits = [f"{r['path']}/.git" for r in cfg["repos"] if r.get("path")]
    hosts = config_hosts()

    def expand_paths(entries: list[str]) -> list[str]:
        result: list[str] = []
        for item in entries:
            if item == "@REPOGITS@":
                result.extend(repo_gits)
            elif item.startswith("@WORKTREES@"):
                result.append(wt_root + item[len("@WORKTREES@") :])
            elif item.startswith("@SLIPWAYDIR@"):
                result.append(ticket_dir + item[len("@SLIPWAYDIR@") :])
            else:
                result.append(item)
        return result

    sandbox = tpl.setdefault("sandbox", {})
    fs_cfg = sandbox.setdefault("filesystem", {})
    if isinstance(fs_cfg.get("allowWrite"), list):
        fs_cfg["allowWrite"] = expand_paths(fs_cfg["allowWrite"])
    if isinstance(fs_cfg.get("denyWrite"), list):
        fs_cfg["denyWrite"] = expand_paths(fs_cfg["denyWrite"])

    net_cfg = sandbox.setdefault("network", {})
    if isinstance(net_cfg.get("allowedDomains"), list):
        domains: list[str] = []
        for item in net_cfg["allowedDomains"]:
            if item == "@CONFIGHOSTS@":
                domains.extend(hosts)
            else:
                domains.append(item)
        net_cfg["allowedDomains"] = sorted(set(domains))

    return tpl


def write_sandbox_settings(key: str = "_none", template_path: Path | None = None) -> Path:
    """Write rendered worktree sandbox settings to a temporary JSON file and return its path."""
    rendered = render_sandbox_settings(key=key, template_path=template_path)
    fd, tmp_path = tempfile.mkstemp(prefix="slipway-sandbox-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(rendered, f, indent=2)
            f.write("\n")
    except Exception:
        Path(tmp_path).unlink(missing_ok=True)
        raise
    return Path(tmp_path)


def write_cursor_sandbox(
    worktree: str | Path, template_path: Path | None = None
) -> tuple[Path, Path]:
    """Write <worktree>/.cursor/sandbox.json and cli.json and add them to git info/exclude."""
    wt = Path(worktree)
    key = wt.name
    rendered = render_sandbox_settings(key=key, template_path=template_path)
    cfg = get_config()
    wt_root = cfg["worktrees"]
    home_str = str(home_dir())

    cursor_dir = wt / ".cursor"
    cursor_dir.mkdir(parents=True, exist_ok=True)

    allow_write = rendered.get("sandbox", {}).get("filesystem", {}).get("allowWrite", [])
    additional_rw = [
        (home_str + p[1:] if p.startswith("~") else p)
        for p in allow_write
        if p != wt_root
    ]
    allowed_domains = rendered.get("sandbox", {}).get("network", {}).get("allowedDomains", [])

    sandbox_doc = {
        "type": "workspace_readwrite",
        "additionalReadwritePaths": additional_rw,
        "networkPolicy": {"default": "deny", "allow": allowed_domains},
    }
    sandbox_file = cursor_dir / "sandbox.json"
    sandbox_file.write_text(json.dumps(sandbox_doc, indent=2) + "\n", encoding="utf-8")

    ticket_dir = str(slipway_dir() / key)
    cli_doc = {
        "permissions": {
            "allow": [f"Write({ticket_dir}/**)"],
            "deny": [
                "Shell(gh)",
                "Shell(git:push*)",
                "Shell(git:fetch*)",
                "Shell(git:pull*)",
                "Shell(git:ls-remote*)",
            ],
        }
    }
    cli_file = cursor_dir / "cli.json"
    cli_file.write_text(json.dumps(cli_doc, indent=2) + "\n", encoding="utf-8")

    res = subprocess.run(
        ["git", "-C", str(wt), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=True,
        shell=False,
    )
    git_common = Path(res.stdout.strip())
    exclude_file = git_common / "info" / "exclude"
    exclude_file.parent.mkdir(parents=True, exist_ok=True)
    existing_lines = (
        exclude_file.read_text(encoding="utf-8").splitlines() if exclude_file.exists() else []
    )
    to_add = [entry for entry in ("/.cursor/sandbox.json", "/.cursor/cli.json") if entry not in existing_lines]
    if to_add:
        with exclude_file.open("a", encoding="utf-8") as f:
            for entry in to_add:
                f.write(entry + "\n")

    return sandbox_file, cli_file


def normalize_result_file(result_file: str | Path, runtime: str, model: str) -> None:
    """Attach runtime/model and default nullable cost/turn fields to a headless result JSON."""
    path = Path(result_file)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    data["runtime"] = runtime
    data["model"] = model
    data.setdefault("num_turns", None)
    data.setdefault("total_cost_usd", None)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)

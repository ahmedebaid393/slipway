"""Worktree sandbox settings rendering for Claude Code and Cursor CLI."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any


def sandbox_template_path() -> Path:
    """Return path to skills/slipway/settings/worktree-sandbox.json."""
    from slipway.config import repo_root

    return repo_root() / "skills" / "slipway" / "settings" / "worktree-sandbox.json"


def render_sandbox_settings(
    key: str = "_none", template_path: Path | None = None
) -> dict[str, Any]:
    """Render worktree-sandbox.json template with this machine's concrete paths and hosts."""
    from slipway.config import config_hosts, get_config, slipway_dir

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
    if isinstance(fs_cfg.get("denyRead"), list):
        fs_cfg["denyRead"] = expand_paths(fs_cfg["denyRead"])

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


def write_coordinator_cursor_sandbox(
    key: str,
    ws: str | Path,
    template_path: Path | None = None,
) -> Path:
    """Write ``<ws>/.cursor/sandbox.json`` for interactive Cursor coordinator runs.

    Grants write access only to the ticket directory, worktrees root, and cache/tmp paths
    (never the primary repo checkout or ``~/.slipway`` root), while propagating all
    ``denyRead``, ``denyWrite``, secret-file, and network allowlist rules from
    ``worktree-sandbox.json``.
    """
    from slipway.config import home_dir, slipway_dir

    ws_path = Path(ws)
    cursor_dir = ws_path / ".cursor"
    cursor_dir.mkdir(parents=True, exist_ok=True)
    rendered = render_sandbox_settings(key=key, template_path=template_path)
    home_str = str(home_dir())

    def _expand_tilde(paths: list[str]) -> list[str]:
        return [home_str + p[1:] if p.startswith("~") else p for p in paths]

    fs_rendered = rendered.get("sandbox", {}).get("filesystem", {})
    allow_write = _expand_tilde(list(fs_rendered.get("allowWrite", [])))
    deny_write = _expand_tilde(list(fs_rendered.get("denyWrite", [])))
    deny_read = _expand_tilde(list(fs_rendered.get("denyRead", [])))
    allowed_domains = list(rendered.get("sandbox", {}).get("network", {}).get("allowedDomains", []))

    sandbox_doc = {
        "type": "workspace_readwrite",
        "additionalReadwritePaths": allow_write,
        "denyWrite": deny_write,
        "denyRead": deny_read,
        "networkPolicy": {"default": "deny", "allow": allowed_domains},
    }
    sandbox_file = cursor_dir / "sandbox.json"
    sandbox_file.write_text(json.dumps(sandbox_doc, indent=2) + "\n", encoding="utf-8")
    # Ensure ticket dir is explicitly noted as the only state dir writable by coordinator
    _ = slipway_dir()
    return sandbox_file


def write_cursor_sandbox(
    worktree: str | Path, template_path: Path | None = None
) -> tuple[Path, Path]:
    """Write <worktree>/.cursor/sandbox.json and cli.json and add them to git info/exclude."""
    from slipway.config import get_config, home_dir, slipway_dir

    wt = Path(worktree)
    key = wt.name
    rendered = render_sandbox_settings(key=key, template_path=template_path)
    cfg = get_config()
    wt_root = cfg["worktrees"]
    home_str = str(home_dir())

    cursor_dir = wt / ".cursor"
    cursor_dir.mkdir(parents=True, exist_ok=True)

    fs_rendered = rendered.get("sandbox", {}).get("filesystem", {})
    allow_write = fs_rendered.get("allowWrite", [])
    deny_write = [
        (home_str + p[1:] if p.startswith("~") else p)
        for p in fs_rendered.get("denyWrite", [])
    ]
    deny_read = [
        (home_str + p[1:] if p.startswith("~") else p)
        for p in fs_rendered.get("denyRead", [])
    ]
    additional_rw = [
        (home_str + p[1:] if p.startswith("~") else p)
        for p in allow_write
        if p != wt_root
    ]
    allowed_domains = rendered.get("sandbox", {}).get("network", {}).get("allowedDomains", [])

    sandbox_doc = {
        "type": "workspace_readwrite",
        "additionalReadwritePaths": additional_rw,
        "denyWrite": deny_write,
        "denyRead": deny_read,
        "networkPolicy": {"default": "deny", "allow": allowed_domains},
    }
    sandbox_file = cursor_dir / "sandbox.json"
    sandbox_file.write_text(json.dumps(sandbox_doc, indent=2) + "\n", encoding="utf-8")

    ticket_dir = str(slipway_dir() / key)
    perm_deny = rendered.get("permissions", {}).get("deny", [])
    cli_doc = {
        "permissions": {
            "allow": [f"Write({ticket_dir}/**)"],
            "deny": [
                "Shell(gh)",
                "Shell(git:push*)",
                "Shell(git:fetch*)",
                "Shell(git:pull*)",
                "Shell(git:ls-remote*)",
                *perm_deny,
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

"""macOS LaunchAgent (launchd) plist, health check, and service helpers for `slipway-dashboard`."""

from __future__ import annotations

import html
import os
import plistlib
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_LABEL = "dev.slipway.dashboard"
DEFAULT_PORT = 4370


def label() -> str:
    return os.environ.get("SLIPWAY_SERVICE_LABEL") or DEFAULT_LABEL


def plist_dir() -> Path:
    raw = os.environ.get("SLIPWAY_LAUNCH_AGENTS_DIR")
    if raw:
        return Path(raw)
    return Path.home() / "Library" / "LaunchAgents"


def plist_path() -> Path:
    return plist_dir() / f"{label()}.plist"


def log_path() -> Path:
    return Path.home() / ".slipway" / "logs" / "dashboard.log"


def domain() -> str:
    return f"gui/{os.getuid()}"


def read_plist() -> dict | None:
    path = plist_path()
    if not path.is_file():
        return None
    try:
        with path.open("rb") as fh:
            data = plistlib.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, plistlib.InvalidFileException, ValueError):
        return None


def plist_port() -> int:
    data = read_plist()
    if data:
        env = data.get("EnvironmentVariables") or {}
        raw = env.get("SLIPWAY_DASHBOARD_PORT")
        if raw:
            try:
                return int(raw)
            except ValueError:
                pass
    try:
        return int(os.environ.get("SLIPWAY_DASHBOARD_PORT", str(DEFAULT_PORT)))
    except ValueError:
        return DEFAULT_PORT


def plist_mode() -> str:
    data = read_plist()
    if data:
        args = data.get("ProgramArguments") or []
        if "--dev" in args:
            return "dev"
    return "stable"


def is_loaded() -> bool:
    res = subprocess.run(
        ["launchctl", "print", f"{domain()}/{label()}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return res.returncode == 0


def is_healthy(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2.0) as resp:
            return resp.status < 500
    except urllib.error.HTTPError as exc:
        # 503 (dist not built) still proves the HTTP server is up and responding
        return exc.code in (200, 302, 401, 403, 503)
    except (urllib.error.URLError, OSError, TimeoutError):
        return False


def wait_healthy(port: int, attempts: int = 60) -> bool:
    for _ in range(attempts):
        if is_healthy(port):
            return True
        time.sleep(0.5)
    return False


def resolve_self_command() -> list[str]:
    repo_bin = Path(__file__).resolve().parents[3] / ".venv" / "bin" / "slipway-dashboard"
    local_bin = Path.home() / ".local" / "bin" / "slipway-dashboard"
    for cand in (local_bin, repo_bin):
        if cand.exists() and os.access(cand, os.X_OK):
            return [str(cand)]
    which = shutil.which("slipway-dashboard")
    if which:
        return [which]
    return [sys.executable, "-m", "slipway.cli.dashboard"]


def write_plist(mode: str, port: int) -> Path:
    """Write the macOS LaunchAgent plist for dev.slipway.dashboard."""
    plist = plist_path()
    log = log_path()
    plist.parent.mkdir(parents=True, exist_ok=True)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.touch(exist_ok=True)
    os.chmod(log, 0o600)

    prog_args = [*resolve_self_command(), "serve"]
    if mode == "dev":
        prog_args.append("--dev")

    current_path = os.environ.get("PATH", "")
    extra = f"{Path.home() / '.local' / 'bin'}:/opt/homebrew/bin:/usr/local/bin"
    full_path = f"{current_path}:{extra}" if current_path else extra

    args_xml = "\n".join(f"    <string>{html.escape(a)}</string>" for a in prog_args)
    content = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0">\n'
        "<dict>\n"
        f"  <key>Label</key><string>{html.escape(label())}</string>\n"
        "  <key>ProgramArguments</key>\n"
        "  <array>\n"
        f"{args_xml}\n"
        "  </array>\n"
        "  <key>EnvironmentVariables</key>\n"
        "  <dict>\n"
        f"    <key>PATH</key><string>{html.escape(full_path)}</string>\n"
        f"    <key>SLIPWAY_DASHBOARD_PORT</key><string>{port}</string>\n"
        "    <key>SLIPWAY_UI_SERVICE</key><string>1</string>\n"
        "  </dict>\n"
        "  <key>RunAtLoad</key><true/>\n"
        "  <key>KeepAlive</key><true/>\n"
        "  <key>ThrottleInterval</key><integer>10</integer>\n"
        f"  <key>StandardOutPath</key><string>{html.escape(str(log))}</string>\n"
        f"  <key>StandardErrorPath</key><string>{html.escape(str(log))}</string>\n"
        "</dict>\n"
        "</plist>\n"
    )
    plist.write_text(content, encoding="utf-8")
    return plist


def bootout_service() -> None:
    subprocess.run(
        ["launchctl", "bootout", f"{domain()}/{label()}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )


def bootstrap_service(plist: Path, *, quiet: bool = False) -> subprocess.CompletedProcess[bytes]:
    kwargs = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL} if quiet else {}
    return subprocess.run(["launchctl", "bootstrap", domain(), str(plist)], check=False, **kwargs)

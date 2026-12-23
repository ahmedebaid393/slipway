"""Typer CLI for `slipway-dashboard` (serve, open, macOS LaunchAgent service management)."""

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

import typer

DEFAULT_LABEL = "dev.slipway.dashboard"
DEFAULT_PORT = 4370

app = typer.Typer(
    name="slipway-dashboard",
    help="Slipway local dashboard server and macOS LaunchAgent service.",
    no_args_is_help=False,
    add_completion=False,
)
service_app = typer.Typer(help="Manage the macOS launchd LaunchAgent (dev.slipway.dashboard).")
app.add_typer(service_app, name="service")


def _label() -> str:
    return os.environ.get("SLIPWAY_SERVICE_LABEL") or DEFAULT_LABEL


def _plist_dir() -> Path:
    raw = os.environ.get("SLIPWAY_LAUNCH_AGENTS_DIR")
    if raw:
        return Path(raw)
    return Path.home() / "Library" / "LaunchAgents"


def _plist_path() -> Path:
    return _plist_dir() / f"{_label()}.plist"


def _log_path() -> Path:
    return Path.home() / ".slipway" / "logs" / "dashboard.log"


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _die(msg: str, code: int = 1) -> None:
    typer.echo(f"slipway-dashboard: {msg}", err=True)
    raise typer.Exit(code)


def _need_macos() -> None:
    if sys.platform != "darwin":
        _die(
            "service and open require macOS (launchd). "
            "Run `slipway-dashboard serve` in a terminal instead."
        )


def _read_plist() -> dict | None:
    path = _plist_path()
    if not path.is_file():
        return None
    try:
        with path.open("rb") as fh:
            data = plistlib.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, plistlib.InvalidFileException, ValueError):
        return None


def _plist_port() -> int:
    data = _read_plist()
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


def _plist_mode() -> str:
    data = _read_plist()
    if data:
        args = data.get("ProgramArguments") or []
        if "--dev" in args:
            return "dev"
    return "stable"


def _is_loaded() -> bool:
    res = subprocess.run(
        ["launchctl", "print", f"{_domain()}/{_label()}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return res.returncode == 0


def _is_healthy(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2.0) as resp:
            return resp.status < 500
    except urllib.error.HTTPError as exc:
        # 503 (dist not built) still proves the HTTP server is up and responding
        return exc.code in (200, 302, 401, 403, 503)
    except (urllib.error.URLError, OSError, TimeoutError):
        return False


def _wait_healthy(port: int, attempts: int = 60) -> bool:
    for _ in range(attempts):
        if _is_healthy(port):
            return True
        time.sleep(0.5)
    return False


def _resolve_self_command() -> list[str]:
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
    plist = _plist_path()
    log = _log_path()
    plist.parent.mkdir(parents=True, exist_ok=True)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.touch(exist_ok=True)
    os.chmod(log, 0o600)

    prog_args = [*_resolve_self_command(), "serve"]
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
        f"  <key>Label</key><string>{html.escape(_label())}</string>\n"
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


def _serve_impl(port: int, no_notify: bool, new_link: bool, dev: bool) -> None:
    if dev:
        from slipway.server.dev import run_dev

        extra: list[str] = ["--port", str(port)]
        if no_notify:
            extra.append("--no-notify")
        if new_link:
            extra.append("--new-link")
        raise typer.Exit(run_dev(extra))

    import uvicorn

    from slipway.server.app import create_app

    fastapi_app = create_app(port=port, notify=not no_notify, new_link=new_link)
    token = fastapi_app.state.token
    if os.environ.get("SLIPWAY_UI_RESTARTED"):
        print("Slipway: restarted with the new code (same link)", flush=True)
    else:
        suffix = "" if os.environ.get("SLIPWAY_UI_SERVICE") else f"?t={token}"
        print(f"Slipway: http://127.0.0.1:{port}/{suffix}", flush=True)
        print(
            "  Open this link to review and approve. Without ?t=… the page is view-only. "
            "Ctrl+C stops it.",
            flush=True,
        )
    try:
        uvicorn.run(
            fastapi_app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            access_log=False,
        )
    except OSError as exc:
        _die(f"port {port} is busy (already running? use --port): {exc}")


@app.callback(invoke_without_command=True)
def root_callback(
    ctx: typer.Context,
    port: int = typer.Option(
        DEFAULT_PORT,
        "--port",
        envvar="SLIPWAY_DASHBOARD_PORT",
        help="TCP port to bind on 127.0.0.1.",
    ),
    no_notify: bool = typer.Option(False, "--no-notify", help="Disable macOS notifications."),
    new_link: bool = typer.Option(
        False, "--new-link", help="Rotate the launch token (invalidates prior links/cookies)."
    ),
    dev: bool = typer.Option(
        False, "--dev", help="Auto-reload server and rebuild UI on code changes."
    ),
) -> None:
    """Start the Slipway dashboard server (default action when no subcommand is given)."""
    if ctx.invoked_subcommand is None:
        _serve_impl(port=port, no_notify=no_notify, new_link=new_link, dev=dev)


@app.command("serve")
def serve_cmd(
    port: int = typer.Option(
        DEFAULT_PORT,
        "--port",
        envvar="SLIPWAY_DASHBOARD_PORT",
        help="TCP port to bind on 127.0.0.1.",
    ),
    no_notify: bool = typer.Option(False, "--no-notify", help="Disable macOS notifications."),
    new_link: bool = typer.Option(
        False, "--new-link", help="Rotate the launch token (invalidates prior links/cookies)."
    ),
    dev: bool = typer.Option(
        False, "--dev", help="Auto-reload server and rebuild UI on code changes."
    ),
) -> None:
    """Run the Slipway FastAPI dashboard server in the foreground."""
    _serve_impl(port=port, no_notify=no_notify, new_link=new_link, dev=dev)


@app.command("open")
def open_cmd() -> None:
    """Start the LaunchAgent if needed and open the authenticated Slipway link in your browser."""
    _need_macos()
    plist = _plist_path()
    if not plist.is_file():
        _die("service not installed (run: slipway-dashboard service install)")
    if not _is_loaded():
        subprocess.run(["launchctl", "bootstrap", _domain(), str(plist)], check=False)
    port = _plist_port()
    if not _wait_healthy(port, attempts=60):
        _die(f"Slipway is not answering on port {port}; see {_log_path()}")
    token_file = Path.home() / ".slipway" / ".ui-token"
    token = ""
    for _ in range(10):
        if token_file.is_file():
            token = token_file.read_text(encoding="utf-8").strip()
            if token:
                break
        time.sleep(0.5)
    if not token:
        _die(f"no launch token yet ({token_file})")
    subprocess.run(["open", f"http://127.0.0.1:{port}/?t={token}"], check=False)


@service_app.command("install")
def service_install(
    dev: bool = typer.Option(False, "--dev", help="Run LaunchAgent in auto-reload dev mode."),
    stable: bool = typer.Option(False, "--stable", help="Run LaunchAgent in stable mode."),
    port: int | None = typer.Option(None, "--port", help="Override TCP port for LaunchAgent."),
) -> None:
    """Install and start the macOS LaunchAgent (dev.slipway.dashboard)."""
    _need_macos()
    if dev and stable:
        _die("choose either --dev or --stable, not both")
    existing = _plist_path().is_file()
    mode = "dev" if dev else ("stable" if stable else (_plist_mode() if existing else "stable"))
    target_port = (
        port
        if port is not None
        else (
            _plist_port()
            if existing
            else int(os.environ.get("SLIPWAY_DASHBOARD_PORT", str(DEFAULT_PORT)))
        )
    )
    plist = write_plist(mode, target_port)

    subprocess.run(
        ["launchctl", "bootout", f"{_domain()}/{_label()}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    for _ in range(40):
        if not _is_loaded():
            break
        time.sleep(0.5)

    res = subprocess.run(
        ["launchctl", "bootstrap", _domain(), str(plist)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if res.returncode != 0:
        time.sleep(2.0)
        res = subprocess.run(["launchctl", "bootstrap", _domain(), str(plist)], check=False)
        if res.returncode != 0:
            _die(f"launchctl bootstrap failed (exit {res.returncode})")

    if _wait_healthy(target_port):
        typer.echo(
            f"Slipway service installed ({mode} mode) on http://127.0.0.1:{target_port}"
        )
    else:
        typer.echo(
            f"Slipway service installed ({mode} mode) but not answering yet; see {_log_path()}"
        )


@service_app.command("status")
def service_status() -> None:
    """Show the status of the Slipway macOS LaunchAgent."""
    _need_macos()
    if not _plist_path().is_file():
        typer.echo("Slipway service: not installed (slipway-dashboard service install)")
        return
    port = _plist_port()
    state = "loaded" if _is_loaded() else "stopped"
    health = "up" if _is_healthy(port) else "down"
    typer.echo(
        f"Slipway service: {state}, {_plist_mode()} mode, port {port}, http {health}, "
        f"log {_log_path()}"
    )


@service_app.command("restart")
def service_restart() -> None:
    """Restart the Slipway macOS LaunchAgent."""
    _need_macos()
    plist = _plist_path()
    if not plist.is_file():
        _die("not installed (slipway-dashboard service install)")
    if not _is_loaded():
        subprocess.run(["launchctl", "bootstrap", _domain(), str(plist)], check=False)
    subprocess.run(["launchctl", "kickstart", "-k", f"{_domain()}/{_label()}"], check=False)
    port = _plist_port()
    if _wait_healthy(port):
        typer.echo("Slipway restarted")
    else:
        _die(f"restarted but not answering; see {_log_path()}")


@service_app.command("stop")
def service_stop() -> None:
    """Stop the Slipway macOS LaunchAgent."""
    _need_macos()
    subprocess.run(
        ["launchctl", "bootout", f"{_domain()}/{_label()}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    typer.echo("Slipway service stopped (service install or open starts it again)")


@service_app.command("uninstall")
def service_uninstall() -> None:
    """Stop and remove the Slipway macOS LaunchAgent plist."""
    _need_macos()
    subprocess.run(
        ["launchctl", "bootout", f"{_domain()}/{_label()}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    plist = _plist_path()
    if plist.exists():
        plist.unlink()
    typer.echo("Slipway service removed")


def main() -> None:
    app()


if __name__ == "__main__":
    main()

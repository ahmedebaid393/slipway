"""Typer CLI for `slipway-dashboard` (serve, open, macOS LaunchAgent service management)."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import typer

from slipway.cli.dashboard_service import (
    DEFAULT_LABEL,
    DEFAULT_PORT,
    bootout_service,
    bootstrap_service,
    domain,
    is_healthy,
    is_loaded,
    label,
    log_path,
    plist_mode,
    plist_path,
    plist_port,
    wait_healthy,
    write_plist,
)

__all__ = ["DEFAULT_LABEL", "DEFAULT_PORT", "app", "main", "service_app", "write_plist"]

app = typer.Typer(
    name="slipway-dashboard",
    help="Slipway local dashboard server and macOS LaunchAgent service.",
    no_args_is_help=False,
    add_completion=False,
)
service_app = typer.Typer(help="Manage the macOS launchd LaunchAgent (dev.slipway.dashboard).")
app.add_typer(service_app, name="service")


def _die(msg: str, code: int = 1) -> None:
    typer.echo(f"slipway-dashboard: {msg}", err=True)
    raise typer.Exit(code)


def _need_macos() -> None:
    if sys.platform != "darwin":
        _die(
            "service and open require macOS (launchd). "
            "Run `slipway-dashboard serve` in a terminal instead."
        )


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
    plist = plist_path()
    if not plist.is_file():
        _die("service not installed (run: slipway-dashboard service install)")
    if not is_loaded():
        bootstrap_service(plist)
    port = plist_port()
    if not wait_healthy(port, attempts=60):
        _die(f"Slipway is not answering on port {port}; see {log_path()}")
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
    existing = plist_path().is_file()
    mode = "dev" if dev else ("stable" if stable else (plist_mode() if existing else "stable"))
    target_port = (
        port
        if port is not None
        else (
            plist_port()
            if existing
            else int(os.environ.get("SLIPWAY_DASHBOARD_PORT", str(DEFAULT_PORT)))
        )
    )
    plist = write_plist(mode, target_port)
    bootout_service()
    for _ in range(40):
        if not is_loaded():
            break
        time.sleep(0.5)

    res = bootstrap_service(plist, quiet=True)
    if res.returncode != 0:
        time.sleep(2.0)
        res = bootstrap_service(plist)
        if res.returncode != 0:
            _die(f"launchctl bootstrap failed (exit {res.returncode})")

    if wait_healthy(target_port):
        typer.echo(
            f"Slipway service installed ({mode} mode) on http://127.0.0.1:{target_port}"
        )
    else:
        typer.echo(
            f"Slipway service installed ({mode} mode) but not answering yet; see {log_path()}"
        )


@service_app.command("status")
def service_status() -> None:
    """Show the status of the Slipway macOS LaunchAgent."""
    _need_macos()
    if not plist_path().is_file():
        typer.echo("Slipway service: not installed (slipway-dashboard service install)")
        return
    port = plist_port()
    state = "loaded" if is_loaded() else "stopped"
    health = "up" if is_healthy(port) else "down"
    typer.echo(
        f"Slipway service: {state}, {plist_mode()} mode, port {port}, http {health}, "
        f"log {log_path()}"
    )


@service_app.command("restart")
def service_restart() -> None:
    """Restart the Slipway macOS LaunchAgent."""
    _need_macos()
    plist = plist_path()
    if not plist.is_file():
        _die("not installed (slipway-dashboard service install)")
    if not is_loaded():
        bootstrap_service(plist)
    subprocess.run(["launchctl", "kickstart", "-k", f"{domain()}/{label()}"], check=False)
    port = plist_port()
    if wait_healthy(port):
        typer.echo("Slipway restarted")
    else:
        _die(f"restarted but not answering; see {log_path()}")


@service_app.command("stop")
def service_stop() -> None:
    """Stop the Slipway macOS LaunchAgent."""
    _need_macos()
    bootout_service()
    typer.echo("Slipway service stopped (service install or open starts it again)")


@service_app.command("uninstall")
def service_uninstall() -> None:
    """Stop and remove the Slipway macOS LaunchAgent plist."""
    _need_macos()
    bootout_service()
    plist = plist_path()
    if plist.exists():
        plist.unlink()
    typer.echo("Slipway service removed")


def main() -> None:
    app()


if __name__ == "__main__":
    main()

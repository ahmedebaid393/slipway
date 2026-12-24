"""Core CLI commands: install, uninstall, app-install, chats, sandbox, config, key, state."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Annotated, Any

import typer

from slipway import SlipwayError
from slipway.chats import setup as chats_setup
from slipway.cli.app_bundle import build_app_bundle
from slipway.cli.install import run_install, run_uninstall
from slipway.cli.sandbox import create_sandbox, remove_sandbox
from slipway.config import (
    config_path,
    get_config,
    repo_names,
    repo_path,
    repo_profile,
    resolve_model,
    resolve_runtime,
)
from slipway.keys import branch_re, is_valid_key, key_re, project, ticket_re
from slipway.state import append_log, get_nested, read_state, update_state, utc_now

state_app = typer.Typer(help="Read and atomically update ~/.slipway/<KEY>/state.json and log.md.")


def fail(msg: str, code: int = 1) -> None:
    typer.echo(msg, err=True)
    raise typer.Exit(code)


def _validate_jq_extra_args(args: list[str]) -> list[str]:
    """Allow ONLY `--arg <name> <val>` and `--argjson <name> <json>`."""
    out: list[str] = []
    i = 0
    while i < len(args):
        if args[i] not in ("--arg", "--argjson") or i + 2 >= len(args):
            raise SlipwayError(f"disallowed jq flag: {args[i]}", code=400)
        out.extend(args[i : i + 3])
        i += 3
    return out


def _run_jq(data: dict[str, Any], expr: str, extra_args: list[str] | None = None, *, raw: bool = False) -> str:
    jq_bin = shutil.which("jq")
    if not jq_bin:
        raise SlipwayError("jq is required for jq filter/update expressions", code=500)
    cmd = [jq_bin, *(["-r"] if raw else []), *(_validate_jq_extra_args(extra_args) if extra_args else []), "--", expr]
    res = subprocess.run(
        cmd,
        input=json.dumps(data),
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    if res.returncode != 0:
        msg = (res.stderr or res.stdout or "jq error").strip()
        raise SlipwayError(msg, code=400)
    return res.stdout


@state_app.command("now")
def state_now() -> None:
    """Print current UTC ISO-8601 timestamp."""
    typer.echo(utc_now())


@state_app.command("get")
def state_get(
    key: str = typer.Argument(..., help="Ticket key (e.g. PROJ-123)."),
    expr: str = typer.Argument(".", help="Optional jq or dot-path filter (default '.')."),
) -> None:
    """Print ~/.slipway/<KEY>/state.json (or a filter expression of it)."""
    if not is_valid_key(key):
        fail(f"invalid ticket key: {key}", 2)
    st = read_state(key)
    if st is None:
        fail(f"slipway-state: no state for {key}", 1)
    if expr in ("", "."):
        typer.echo(json.dumps(st, indent=2))
        return
    if shutil.which("jq"):
        try:
            out = _run_jq(st, expr, raw=True)
            sys.stdout.write(out)
            return
        except SlipwayError as exc:
            fail(f"slipway-state: {exc.message}", 1)
    val = get_nested(st, expr)
    if isinstance(val, (dict, list)):
        typer.echo(json.dumps(val, indent=2))
    elif val is None:
        typer.echo("null")
    else:
        typer.echo(str(val))


@state_app.command(
    "set",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
def state_set(
    ctx: typer.Context,
    key: str = typer.Argument(..., help="Ticket key (e.g. PROJ-123)."),
    update_expr: str = typer.Argument(..., help="jq update expression or JSON object patch."),
) -> None:
    """Atomically update ~/.slipway/<KEY>/state.json with validation and stage logging."""
    if not is_valid_key(key):
        fail(f"invalid ticket key: {key}", 2)

    extra_jq_args = list(ctx.args)

    def _apply(cur: dict[str, Any]) -> dict[str, Any]:
        trimmed = update_expr.strip()
        if trimmed.startswith("{") and not extra_jq_args:
            try:
                patch = json.loads(trimmed)
                if isinstance(patch, dict):
                    merged = dict(cur)
                    merged.update(patch)
                    return merged
            except ValueError:
                pass
        jq_args = [*extra_jq_args, "--arg", "now", utc_now()]
        out = _run_jq(cur, update_expr, jq_args, raw=False)
        parsed = json.loads(out)
        if not isinstance(parsed, dict):
            raise SlipwayError("state update must produce a JSON object", code=400)
        return parsed

    try:
        update_state(key, _apply)
    except SlipwayError as exc:
        fail(f"slipway-state: refused: {exc.message}", 3 if "timeout" in exc.message else 1)
    except ValueError as exc:
        fail(f"slipway-state: refused: {exc}", 1)


@state_app.command("log")
def state_log(
    key: str = typer.Argument(..., help="Ticket key."),
    stage: str = typer.Argument(..., help="Stage name."),
    text: Annotated[list[str], typer.Argument(help="Log entry text.")] = ...,
) -> None:
    """Append `<UTC> <stage>: <text>` to ~/.slipway/<KEY>/log.md."""
    if not is_valid_key(key):
        fail(f"invalid ticket key: {key}", 2)
    try:
        append_log(key, stage, " ".join(text))
    except SlipwayError as exc:
        fail(exc.message, 1)


def register(app: typer.Typer) -> None:
    """Register core commands and the `state` sub-app onto the root Typer app."""
    app.add_typer(state_app, name="state")

    @app.command("install")
    def cmd_install(
        chats: bool = typer.Option(False, "--chats", help="Prompt again for Chats tab sources."),
        uninstall: bool = typer.Option(False, "--uninstall", help="Uninstall recorded Slipway links/hooks."),
        purge: bool = typer.Option(False, "--purge", help="With --uninstall, also purge ~/.slipway and config."),
        light: bool = typer.Option(False, "--light", help="Light offline install (links, config, settings, manifest)."),
    ) -> None:
        """Install or update Slipway links, hooks, console build, LaunchAgent, and Slipway.app."""
        rc = run_install(
            chats_ask=chats,
            uninstall=uninstall,
            purge=purge,
            light=True if light else None,
        )
        if rc != 0:
            raise typer.Exit(rc)

    @app.command("uninstall")
    def cmd_uninstall(
        purge: bool = typer.Option(
            False, "--purge", help="Also delete ~/.slipway (tickets), ~/.claude/slipway.json, and backups."
        ),
    ) -> None:
        """Remove everything recorded by `slipway install`."""
        rc = run_uninstall(purge=purge)
        if rc != 0:
            raise typer.Exit(rc)

    @app.command("app-install")
    def cmd_app_install(
        app_dir: Annotated[Path | None, typer.Option("--app-dir", help="Target directory for Slipway.app.")] = None,
    ) -> None:
        """Build ~/Applications/Slipway.app (macOS Dock/Spotlight launcher)."""
        path = build_app_bundle(app_dir=app_dir)
        if path is not None:
            typer.echo(f"Slipway.app installed: {path}")

    @app.command("chats")
    def cmd_chats(
        ask: bool = typer.Option(False, "--ask", help="Interactively choose chat sources again."),
    ) -> None:
        """Configure and index agent chat sources for the Slipway Chats tab."""
        rc = chats_setup.main(["--ask"] if ask else [])
        if rc != 0:
            raise typer.Exit(rc)

    @app.command("sandbox")
    def cmd_sandbox(
        number: int = typer.Argument(1, help="Sandbox ticket number (default 1 -> SBX-1)."),
        remove: bool = typer.Option(False, "--remove", help="Remove the sandbox ticket folder."),
    ) -> None:
        """Create (or remove) a local rehearsal sandbox ticket (~/.slipway/SBX-<N>)."""
        try:
            if remove:
                path = remove_sandbox(number)
                typer.echo(f"removed {path}")
            else:
                path = create_sandbox(number)
                typer.echo(
                    f"created {path} (gate 1 waiting). Open Slipway with its launch link, "
                    f"then #/SBX-{number}/review"
                )
        except ValueError as exc:
            fail(str(exc), 1)

    @app.command("config")
    def cmd_config(
        json_out: bool = typer.Option(False, "--json", help="Print normalized config as JSON."),
        repo: str | None = typer.Option(None, "--repo-path", help="Print absolute checkout path for a repo name."),
    ) -> None:
        """Print effective Slipway machine configuration (no secrets)."""
        cfg = get_config()
        if repo:
            p = repo_path(repo, cfg)
            if not p:
                fail(f"slipway config: unknown repo {repo}", 2)
            typer.echo(p)
            return
        if json_out:
            typer.echo(json.dumps(cfg, indent=2))
            return

        rt = resolve_runtime()
        cfg_file = config_path()
        missing = "" if cfg_file.is_file() else " (missing: run slipway install)"
        typer.echo(f"config:    {cfg_file}{missing}")
        for name in repo_names(cfg):
            typer.echo(f"repo:      {name} = {repo_path(name, cfg)} (profile {repo_profile(name, cfg) or 'none'})")
        tracker = cfg["tracker"]
        tracker_detail = (
            tracker.get("repo") or "(unset)"
            if tracker["type"] == "github"
            else f"{tracker.get('site') or '(unset)'} {tracker.get('project')}"
        )
        typer.echo(f"worktrees: {cfg['worktrees']}")
        typer.echo(f"ghUser:    {cfg.get('ghUser') or '(unset)'}")
        typer.echo(f"tracker:   {tracker['type']} ({tracker_detail})")
        typer.echo(
            f"targets:   {' '.join(cfg['targets'])} "
            f"(merges {cfg['mergeTarget']}, approval required: {str(cfg['requireApproval']).lower()})"
        )
        typer.echo(
            f"runtime:   {rt} "
            f"(reason {resolve_model('reason', rt)}, code {resolve_model('code', rt)}, fast {resolve_model('fast', rt)})"
        )

    @app.command("key")
    def cmd_key(
        candidate: str | None = typer.Argument(None, help="Optional ticket key to validate."),
        json_out: bool = typer.Option(False, "--json", help="Print key rules as JSON."),
    ) -> None:
        """Print active ticket-key rules or validate a ticket key."""
        cfg = get_config()
        info = {
            "tracker": cfg["tracker"]["type"],
            "project": project(),
            "keyRe": key_re().pattern,
            "ticketRe": ticket_re().pattern,
            "branchRe": branch_re().pattern,
        }
        if candidate is not None:
            if not is_valid_key(candidate):
                fail(f"invalid ticket key: {candidate}", 1)
            typer.echo(candidate)
            return
        if json_out:
            typer.echo(json.dumps(info, indent=2))
            return
        for k, v in info.items():
            typer.echo(f"{k}: {v}")

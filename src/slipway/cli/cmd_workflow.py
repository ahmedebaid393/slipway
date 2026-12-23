"""Workflow CLI commands: lock, rounds, gate-check, worktree, run-agent, review, metrics."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Annotated

import typer

from slipway import SlipwayError
from slipway import lock as run_lock
from slipway.cli.cmd_core import fail
from slipway.docs import gate_check as do_gate_check
from slipway.git.worktree import ensure_worktree
from slipway.keys import is_valid_key
from slipway.metrics import compute_metrics, metrics_path
from slipway.rounds import ROUND_KINDS, RoundLimitError, check_round, take_round
from slipway.runners.headless import HeadlessError, run_bundled_review, run_headless_agent

lock_app = typer.Typer(help="Manage per-ticket run locks (~/.slipway/<KEY>/run.lock).")


@lock_app.command("acquire")
def lock_acquire(
    key: str = typer.Argument(..., help="Ticket key."),
    what: str | None = typer.Argument(None, help="Description of what holds the lock."),
) -> None:
    """Acquire or refresh the run lock for KEY."""
    if not is_valid_key(key):
        fail(f"invalid ticket key: {key}", 2)
    try:
        info = run_lock.acquire(key, what=what)
        typer.echo(f"lock: {key} taken by {info['owner']}")
    except SlipwayError as exc:
        fail(f"lock: {exc.message}", 1)


@lock_app.command("check")
def lock_check(key: str = typer.Argument(..., help="Ticket key.")) -> None:
    """Exit 0 if lock is yours, 1 if held by someone else, 3 if free/stale."""
    if not is_valid_key(key):
        fail(f"invalid ticket key: {key}", 2)
    st = run_lock.check(key)
    if st == "mine":
        raise typer.Exit(0)
    if st == "free":
        raise typer.Exit(3)
    cur = run_lock.read(key) or {}
    fail(
        f"lock: {key} is held by {cur.get('owner')} since {cur.get('startedAt')} ({cur.get('what')})",
        1,
    )


@lock_app.command("heartbeat")
def lock_heartbeat(key: str = typer.Argument(..., help="Ticket key.")) -> None:
    """Refresh lock heartbeat when owned by caller."""
    if not is_valid_key(key):
        fail(f"invalid ticket key: {key}", 2)
    run_lock.heartbeat(key)


@lock_app.command("release")
def lock_release(key: str = typer.Argument(..., help="Ticket key.")) -> None:
    """Release the lock when owned by caller or stale."""
    if not is_valid_key(key):
        fail(f"invalid ticket key: {key}", 2)
    if os.environ.get("SLIPWAY_LOCK_OWNER", "").startswith("ui:"):
        typer.echo("lock: Slipway releases the lock of its own runs")
        return
    if run_lock.release(key):
        typer.echo(f"lock: {key} released")
    else:
        cur = run_lock.read(key) or {}
        fail(f"lock: {key} is held by {cur.get('owner')}, not released", 1)


@lock_app.command("status")
def lock_status(key: str = typer.Argument(..., help="Ticket key.")) -> None:
    """Print current lock status as JSON (or {} if unlocked)."""
    if not is_valid_key(key):
        fail(f"invalid ticket key: {key}", 2)
    cur = run_lock.read(key)
    typer.echo(json.dumps(cur or {}))


@lock_app.command("takeover")
def lock_takeover(key: str = typer.Argument(..., help="Ticket key.")) -> None:
    """Force-remove a ticket's run lock (human override only)."""
    if not is_valid_key(key):
        fail(f"invalid ticket key: {key}", 2)
    was = run_lock.take_over(key)
    typer.echo(json.dumps({"key": key, "was": was["owner"] if was else None}))


def register(app: typer.Typer) -> None:
    """Register workflow commands and the `lock` sub-app onto the root Typer app."""
    app.add_typer(lock_app, name="lock")

    @app.command("rounds")
    def cmd_rounds(
        key: str = typer.Argument(..., help="Ticket key."),
        repo: str = typer.Argument(..., help="Repository name."),
        kind: str = typer.Argument(..., help="Round kind: review|fixReview|ci|conflict."),
        action: str = typer.Argument(..., help="check or take."),
    ) -> None:
        """Check or consume one fix round (exits 7 when round limit is reached)."""
        if kind not in ROUND_KINDS or action not in ("check", "take"):
            fail("usage: slipway rounds <KEY> <repo> <review|fixReview|ci|conflict> <check|take>", 2)
        try:
            if action == "take":
                info = take_round(key, repo, kind)
                typer.echo(f"round {info['count']} of {info['allowed']}")
            else:
                info = check_round(key, repo, kind)
                typer.echo(f"round {info['count'] + 1} of {info['allowed']} available")
        except RoundLimitError as exc:
            fail(exc.message, 7)
        except SlipwayError as exc:
            fail(exc.message, 2)

    @app.command("gate-check")
    def cmd_gate_check(
        key: str = typer.Argument(..., help="Ticket key."),
        gate: str = typer.Argument(..., help="Gate name: ticket or plan."),
    ) -> None:
        """Print the human gate decision JSON for KEY and GATE (ticket|plan)."""
        res = do_gate_check(key, gate)
        typer.echo(json.dumps(res, separators=(",", ":")))
        if res.get("status") == "error":
            raise typer.Exit(1)

    @app.command("worktree")
    def cmd_worktree(
        repo: str = typer.Argument(..., help="Configured repository name."),
        key: str = typer.Argument(..., help="Real ticket key (e.g. PROJ-123)."),
        kind: str = typer.Argument(..., help="Branch prefix: fix or feat."),
    ) -> None:
        """Create or reuse <worktrees>/<repo>/<KEY> on <kind>/<KEY> and print its path."""
        try:
            wt = ensure_worktree(repo, key, kind)
            typer.echo(str(wt))
        except SlipwayError as exc:
            fail(exc.message, 2 if exc.code == 400 else 1)

    @app.command("run-agent")
    def cmd_run_agent(
        worktree: Annotated[Path, typer.Argument(help="Worktree directory inside configured worktrees root.")],
        key: Annotated[str, typer.Argument(help="Ticket key.")],
        role: Annotated[str, typer.Argument(help="Role prompt name (e.g. implementer).")],
        model: Annotated[str, typer.Argument(help="Model tier (reason|code|fast), alias, or explicit model id.")],
        task_file: Annotated[Path, typer.Argument(help="Path to the task prompt markdown file.")],
        max_turns: Annotated[int, typer.Argument(help="Maximum turns (default 80).")] = 80,
        round_kind: Annotated[
            str | None,
            typer.Option("--round-kind", envvar="SLIPWAY_ROUND_KIND", help="Round kind for mode: fixes runs."),
        ] = None,
    ) -> None:
        """Run a sandboxed headless implementer/fixer agent inside a ticket worktree."""
        try:
            res = run_headless_agent(
                worktree,
                key,
                role,
                model,
                task_file,
                max_turns=max_turns,
                round_kind=round_kind,
            )
        except HeadlessError as exc:
            fail(exc.message, exc.exit_code)
        except SlipwayError as exc:
            fail(exc.message, 1)

        typer.echo(res["result_path"])
        if res["exit_code"] != 0:
            raise typer.Exit(res["exit_code"])

    @app.command("review")
    def cmd_review(
        worktree: Annotated[Path, typer.Argument(help="Worktree directory inside configured worktrees root.")],
        key: str = typer.Argument(..., help="Ticket key."),
        kind: str = typer.Argument(..., help="Review kind: code-review or security-review."),
        effort: str = typer.Argument("high", help="Review effort: low|medium|high|xhigh|max."),
    ) -> None:
        """Run a sandboxed read-only code-review or security-review inside a ticket worktree."""
        try:
            res = run_bundled_review(worktree, key, kind, effort=effort)
        except HeadlessError as exc:
            fail(exc.message, exc.exit_code)
        except SlipwayError as exc:
            fail(exc.message, 1)

        typer.echo(res["result_path"])
        if res["exit_code"] != 0:
            raise typer.Exit(res["exit_code"])

    @app.command("metrics")
    def cmd_metrics(
        key: str = typer.Argument(..., help="Ticket key."),
        json_out: bool = typer.Option(False, "--json", help="Print computed metrics JSON to stdout."),
    ) -> None:
        """Compute and write ~/.slipway/<KEY>/metrics.json."""
        try:
            data = compute_metrics(key, write=True)
        except SlipwayError as exc:
            fail(exc.message, 2 if exc.code == 400 else 1)
        if json_out:
            typer.echo(json.dumps(data, indent=2))
        else:
            typer.echo(str(metrics_path(key)))

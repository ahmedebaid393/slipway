"""Primary Typer CLI (`slipway`) implementing every Slipway workflow and management command."""

from __future__ import annotations

import typer

from slipway import __version__
from slipway.cli import cmd_core, cmd_git, cmd_workflow
from slipway.cli import dashboard as dashboard_cli
from slipway.cli.cmd_core import state_app
from slipway.cli.cmd_git import review_threads_app
from slipway.cli.cmd_workflow import lock_app
from slipway.git.merge import merge_pr
from slipway.git.pr import (
    list_pr_comments,
    list_review_threads,
    pr_snapshot,
    reply_review_thread,
)

__all__ = [
    "app",
    "list_pr_comments",
    "list_review_threads",
    "lock_app",
    "merge_pr",
    "pr_snapshot",
    "reply_review_thread",
    "review_threads_app",
    "state_app",
]

app = typer.Typer(
    name="slipway",
    help="Slipway — local-first AI engineering delivery console and workflow engine.",
    no_args_is_help=True,
    add_completion=False,
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"slipway {__version__}")
        raise typer.Exit(0)


@app.callback()
def main_callback(
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        callback=_version_callback,
        is_eager=True,
        help="Show Slipway version and exit.",
    ),
) -> None:
    """Slipway CLI."""


cmd_core.register(app)
cmd_workflow.register(app)
cmd_git.register(app)
app.add_typer(dashboard_cli.app, name="dashboard")


if __name__ == "__main__":
    app()

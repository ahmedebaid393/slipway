"""Git, verification, PR, review-threads, and merge CLI commands."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated

import typer

from slipway import SlipwayError
from slipway.cli.cmd_core import fail
from slipway.git.risk import risk_tier as compute_risk_tier
from slipway.git.verify import run_typecheck, run_verify

review_threads_app = typer.Typer(help="List unresolved PR review threads or reply to a thread.")


@review_threads_app.command("list")
def review_threads_list(
    repo_dir: Annotated[Path, typer.Argument(help="Repository or worktree path.")],
    prs: Annotated[list[int], typer.Argument(help="One or more PR numbers.")],
) -> None:
    """List unresolved PR review threads as JSON."""
    from slipway.cli import main as _main

    try:
        res = _main.list_review_threads(repo_dir, prs)
    except SlipwayError as exc:
        fail(exc.message, 1)
    typer.echo(json.dumps(res, indent=2))


@review_threads_app.command("reply")
def review_threads_reply(
    repo_dir: Annotated[Path, typer.Argument(help="Repository or worktree path.")],
    thread_id: Annotated[str, typer.Argument(help="GitHub GraphQL review thread ID.")],
    body_file: Annotated[Path, typer.Argument(help="File containing the reply markdown.")],
) -> None:
    """Post a reply to a PR review thread (never resolves the thread)."""
    from slipway.cli import main as _main

    if not body_file.is_file():
        fail(f"review-threads: body file not found: {body_file}", 2)
    try:
        url = _main.reply_review_thread(repo_dir, thread_id, body_file.read_text(encoding="utf-8"))
        typer.echo(url)
    except SlipwayError as exc:
        fail(exc.message, 1)


def register(app: typer.Typer) -> None:
    """Register git/PR/merge commands and `review-threads` sub-app onto the root Typer app."""
    app.add_typer(review_threads_app, name="review-threads")

    @app.command("verify")
    def cmd_verify(
        directory: Annotated[Path, typer.Argument(help="Repository or worktree directory.")] = Path("."),
        changed: bool = typer.Option(False, "--changed", help="Run changed_steps on files changed vs merge target."),
        offline: bool = typer.Option(False, "--offline", help="Use OFFLINE_STEPS when defined."),
        unsandboxed: bool = typer.Option(False, "--unsandboxed", help="Run UNSANDBOXED_STEPS (refused in sandbox)."),
    ) -> None:
        """Run the repository's configured verification profile."""
        try:
            res = run_verify(directory, changed=changed, offline=offline, unsandboxed=unsandboxed)
        except SlipwayError as exc:
            fail(exc.message, 2 if exc.code in (400, 403, 404) else 1)

        typer.echo(f"slipway-verify · {res['repo']} · {res['mode']} · {res['branch']}@{res['sha']}")
        for step in res.get("steps") or []:
            typer.echo(f"{step['status']:<4} {step['name']:<24} {step['seconds']:>4}s")
        for step in res.get("steps") or []:
            if step["status"] == "FAIL" and step.get("tail"):
                typer.echo(f"\n── {step['name']}: last 25 lines ({step['log']})")
                typer.echo(step["tail"])
        if res.get("notChecked"):
            typer.echo(f"\nNot checked: {res['notChecked']}")
        if res.get("logDir"):
            typer.echo(f"Logs: {res['logDir']}")
        if not res.get("ok"):
            raise typer.Exit(1)

    @app.command(
        "typecheck",
        context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
    )
    def cmd_typecheck(ctx: typer.Context) -> None:
        """Run a type-checker and fail only on errors in files changed on this branch."""
        if not ctx.args:
            fail("usage: slipway typecheck <type-check command...>", 2)
        try:
            res = run_typecheck(list(ctx.args))
        except SlipwayError as exc:
            fail(exc.message, 2)
        if res.get("output"):
            sys.stdout.write(res["output"])
            if not res["output"].endswith("\n"):
                sys.stdout.write("\n")
        msg = res.get("message") or res.get("summary")
        if msg:
            typer.echo(msg, err=True)
        if not res.get("ok"):
            raise typer.Exit(int(res.get("exitCode") or 1))

    @app.command("risk-tier")
    def cmd_risk_tier(
        worktree: Annotated[Path, typer.Argument(help="Worktree directory.")],
        json_out: bool = typer.Option(False, "--json", help="Print structured JSON instead of plain lines."),
    ) -> None:
        """Classify the risk tier (Automated | Attested | Reviewed) for a worktree."""
        try:
            res = compute_risk_tier(worktree)
        except SlipwayError as exc:
            fail(exc.message, 2)
        if json_out:
            typer.echo(json.dumps(res, indent=2))
            return
        typer.echo(res["tier"])
        for reason in res["reasons"]:
            typer.echo(reason)

    @app.command("pr-snapshot")
    def cmd_pr_snapshot(
        repo: str = typer.Argument(..., help="Repository name."),
        key: str = typer.Argument(..., help="Real ticket key."),
        no_save: bool = typer.Option(False, "--no-save", help="Do not update the saved watch baseline."),
    ) -> None:
        """Snapshot PR status and print changed watch events as JSON."""
        from slipway.cli import main as _main

        try:
            res = _main.pr_snapshot(repo, key, save=not no_save)
        except SlipwayError as exc:
            fail(exc.message, 2 if exc.code == 400 else 1)
        typer.echo(json.dumps(res, indent=2))

    @app.command("pr-comments")
    def cmd_pr_comments(
        repo_dir: Annotated[Path, typer.Argument(help="Repository or worktree path.")],
        prs: Annotated[list[int], typer.Argument(help="One or more PR numbers.")],
    ) -> None:
        """List unanswered top-level reviewer comments on the given PRs as JSON."""
        from slipway.cli import main as _main

        try:
            res = _main.list_pr_comments(repo_dir, prs)
        except SlipwayError as exc:
            fail(exc.message, 2 if exc.code == 400 else 1)
        typer.echo(json.dumps(res, indent=2))

    @app.command("merge")
    def cmd_merge(
        repo: str = typer.Argument(..., help="Configured repository name."),
        key: str = typer.Argument(..., help="Real ticket key."),
        dry_run: bool = typer.Option(False, "--dry-run", help="Check preconditions without merging."),
        pr: int | None = typer.Option(None, "--pr", help="Explicit PR number override."),
    ) -> None:
        """Verify every merge precondition and squash-merge the merge-target PR."""
        from slipway.cli import main as _main

        try:
            res = _main.merge_pr(repo, key, dry_run=dry_run, pr_number=pr)
        except SlipwayError as exc:
            fail(exc.message, 2 if exc.code == 400 else 1)

        typer.echo(f"slipway-merge · {res['repo']} · {res['key']} · PR #{res['pr']} {res.get('url') or ''}")
        for chk in res.get("checks") or []:
            icon = "✅" if chk["ok"] else "❌"
            label = chk.get("message") or chk.get("label") or ""
            typer.echo(f"  {icon} {label}")
        for warn in res.get("warnings") or []:
            typer.echo(f"  ⚠️  {warn}")
        if not res.get("ok"):
            fail("REFUSE: preconditions not met, nothing merged", 1)
        if dry_run:
            typer.echo(f"DRY-RUN: would run gh pr merge {res['pr']} --squash")
            return
        typer.echo(
            f"MERGED #{res['pr']} into {res['mergeTarget']}. "
            "Any deployment after it, and moving the ticket to Done, stay yours."
        )

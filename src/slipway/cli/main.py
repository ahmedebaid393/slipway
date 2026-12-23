"""Primary Typer CLI (`slipway`) implementing every Slipway workflow and management command."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Annotated, Any

import typer

from slipway import SlipwayError, __version__
from slipway import lock as run_lock
from slipway.chats import setup as chats_setup
from slipway.cli import dashboard as dashboard_cli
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
from slipway.docs import gate_check as do_gate_check
from slipway.git.merge import merge_pr
from slipway.git.pr import (
    list_pr_comments,
    list_review_threads,
    pr_snapshot,
    reply_review_thread,
)
from slipway.git.risk import risk_tier as compute_risk_tier
from slipway.git.verify import run_typecheck, run_verify
from slipway.git.worktree import ensure_worktree
from slipway.keys import (
    branch_re,
    is_valid_key,
    key_re,
    project,
    ticket_re,
)
from slipway.metrics import compute_metrics, metrics_path
from slipway.rounds import ROUND_KINDS, RoundLimitError, check_round, take_round
from slipway.runners.headless import HeadlessError, run_bundled_review, run_headless_agent
from slipway.state import (
    append_log,
    get_nested,
    read_state,
    update_state,
    utc_now,
)

app = typer.Typer(
    name="slipway",
    help="Slipway — local-first AI engineering delivery console and workflow engine.",
    no_args_is_help=True,
    add_completion=False,
)

state_app = typer.Typer(help="Read and atomically update ~/.slipway/<KEY>/state.json and log.md.")
lock_app = typer.Typer(help="Manage per-ticket run locks (~/.slipway/<KEY>/run.lock).")
review_threads_app = typer.Typer(help="List unresolved PR review threads or reply to a thread.")

app.add_typer(state_app, name="state")
app.add_typer(lock_app, name="lock")
app.add_typer(review_threads_app, name="review-threads")
app.add_typer(dashboard_cli.app, name="dashboard")


def _fail(msg: str, code: int = 1) -> None:
    typer.echo(msg, err=True)
    raise typer.Exit(code)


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


# ---------- install / uninstall / app-install / chats / sandbox ----------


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
        _fail(str(exc), 1)


# ---------- config / key ----------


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
            _fail(f"slipway config: unknown repo {repo}", 2)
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
            _fail(f"invalid ticket key: {candidate}", 1)
        typer.echo(candidate)
        return
    if json_out:
        typer.echo(json.dumps(info, indent=2))
        return
    for k, v in info.items():
        typer.echo(f"{k}: {v}")


# ---------- state ----------


def _run_jq(data: dict[str, Any], expr: str, extra_args: list[str] | None = None, *, raw: bool = False) -> str:
    jq_bin = shutil.which("jq")
    if not jq_bin:
        raise SlipwayError("jq is required for jq filter/update expressions", code=500)
    cmd = [jq_bin]
    if raw:
        cmd.append("-r")
    if extra_args:
        cmd.extend(extra_args)
    cmd.append(expr)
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
        _fail(f"invalid ticket key: {key}", 2)
    st = read_state(key)
    if st is None:
        _fail(f"slipway-state: no state for {key}", 1)
    if expr in ("", "."):
        typer.echo(json.dumps(st, indent=2))
        return
    if shutil.which("jq"):
        try:
            out = _run_jq(st, expr, raw=True)
            sys.stdout.write(out)
            return
        except SlipwayError as exc:
            _fail(f"slipway-state: {exc.message}", 1)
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
        _fail(f"invalid ticket key: {key}", 2)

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
        _fail(f"slipway-state: refused: {exc.message}", 3 if "timeout" in exc.message else 1)
    except ValueError as exc:
        _fail(f"slipway-state: refused: {exc}", 1)


@state_app.command("log")
def state_log(
    key: str = typer.Argument(..., help="Ticket key."),
    stage: str = typer.Argument(..., help="Stage name."),
    text: Annotated[list[str], typer.Argument(help="Log entry text.")] = ...,
) -> None:
    """Append `<UTC> <stage>: <text>` to ~/.slipway/<KEY>/log.md."""
    if not is_valid_key(key):
        _fail(f"invalid ticket key: {key}", 2)
    try:
        append_log(key, stage, " ".join(text))
    except SlipwayError as exc:
        _fail(exc.message, 1)


# ---------- lock ----------


@lock_app.command("acquire")
def lock_acquire(
    key: str = typer.Argument(..., help="Ticket key."),
    what: str | None = typer.Argument(None, help="Description of what holds the lock."),
) -> None:
    """Acquire or refresh the run lock for KEY."""
    if not is_valid_key(key):
        _fail(f"invalid ticket key: {key}", 2)
    try:
        info = run_lock.acquire(key, what=what)
        typer.echo(f"lock: {key} taken by {info['owner']}")
    except SlipwayError as exc:
        _fail(f"lock: {exc.message}", 1)


@lock_app.command("check")
def lock_check(key: str = typer.Argument(..., help="Ticket key.")) -> None:
    """Exit 0 if lock is yours, 1 if held by someone else, 3 if free/stale."""
    if not is_valid_key(key):
        _fail(f"invalid ticket key: {key}", 2)
    st = run_lock.check(key)
    if st == "mine":
        raise typer.Exit(0)
    if st == "free":
        raise typer.Exit(3)
    cur = run_lock.read(key) or {}
    _fail(
        f"lock: {key} is held by {cur.get('owner')} since {cur.get('startedAt')} ({cur.get('what')})",
        1,
    )


@lock_app.command("heartbeat")
def lock_heartbeat(key: str = typer.Argument(..., help="Ticket key.")) -> None:
    """Refresh lock heartbeat when owned by caller."""
    if not is_valid_key(key):
        _fail(f"invalid ticket key: {key}", 2)
    run_lock.heartbeat(key)


@lock_app.command("release")
def lock_release(key: str = typer.Argument(..., help="Ticket key.")) -> None:
    """Release the lock when owned by caller or stale."""
    if not is_valid_key(key):
        _fail(f"invalid ticket key: {key}", 2)
    if os.environ.get("SLIPWAY_LOCK_OWNER", "").startswith("ui:"):
        typer.echo("lock: Slipway releases the lock of its own runs")
        return
    if run_lock.release(key):
        typer.echo(f"lock: {key} released")
    else:
        cur = run_lock.read(key) or {}
        _fail(f"lock: {key} is held by {cur.get('owner')}, not released", 1)


@lock_app.command("status")
def lock_status(key: str = typer.Argument(..., help="Ticket key.")) -> None:
    """Print current lock status as JSON (or {} if unlocked)."""
    if not is_valid_key(key):
        _fail(f"invalid ticket key: {key}", 2)
    cur = run_lock.read(key)
    typer.echo(json.dumps(cur or {}))


@lock_app.command("takeover")
def lock_takeover(key: str = typer.Argument(..., help="Ticket key.")) -> None:
    """Force-remove a ticket's run lock (human override only)."""
    if not is_valid_key(key):
        _fail(f"invalid ticket key: {key}", 2)
    was = run_lock.take_over(key)
    typer.echo(json.dumps({"key": key, "was": was["owner"] if was else None}))


# ---------- rounds / gate-check / worktree ----------


@app.command("rounds")
def cmd_rounds(
    key: str = typer.Argument(..., help="Ticket key."),
    repo: str = typer.Argument(..., help="Repository name."),
    kind: str = typer.Argument(..., help="Round kind: review|fixReview|ci|conflict."),
    action: str = typer.Argument(..., help="check or take."),
) -> None:
    """Check or consume one fix round (exits 7 when round limit is reached)."""
    if kind not in ROUND_KINDS or action not in ("check", "take"):
        _fail("usage: slipway rounds <KEY> <repo> <review|fixReview|ci|conflict> <check|take>", 2)
    try:
        if action == "take":
            info = take_round(key, repo, kind)
            typer.echo(f"round {info['count']} of {info['allowed']}")
        else:
            info = check_round(key, repo, kind)
            typer.echo(f"round {info['count'] + 1} of {info['allowed']} available")
    except RoundLimitError as exc:
        _fail(exc.message, 7)
    except SlipwayError as exc:
        _fail(exc.message, 2)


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
        _fail(exc.message, 2 if exc.code == 400 else 1)


# ---------- run-agent / review ----------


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
        _fail(exc.message, exc.exit_code)
    except SlipwayError as exc:
        _fail(exc.message, 1)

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
        _fail(exc.message, exc.exit_code)
    except SlipwayError as exc:
        _fail(exc.message, 1)

    typer.echo(res["result_path"])
    if res["exit_code"] != 0:
        raise typer.Exit(res["exit_code"])


# ---------- verify / typecheck / risk-tier ----------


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
        _fail(exc.message, 2 if exc.code in (400, 403, 404) else 1)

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
        _fail("usage: slipway typecheck <type-check command...>", 2)
    try:
        res = run_typecheck(list(ctx.args))
    except SlipwayError as exc:
        _fail(exc.message, 2)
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
        _fail(exc.message, 2)
    if json_out:
        typer.echo(json.dumps(res, indent=2))
        return
    typer.echo(res["tier"])
    for reason in res["reasons"]:
        typer.echo(reason)


# ---------- pr-snapshot / pr-comments / review-threads / merge / metrics ----------


@app.command("pr-snapshot")
def cmd_pr_snapshot(
    repo: str = typer.Argument(..., help="Repository name."),
    key: str = typer.Argument(..., help="Real ticket key."),
    no_save: bool = typer.Option(False, "--no-save", help="Do not update the saved watch baseline."),
) -> None:
    """Snapshot PR status and print changed watch events as JSON."""
    try:
        res = pr_snapshot(repo, key, save=not no_save)
    except SlipwayError as exc:
        _fail(exc.message, 2 if exc.code == 400 else 1)
    typer.echo(json.dumps(res, indent=2))


@app.command("pr-comments")
def cmd_pr_comments(
    repo_dir: Annotated[Path, typer.Argument(help="Repository or worktree path.")],
    prs: Annotated[list[int], typer.Argument(help="One or more PR numbers.")],
) -> None:
    """List unanswered top-level reviewer comments on the given PRs as JSON."""
    try:
        res = list_pr_comments(repo_dir, prs)
    except SlipwayError as exc:
        _fail(exc.message, 2 if exc.code == 400 else 1)
    typer.echo(json.dumps(res, indent=2))


@review_threads_app.command("list")
def review_threads_list(
    repo_dir: Annotated[Path, typer.Argument(help="Repository or worktree path.")],
    prs: Annotated[list[int], typer.Argument(help="One or more PR numbers.")],
) -> None:
    """List unresolved PR review threads as JSON."""
    try:
        res = list_review_threads(repo_dir, prs)
    except SlipwayError as exc:
        _fail(exc.message, 1)
    typer.echo(json.dumps(res, indent=2))


@review_threads_app.command("reply")
def review_threads_reply(
    repo_dir: Annotated[Path, typer.Argument(help="Repository or worktree path.")],
    thread_id: Annotated[str, typer.Argument(help="GitHub GraphQL review thread ID.")],
    body_file: Annotated[Path, typer.Argument(help="File containing the reply markdown.")],
) -> None:
    """Post a reply to a PR review thread (never resolves the thread)."""
    if not body_file.is_file():
        _fail(f"review-threads: body file not found: {body_file}", 2)
    try:
        url = reply_review_thread(repo_dir, thread_id, body_file.read_text(encoding="utf-8"))
        typer.echo(url)
    except SlipwayError as exc:
        _fail(exc.message, 1)


@app.command("merge")
def cmd_merge(
    repo: str = typer.Argument(..., help="Configured repository name."),
    key: str = typer.Argument(..., help="Real ticket key."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Check preconditions without merging."),
    pr: int | None = typer.Option(None, "--pr", help="Explicit PR number override."),
) -> None:
    """Verify every merge precondition and squash-merge the merge-target PR."""
    try:
        res = merge_pr(repo, key, dry_run=dry_run, pr_number=pr)
    except SlipwayError as exc:
        _fail(exc.message, 2 if exc.code == 400 else 1)

    typer.echo(f"slipway-merge · {res['repo']} · {res['key']} · PR #{res['pr']} {res.get('url') or ''}")
    for chk in res.get("checks") or []:
        icon = "✅" if chk["ok"] else "❌"
        label = chk.get("message") or chk.get("label") or ""
        typer.echo(f"  {icon} {label}")
    for warn in res.get("warnings") or []:
        typer.echo(f"  ⚠️  {warn}")
    if not res.get("ok"):
        _fail("REFUSE: preconditions not met, nothing merged", 1)
    if dry_run:
        typer.echo(f"DRY-RUN: would run gh pr merge {res['pr']} --squash")
        return
    typer.echo(
        f"MERGED #{res['pr']} into {res['mergeTarget']}. "
        "Any deployment after it, and moving the ticket to Done, stay yours."
    )


@app.command("metrics")
def cmd_metrics(
    key: str = typer.Argument(..., help="Ticket key."),
    json_out: bool = typer.Option(False, "--json", help="Print computed metrics JSON to stdout."),
) -> None:
    """Compute and write ~/.slipway/<KEY>/metrics.json."""
    try:
        data = compute_metrics(key, write=True)
    except SlipwayError as exc:
        _fail(exc.message, 2 if exc.code == 400 else 1)
    if json_out:
        typer.echo(json.dumps(data, indent=2))
    else:
        typer.echo(str(metrics_path(key)))


if __name__ == "__main__":
    app()

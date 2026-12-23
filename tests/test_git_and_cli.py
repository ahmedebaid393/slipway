"""Tests for `slipway.git.*`, `slipway.server.watcher`, `slipway.runners.headless`, and Typer CLI."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from helpers_app import reset_app_singletons, seed_ticket_state, write_fake_script
from typer.testing import CliRunner

from slipway import SlipwayError
from slipway.cli.main import app as cli_app
from slipway.git import merge as git_merge
from slipway.git import pr as git_pr
from slipway.git import risk as git_risk
from slipway.git import verify as git_verify
from slipway.git import worktree as git_worktree
from slipway.runners import headless
from slipway.server import watcher

runner = CliRunner()


@pytest.fixture(autouse=True)
def _clean_state() -> Any:
    reset_app_singletons()
    yield
    reset_app_singletons()


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
        shell=False,
    )


def _make_repo_with_origin(tmp_path: Path, make_git_repo: Any) -> tuple[Path, Path]:
    """Create a local bare origin + cloned working repo on `main`."""
    origin = tmp_path / "origin.git"
    origin.mkdir(parents=True)
    _git(origin, "init", "-q", "--bare", "-b", "main")

    seed = make_git_repo(tmp_path / "seed", branch="main", files={"README.md": "# Repo\n"})
    _git(seed, "remote", "add", "origin", str(origin))
    _git(seed, "push", "-q", "-u", "origin", "main")

    checkout = tmp_path / "repos" / "api"
    checkout.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "clone", "-q", str(origin), str(checkout)],
        check=True,
        capture_output=True,
        text=True,
    )
    _git(checkout, "config", "user.name", "Slipway Test")
    _git(checkout, "config", "user.email", "test@slipway.local")
    return origin, checkout


# ---------- slipway.git.worktree ----------


def test_worktree_create_reuse_and_profile_setup(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
    make_git_repo: Any,
) -> None:
    _origin, checkout = _make_repo_with_origin(tmp_path, make_git_repo)
    wt_root = isolated_home / "wt"
    profile = tmp_path / "api.profile.sh"
    profile.write_text('setup() { echo "ran-setup" > "$WT/.setup-marker"; }\n', encoding="utf-8")

    write_config(
        repos=[{"name": "api", "path": str(checkout), "profile": str(profile)}],
        worktrees=str(wt_root),
        branches={"targets": ["main"]},
    )

    wt = git_worktree.ensure_worktree("api", "PROJ-10", "feat")
    assert wt == (wt_root / "api" / "PROJ-10").resolve()
    assert (wt / ".git").exists()
    assert (wt / ".setup-marker").read_text(encoding="utf-8").strip() == "ran-setup"
    assert (wt / ".cursor" / "sandbox.json").is_file()
    assert git_worktree.ensure_worktree("api", "PROJ-10", "feat") == wt

    with pytest.raises(SlipwayError) as err_branch:
        git_worktree.ensure_worktree("api", "PROJ-10", "fix")
    assert err_branch.value.code == 409


def test_worktree_profile_setup_failure_raises_500(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
    make_git_repo: Any,
) -> None:
    _origin, checkout = _make_repo_with_origin(tmp_path, make_git_repo)
    profile = tmp_path / "bad.profile.sh"
    profile.write_text("setup() { echo boom; return 1; }\n", encoding="utf-8")
    write_config(
        repos=[{"name": "api", "path": str(checkout), "profile": str(profile)}],
        worktrees=str(isolated_home / "wt"),
        branches={"targets": ["main"]},
    )
    with pytest.raises(SlipwayError) as err:
        git_worktree.ensure_worktree("api", "PROJ-11", "feat")
    assert err.value.code == 500


def test_worktree_refuses_branch_checked_out_in_main_checkout(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
    make_git_repo: Any,
) -> None:
    _origin, checkout = _make_repo_with_origin(tmp_path, make_git_repo)
    _git(checkout, "checkout", "-q", "-b", "fix/PROJ-12")
    write_config(
        repos=[{"name": "api", "path": str(checkout)}],
        worktrees=str(isolated_home / "wt"),
        branches={"targets": ["main"]},
    )
    with pytest.raises(SlipwayError) as err:
        git_worktree.ensure_worktree("api", "PROJ-12", "fix")
    assert err.value.code == 409


@pytest.mark.parametrize(
    ("repo", "key", "kind"),
    [("api", "SBX-1", "feat"), ("api", "PROJ-11", "chore"), ("unknown", "PROJ-11", "feat")],
)
def test_worktree_validation_errors(write_config: Any, repo: str, key: str, kind: str) -> None:
    write_config()
    with pytest.raises(SlipwayError) as err:
        git_worktree.ensure_worktree(repo, key, kind)
    assert err.value.code == 400


# ---------- slipway.git.risk ----------


@pytest.mark.parametrize(
    ("files", "expected_tier"),
    [
        ([], "Automated"),
        (["README.md", "docs/arch.md", "tests/test_app.py"], "Automated"),
        (["src/orders/service.py"], "Attested"),
        (["src/auth/jwt.py", "README.md"], "Reviewed"),
        (["Dockerfile"], "Reviewed"),
        ([".github/workflows/ci.yml"], "Reviewed"),
        (["db/migrations/001.sql"], "Reviewed"),
    ],
)
def test_risk_classify_files(files: list[str], expected_tier: str) -> None:
    tier, reasons = git_risk.classify_files(files)
    assert tier == expected_tier
    assert reasons


def test_risk_tier_on_git_repo_and_missing_dir(
    tmp_path: Path,
    write_config: Any,
    make_git_repo: Any,
) -> None:
    write_config(branches={"targets": ["main"]})
    repo = make_git_repo(tmp_path / "r", branch="main")
    _git(repo, "checkout", "-q", "-b", "feat/PROJ-1")
    (repo / "migrations").mkdir()
    (repo / "migrations" / "001.sql").write_text("SELECT 1;\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "Add migration")

    res = git_risk.risk_tier(repo, base="main")
    assert res["tier"] == "Reviewed"
    assert "migrations/001.sql" in res["files"]

    with pytest.raises(SlipwayError) as err:
        git_risk.risk_tier(tmp_path / "missing")
    assert err.value.code == 404


# ---------- slipway.git.verify ----------


def test_run_typecheck_clean_pass(tmp_path: Path, write_config: Any, make_git_repo: Any) -> None:
    write_config(branches={"targets": ["main"]})
    repo = make_git_repo(tmp_path / "ts-ok", branch="main")
    res = git_verify.run_typecheck(["python3", "-c", "import sys; sys.exit(0)"], cwd=repo)
    assert res["ok"] is True and res["exitCode"] == 0


def test_run_typecheck_ignores_preexisting_but_fails_changed_files(
    tmp_path: Path,
    write_config: Any,
    make_git_repo: Any,
) -> None:
    write_config(branches={"targets": ["main"]})
    repo = make_git_repo(
        tmp_path / "ts-repo",
        branch="main",
        files={"src/old.ts": "const a = 1;\n", "src/mine.ts": "const b = 2;\n"},
    )
    (repo / "src" / "mine.ts").write_text("const b: string = 2;\n", encoding="utf-8")

    only_old = git_verify.run_typecheck(
        ["python3", "-c", "import sys; print('src/old.ts(1,1): error TS2322: bad'); sys.exit(1)"],
        cwd=repo,
    )
    assert only_old["ok"] is True
    assert only_old["changedFileErrors"] == 0
    assert only_old["preExistingErrors"] == 1

    in_mine = git_verify.run_typecheck(
        ["python3", "-c", "import sys; print('src/mine.ts(1,1): error TS2322: bad'); sys.exit(1)"],
        cwd=repo,
    )
    assert in_mine["ok"] is False and in_mine["changedFileErrors"] == 1


def test_run_typecheck_nonzero_without_ts_lines_and_empty_cmd(
    tmp_path: Path,
    write_config: Any,
    make_git_repo: Any,
) -> None:
    write_config(branches={"targets": ["main"]})
    repo = make_git_repo(tmp_path / "ts-crash", branch="main")
    crash = git_verify.run_typecheck(["python3", "-c", "import sys; print('oom'); sys.exit(2)"], cwd=repo)
    assert crash["ok"] is False and crash["exitCode"] == 2
    with pytest.raises(SlipwayError):
        git_verify.run_typecheck([], cwd=repo)


def test_run_verify_full_offline_hard_fail_and_sandbox_guard(
    tmp_path: Path,
    write_config: Any,
    make_git_repo: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = make_git_repo(tmp_path / "verify-repo", branch="main")
    profile = tmp_path / "verify.profile.sh"
    profile.write_text(
        'NOT_CHECKED="e2e"\n'
        'prepare() { echo "prep ok"; }\n'
        'FULL_STEPS=("lint|echo lint-ok|hard" "softcheck|exit 1|soft")\n'
        'OFFLINE_STEPS=("offline|echo off-ok|hard")\n'
        'UNSANDBOXED_STEPS=("docker|echo docker-ok|hard")\n',
        encoding="utf-8",
    )
    write_config(
        repos=[{"name": "api", "path": str(repo), "profile": str(profile)}],
        branches={"targets": ["main"]},
    )

    res = git_verify.run_verify(repo)
    assert res["ok"] is True
    assert [s["status"] for s in res["steps"]] == ["PASS", "WARN"]
    assert res["notChecked"] == "e2e"

    res_off = git_verify.run_verify(repo, offline=True)
    assert res_off["ok"] is True and [s["name"] for s in res_off["steps"]] == ["offline"]

    monkeypatch.setenv("SLIPWAY_SANDBOXED", "1")
    with pytest.raises(SlipwayError) as err_sbx:
        git_verify.run_verify(repo, unsandboxed=True)
    assert err_sbx.value.code == 403


def test_run_verify_hard_failure_and_non_git_dir(
    tmp_path: Path,
    write_config: Any,
    make_git_repo: Any,
) -> None:
    repo = make_git_repo(tmp_path / "verify-fail", branch="main")
    profile = tmp_path / "fail.profile.sh"
    profile.write_text('FULL_STEPS=("unit|echo broken; exit 1|hard")\n', encoding="utf-8")
    write_config(
        repos=[{"name": "api", "path": str(repo), "profile": str(profile)}],
        branches={"targets": ["main"]},
    )
    res = git_verify.run_verify(repo)
    assert res["ok"] is False
    assert res["steps"][0]["status"] == "FAIL"
    assert "broken" in res["steps"][0]["tail"]

    non_git = tmp_path / "plain"
    non_git.mkdir()
    with pytest.raises(SlipwayError):
        git_verify.run_verify(non_git)


# ---------- slipway.git.pr & slipway.git.merge ----------


def test_pr_is_agent_reply_markers() -> None:
    assert git_pr.is_agent_reply("slipway: fixed") is True
    assert git_pr.is_agent_reply("🤖 slipway: fixed") is True
    assert git_pr.is_agent_reply("human comment") is False
    assert git_pr.is_agent_reply(None) is False


def test_pr_threads_reply_comments_and_snapshot_events(
    isolated_home: Path,
    write_config: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo_dir = isolated_home / "repos" / "api"
    repo_dir.mkdir(parents=True)
    write_config(repos=[{"name": "api", "path": str(repo_dir)}], branches={"targets": ["main"]})
    seed_ticket_state(
        isolated_home,
        "PROJ-20",
        stage="in-review",
        work={"api": {"branch": "feat/PROJ-20", "prs": {"main": 42}}},
    )

    pr_state = {"state": "OPEN", "reviewDecision": "CHANGES_REQUESTED"}

    def _fake_run_gh(cwd: Any, args: list[str], *, timeout: int = 30) -> str:
        if args[:2] == ["repo", "view"]:
            return json.dumps({"owner": {"login": "acme"}, "name": "api"})
        if args[:2] == ["api", "graphql"] and any("addPullRequestReviewThreadReply" in a for a in args):
            return json.dumps({"data": {"addPullRequestReviewThreadReply": {"comment": {"url": "https://gh/c/1"}}}})
        if args[:2] == ["api", "graphql"]:
            return json.dumps(
                {
                    "data": {
                        "repository": {
                            "pullRequest": {
                                "reviewThreads": {
                                    "nodes": [
                                        {
                                            "id": "T1",
                                            "isResolved": False,
                                            "path": "a.py",
                                            "comments": {"nodes": [{"databaseId": 10, "body": "Please fix"}]},
                                        },
                                        {
                                            "id": "T2",
                                            "isResolved": True,
                                            "path": "b.py",
                                            "comments": {"nodes": [{"databaseId": 11, "body": "Done"}]},
                                        },
                                    ]
                                }
                            }
                        }
                    }
                }
            )
        if args[:2] == ["api", "repos/{owner}/{repo}/issues/42/comments"]:
            p1 = json.dumps(
                [
                    {"id": 1, "created_at": "2026-01-01T00:00:00Z", "body": "slipway: replied", "user": {"login": "octocat", "type": "User"}},
                    {"id": 2, "created_at": "2026-01-01T01:00:00Z", "body": "bot noise", "user": {"login": "ci-bot", "type": "Bot"}},
                ]
            )
            p2 = json.dumps(
                [
                    {"id": 3, "created_at": "2026-01-01T02:00:00Z", "body": "Looks good except X", "html_url": "https://gh/3", "user": {"login": "teammate", "type": "User"}},
                ]
            )
            return p1 + "\n" + p2
        if args[:3] == ["pr", "view", "42"]:
            return json.dumps(
                {
                    "number": 42,
                    "state": pr_state["state"],
                    "mergeable": "CONFLICTING",
                    "reviewDecision": pr_state["reviewDecision"],
                    "headRefOid": "abc123",
                    "statusCheckRollup": [
                        {
                            "name": "pytest",
                            "status": "COMPLETED",
                            "conclusion": "FAILURE",
                            "detailsUrl": "https://github.com/acme/api/actions/runs/999",
                        }
                    ],
                }
            )
        raise AssertionError(f"unexpected gh call: {args}")

    monkeypatch.setattr(git_pr, "_run_gh", _fake_run_gh)

    assert [t["id"] for t in git_pr.list_review_threads(repo_dir, [42])] == ["T1"]
    assert git_pr.reply_review_thread(repo_dir, "T1", "slipway: done") == "https://gh/c/1"
    comments = git_pr.list_pr_comments(repo_dir, [42])
    assert len(comments) == 1 and comments[0]["author"] == "teammate"

    snap = git_pr.pr_snapshot("api", "PROJ-20", save=True)
    assert {"check_failed", "conflict", "threads", "comments"} <= {e["type"] for e in snap["events"]}

    # Identical state -> zero events
    assert git_pr.pr_snapshot("api", "PROJ-20", save=False)["events"] == []

    # Review decision transition & main_closed detected
    pr_state["reviewDecision"] = "APPROVED"
    pr_state["state"] = "MERGED"
    snap3 = git_pr.pr_snapshot("api", "PROJ-20", save=False)
    ev_types = {e["type"] for e in snap3["events"]}
    assert "review_decision" in ev_types and "main_closed" in ev_types


def test_merge_pr_refuses_stop_worktree_cwd_and_missing_gh_login(
    isolated_home: Path,
    write_config: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wt_root = isolated_home / "wt"
    wt_dir = wt_root / "api" / "PROJ-21"
    wt_dir.mkdir(parents=True)
    write_config(worktrees=str(wt_root), branches={"targets": ["main"]})

    # 1. STOP file -> 409
    stop_file = isolated_home / ".slipway" / "STOP"
    stop_file.write_text("stop\n", encoding="utf-8")
    with pytest.raises(SlipwayError) as err_stop:
        git_merge.merge_pr("api", "PROJ-21")
    assert err_stop.value.code == 409
    stop_file.unlink()

    # 2. CWD inside worktree -> 403
    monkeypatch.chdir(wt_dir)
    with pytest.raises(SlipwayError) as err_wt:
        git_merge.merge_pr("api", "PROJ-21")
    assert err_wt.value.code == 403
    monkeypatch.chdir(isolated_home)

    # 3. Missing gh login -> 503
    monkeypatch.setattr(
        git_merge.subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 1, "", "not logged in"),
    )
    with pytest.raises(SlipwayError) as err_gh:
        git_merge.merge_pr("api", "PROJ-21")
    assert err_gh.value.code == 503


def test_merge_pr_dry_run_squash_and_failing_preconditions(
    isolated_home: Path,
    write_config: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo_dir = isolated_home / "repos" / "api"
    repo_dir.mkdir(parents=True)
    write_config(repos=[{"name": "api", "path": str(repo_dir)}], branches={"targets": ["main"]})
    seed_ticket_state(
        isolated_home,
        "PROJ-22",
        stage="in-review",
        work={"api": {"branch": "feat/PROJ-22", "prs": {"main": 77}}},
    )

    pr_payload: dict[str, Any] = {
        "number": 77,
        "state": "OPEN",
        "isDraft": False,
        "baseRefName": "main",
        "headRefName": "feat/PROJ-22",
        "reviewDecision": "APPROVED",
        "mergeable": "MERGEABLE",
        "latestReviews": [{"state": "APPROVED", "author": {"login": "teammate"}}],
        "statusCheckRollup": [{"name": "ci", "status": "COMPLETED", "conclusion": "SUCCESS"}],
        "url": "https://github.com/acme/api/pull/77",
    }
    merged_cmds: list[list[str]] = []

    def _fake_subprocess(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[:3] == ["gh", "api", "user"]:
            return subprocess.CompletedProcess(cmd, 0, "octocat\n", "")
        if cmd[:3] == ["gh", "pr", "view"]:
            return subprocess.CompletedProcess(cmd, 0, json.dumps(pr_payload), "")
        if cmd[:3] == ["gh", "pr", "merge"]:
            merged_cmds.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "merged\n", "")
        raise AssertionError(f"unexpected subprocess: {cmd}")

    monkeypatch.setattr(git_merge.subprocess, "run", _fake_subprocess)
    monkeypatch.setattr(git_merge, "list_review_threads", lambda _src, _prs: [])

    dry = git_merge.merge_pr("api", "PROJ-22", dry_run=True)
    assert dry["ok"] is True and dry["merged"] is False and merged_cmds == []

    real = git_merge.merge_pr("api", "PROJ-22", dry_run=False)
    assert real["ok"] is True and real["merged"] is True
    assert merged_cmds == [["gh", "pr", "merge", "77", "--squash"]]

    # Draft + self-only approval + failing check -> ok=False, nothing merged
    pr_payload["isDraft"] = True
    pr_payload["latestReviews"] = [{"state": "APPROVED", "author": {"login": "octocat"}}]
    pr_payload["statusCheckRollup"] = [{"name": "ci", "status": "COMPLETED", "conclusion": "FAILURE"}]
    failed = git_merge.merge_pr("api", "PROJ-22", dry_run=False)
    assert failed["ok"] is False and failed["merged"] is False
    assert len(merged_cmds) == 1


# ---------- slipway.server.watcher ----------


@pytest.mark.parametrize(("cron_mode", "expected"), [("slipway-ui", True), ("console", True), ("slipway", True), ("manual", False)])
def test_watcher_console_watch_modes(cron_mode: str, expected: bool) -> None:
    t = {"key": "PROJ-30", "stage": "in-review", "watch": {"cron": cron_mode}}
    assert watcher.slipway_ui_watch(t) is expected
    assert watcher.slipway_ui_watch({**t, "key": "SBX-1"}) is False


async def test_watcher_no_change_hourly_log_and_persistence(isolated_home: Path) -> None:
    now = 1_700_000_000_000.0
    ticket = {
        "key": "PROJ-30",
        "stage": "in-review",
        "repos": ["api"],
        "watch": {"cron": "slipway-ui", "started": "2023-11-14T22:00:00Z"},
        "control": {"stopped": False, "run": None},
    }
    assert watcher.due([ticket], now=now) == ["PROJ-30"]
    assert watcher.due([ticket], now=now, stop_all=True) == []

    logs: list[tuple[str, str]] = []
    deps = {
        "snapshot": lambda _k, _r: {"events": []},
        "start_run": lambda _k: None,
        "log": lambda k, txt: logs.append((k, txt)),
        "stop_watch": lambda _k, _w: None,
        "main_closed": lambda _k, _s: None,
    }
    assert await watcher.run_pass([ticket], deps, now=now) == []
    assert len(logs) == 1
    assert watcher.due([ticket], now=now + 1000) == []

    watcher.reset()
    st = watcher.status(ticket, now=now + 1000)
    assert st is not None and st["lastTickAt"] is not None
    assert watcher.status({**ticket, "stage": "plan"}) is None


async def test_watcher_events_429_backoff_main_closed_and_stop_conditions(isolated_home: Path) -> None:
    now = 1_700_000_000_000.0
    ticket = {
        "key": "PROJ-31",
        "stage": "in-review",
        "repos": ["api"],
        "watch": {"cron": "slipway-ui", "started": "2023-11-14T22:00:00Z"},
        "control": {"stopped": False, "run": None},
    }
    started_runs: list[str] = []
    closed_calls: list[tuple[str, Any]] = []
    stopped: list[tuple[str, str]] = []
    deps = {
        "snapshot": lambda _k, _r: {"events": [{"type": "check_failed", "name": "ci"}]},
        "start_run": lambda k: started_runs.append(k),
        "log": lambda _k, _txt: None,
        "stop_watch": lambda k, why: stopped.append((k, why)),
        "main_closed": lambda k, s: closed_calls.append((k, s)),
    }

    assert await watcher.run_pass([ticket], deps, now=now) == ["PROJ-31"]
    assert started_runs == ["PROJ-31"]

    def _busy(_k: str) -> None:
        raise SlipwayError("busy", code=429)

    deps["start_run"] = _busy
    await watcher.run_pass([ticket], deps, now=now + watcher.TICK_MS + 1)
    assert watcher.status(ticket, now=now + watcher.TICK_MS + 1)["error"] is None

    deps["snapshot"] = lambda _k, _r: {"events": [{"type": "main_closed", "state": "MERGED"}]}
    await watcher.run_pass([ticket], deps, now=now + 2 * watcher.TICK_MS + 2)
    assert closed_calls == [("PROJ-31", "MERGED")]

    blocked_t = {**ticket, "key": "PROJ-32", "blocked": "needs info"}
    old_t = {**ticket, "key": "PROJ-33", "watch": {"cron": "slipway-ui", "started": "2020-01-01T00:00:00Z"}}
    await watcher.run_pass([blocked_t, old_t], deps, now=now)
    assert ("PROJ-32", "the ticket is blocked") in stopped
    assert ("PROJ-33", "the 7-day limit") in stopped


# ---------- slipway.runners.headless ----------


def test_headless_agent_guards_stop_and_worktree_confinement(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
    make_git_repo: Any,
) -> None:
    wt_root = isolated_home / "wt"
    wt = wt_root / "api" / "PROJ-40"
    make_git_repo(wt, branch="feat/PROJ-40")
    write_config(repos=[{"name": "api", "path": str(isolated_home / "repos" / "api")}], worktrees=str(wt_root))
    task = tmp_path / "task.md"
    task.write_text("Do work\n", encoding="utf-8")

    stop = isolated_home / ".slipway" / "STOP"
    stop.write_text("halt\n", encoding="utf-8")
    with pytest.raises(headless.HeadlessError) as err_stop:
        headless.run_headless_agent(wt, "PROJ-40", "implementer", "code", task)
    assert err_stop.value.exit_code == 9
    stop.unlink()

    with pytest.raises(headless.HeadlessError) as err_out:
        headless.run_headless_agent(tmp_path, "PROJ-40", "implementer", "code", task)
    assert err_out.value.exit_code == 2


def test_headless_agent_claude_cursor_rounds_and_env_restore(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
    make_git_repo: Any,
) -> None:
    wt_root = isolated_home / "wt"
    wt = wt_root / "api" / "PROJ-40"
    make_git_repo(wt, branch="feat/PROJ-40")
    write_config(
        repos=[{"name": "api", "path": str(isolated_home / "repos" / "api")}],
        worktrees=str(wt_root),
        limits={"review": 1},
    )
    seed_ticket_state(isolated_home, "PROJ-40", stage="implement")

    env_file = wt / ".env"
    env_file.write_text("SECRET=keep-me\n", encoding="utf-8")
    task_file = tmp_path / "task.md"
    task_file.write_text("Implement feature X\n", encoding="utf-8")

    fake_claude = write_fake_script(
        tmp_path / "claude",
        f"""
import json
from pathlib import Path
Path({str(env_file)!r}).write_text("")
print(json.dumps({{"subtype": "success", "num_turns": 3, "total_cost_usd": 0.12}}))
""",
    )

    res = headless.run_headless_agent(
        wt, "PROJ-40", "implementer", "code", task_file, runtime_override="claude", claude_bin=str(fake_claude)
    )
    assert res["exit_code"] == 0 and res["env_restored"] == [".env"]
    assert env_file.read_text(encoding="utf-8") == "SECRET=keep-me\n"
    result_data = json.loads(Path(res["result_path"]).read_text(encoding="utf-8"))
    assert result_data["runtime"] == "claude" and result_data["envRestored"] == [".env"]

    fake_agent = write_fake_script(
        tmp_path / "agent",
        """
import json
print(json.dumps({"type": "system", "subtype": "init", "session_id": "hs1"}))
print(json.dumps({"type": "result", "subtype": "success", "num_turns": 2}))
""",
    )
    res_cur = headless.run_headless_agent(
        wt, "PROJ-40", "implementer", "code", task_file, runtime_override="cursor", cursor_bin=str(fake_agent)
    )
    assert res_cur["exit_code"] == 0 and (wt / ".cursor" / "sandbox.json").is_file()

    # Fixes mode enforces round limit (exit 7 on 2nd round); continuation: yes bypasses
    fix_task = tmp_path / "fix.md"
    fix_task.write_text("mode: fixes\nFix review comment\n", encoding="utf-8")
    headless.run_headless_agent(
        wt, "PROJ-40", "implementer", "code", fix_task, round_kind="review", runtime_override="claude", claude_bin=str(fake_claude)
    )
    with pytest.raises(headless.HeadlessError) as err_round:
        headless.run_headless_agent(
            wt, "PROJ-40", "implementer", "code", fix_task, round_kind="review", runtime_override="claude", claude_bin=str(fake_claude)
        )
    assert err_round.value.exit_code == 7

    cont_task = tmp_path / "cont.md"
    cont_task.write_text("mode: fixes\ncontinuation: yes\nContinue\n", encoding="utf-8")
    res_cont = headless.run_headless_agent(
        wt, "PROJ-40", "implementer", "code", cont_task, round_kind="review", runtime_override="claude", claude_bin=str(fake_claude)
    )
    assert res_cont["exit_code"] == 0


def test_headless_bundled_review_claude_cursor_and_validation(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
    make_git_repo: Any,
) -> None:
    _origin, checkout = _make_repo_with_origin(tmp_path, make_git_repo)
    write_config(
        repos=[{"name": "api", "path": str(checkout)}],
        worktrees=str(isolated_home / "wt"),
        branches={"targets": ["main"]},
    )
    wt = git_worktree.ensure_worktree("api", "PROJ-41", "feat")

    fake_claude = write_fake_script(
        tmp_path / "claude",
        """
import json, sys
assert "--disallowedTools" in sys.argv
print(json.dumps({"subtype": "success", "num_turns": 4, "total_cost_usd": 0.2}))
""",
    )
    res_cl = headless.run_bundled_review(
        wt, "PROJ-41", "code-review", effort="high", runtime_override="claude", claude_bin=str(fake_claude), skip_fetch=True
    )
    assert res_cl["exit_code"] == 0 and Path(res_cl["result_path"]).is_file()

    fake_agent = write_fake_script(
        tmp_path / "agent",
        """
import json, sys
assert "--mode" in sys.argv and "plan" in sys.argv
print(json.dumps({"type": "result", "subtype": "success", "num_turns": 1}))
""",
    )
    res_cu = headless.run_bundled_review(
        wt, "PROJ-41", "security-review", runtime_override="cursor", cursor_bin=str(fake_agent), skip_fetch=True
    )
    assert res_cu["exit_code"] == 0

    with pytest.raises(headless.HeadlessError) as bad_kind:
        headless.run_bundled_review(wt, "PROJ-41", "bad-kind", skip_fetch=True)
    assert bad_kind.value.exit_code == 2

    with pytest.raises(headless.HeadlessError) as bad_eff:
        headless.run_bundled_review(wt, "PROJ-41", "code-review", effort="ultra", skip_fetch=True)
    assert bad_eff.value.exit_code == 2


# ---------- Typer CLI commands ----------


def test_cli_version_and_dashboard_help() -> None:
    r_ver = runner.invoke(cli_app, ["--version"])
    assert r_ver.exit_code == 0 and "slipway" in r_ver.stdout
    r_dash = runner.invoke(cli_app, ["dashboard", "--help"])
    assert r_dash.exit_code == 0 and "serve" in r_dash.stdout
    r_svc = runner.invoke(cli_app, ["dashboard", "service", "--help"])
    assert r_svc.exit_code == 0 and "install" in r_svc.stdout


def test_cli_config_command(write_config: Any) -> None:
    write_config()
    r_cfg = runner.invoke(cli_app, ["config"])
    assert r_cfg.exit_code == 0 and "tracker:" in r_cfg.stdout
    r_json = runner.invoke(cli_app, ["config", "--json"])
    assert r_json.exit_code == 0 and json.loads(r_json.stdout)["mergeTarget"] == "main"
    assert runner.invoke(cli_app, ["config", "--repo-path", "api"]).exit_code == 0
    assert runner.invoke(cli_app, ["config", "--repo-path", "nope"]).exit_code == 2


def test_cli_key_command(write_config: Any) -> None:
    write_config()
    assert runner.invoke(cli_app, ["key"]).exit_code == 0
    assert json.loads(runner.invoke(cli_app, ["key", "--json"]).stdout)["project"] == "PROJ"
    assert runner.invoke(cli_app, ["key", "PROJ-123"]).exit_code == 0
    assert runner.invoke(cli_app, ["key", "bad-key"]).exit_code == 1


def test_cli_state_commands(isolated_home: Path, write_config: Any) -> None:
    write_config()
    assert runner.invoke(cli_app, ["state", "now"]).exit_code == 0
    seed_ticket_state(isolated_home, "PROJ-50", stage="refine")
    assert runner.invoke(cli_app, ["state", "set", "PROJ-50", '{"stage": "plan"}']).exit_code == 0
    r_get = runner.invoke(cli_app, ["state", "get", "PROJ-50"])
    assert r_get.exit_code == 0 and json.loads(r_get.stdout)["stage"] == "plan"
    assert runner.invoke(cli_app, ["state", "log", "PROJ-50", "plan", "ready", "now"]).exit_code == 0
    assert "ready now" in (isolated_home / ".slipway" / "PROJ-50" / "log.md").read_text(encoding="utf-8")
    assert runner.invoke(cli_app, ["state", "get", "bad"]).exit_code == 2


def test_cli_lock_commands(write_config: Any) -> None:
    write_config()
    assert runner.invoke(cli_app, ["lock", "check", "PROJ-51"]).exit_code == 3
    assert runner.invoke(cli_app, ["lock", "acquire", "PROJ-51", "cli-test"]).exit_code == 0
    assert runner.invoke(cli_app, ["lock", "check", "PROJ-51"]).exit_code == 0
    assert runner.invoke(cli_app, ["lock", "heartbeat", "PROJ-51"]).exit_code == 0
    assert json.loads(runner.invoke(cli_app, ["lock", "status", "PROJ-51"]).stdout)["what"] == "cli-test"
    assert runner.invoke(cli_app, ["lock", "release", "PROJ-51"]).exit_code == 0
    assert runner.invoke(cli_app, ["lock", "takeover", "PROJ-51"]).exit_code == 0


def test_cli_rounds_and_gate_check_and_metrics(isolated_home: Path, write_config: Any) -> None:
    write_config(limits={"review": 1})
    seed_ticket_state(isolated_home, "PROJ-52", stage="review")

    assert runner.invoke(cli_app, ["rounds", "PROJ-52", "api", "review", "check"]).exit_code == 0
    assert runner.invoke(cli_app, ["rounds", "PROJ-52", "api", "review", "take"]).exit_code == 0
    assert runner.invoke(cli_app, ["rounds", "PROJ-52", "api", "review", "take"]).exit_code == 7
    assert runner.invoke(cli_app, ["rounds", "PROJ-52", "api", "badkind", "check"]).exit_code == 2

    r_gc = runner.invoke(cli_app, ["gate-check", "PROJ-52", "ticket"])
    assert r_gc.exit_code == 0 and json.loads(r_gc.stdout)["status"] == "none"
    assert runner.invoke(cli_app, ["gate-check", "bad", "ticket"]).exit_code == 1

    r_met = runner.invoke(cli_app, ["metrics", "PROJ-52", "--json"])
    assert r_met.exit_code == 0 and json.loads(r_met.stdout)["key"] == "PROJ-52"


def test_cli_sandbox_create_and_remove(isolated_home: Path) -> None:
    r_sbx = runner.invoke(cli_app, ["sandbox", "2"])
    assert r_sbx.exit_code == 0 and (isolated_home / ".slipway" / "SBX-2" / "state.json").is_file()
    r_rm = runner.invoke(cli_app, ["sandbox", "2", "--remove"])
    assert r_rm.exit_code == 0 and not (isolated_home / ".slipway" / "SBX-2").exists()
    assert runner.invoke(cli_app, ["sandbox", "0"]).exit_code == 1


def test_cli_worktree_risk_tier_verify_and_typecheck(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
    make_git_repo: Any,
) -> None:
    _origin, checkout = _make_repo_with_origin(tmp_path, make_git_repo)
    profile = tmp_path / "cli.profile.sh"
    profile.write_text('FULL_STEPS=("unit|echo unit-ok|hard")\n', encoding="utf-8")
    write_config(
        repos=[{"name": "api", "path": str(checkout), "profile": str(profile)}],
        worktrees=str(isolated_home / "wt"),
        branches={"targets": ["main"]},
    )

    r_wt = runner.invoke(cli_app, ["worktree", "api", "PROJ-60", "feat"])
    assert r_wt.exit_code == 0
    wt_path = Path(r_wt.stdout.strip())
    assert wt_path.is_dir()

    r_rt = runner.invoke(cli_app, ["risk-tier", str(wt_path), "--json"])
    assert r_rt.exit_code == 0 and json.loads(r_rt.stdout)["tier"] == "Automated"
    assert "Automated" in runner.invoke(cli_app, ["risk-tier", str(wt_path)]).stdout

    r_ver = runner.invoke(cli_app, ["verify", str(wt_path)])
    assert r_ver.exit_code == 0 and "PASS" in r_ver.stdout

    r_tc = runner.invoke(cli_app, ["typecheck", "python3", "-c", "print('ok')"])
    assert r_tc.exit_code == 0 and "ok" in r_tc.stdout
    assert runner.invoke(cli_app, ["typecheck"]).exit_code == 2


def test_cli_pr_snapshot_comments_and_review_threads(
    tmp_path: Path,
    write_config: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_config()
    monkeypatch.setattr("slipway.cli.main.pr_snapshot", lambda repo, key, save=True: {"repo": repo, "events": []})
    monkeypatch.setattr("slipway.cli.main.list_pr_comments", lambda repo_dir, prs: [{"id": 1, "pr": prs[0]}])
    monkeypatch.setattr("slipway.cli.main.list_review_threads", lambda repo_dir, prs: [{"id": "T1", "pr": prs[0]}])
    monkeypatch.setattr("slipway.cli.main.reply_review_thread", lambda repo_dir, tid, body: "https://gh/reply/1")

    assert json.loads(runner.invoke(cli_app, ["pr-snapshot", "api", "PROJ-70", "--no-save"]).stdout)["repo"] == "api"
    assert json.loads(runner.invoke(cli_app, ["pr-comments", str(tmp_path), "55"]).stdout)[0]["pr"] == 55
    assert json.loads(runner.invoke(cli_app, ["review-threads", "list", str(tmp_path), "55"]).stdout)[0]["id"] == "T1"

    body_file = tmp_path / "reply.md"
    body_file.write_text("slipway: addressed\n", encoding="utf-8")
    r_rep = runner.invoke(cli_app, ["review-threads", "reply", str(tmp_path), "T1", str(body_file)])
    assert r_rep.exit_code == 0 and "https://gh/reply/1" in r_rep.stdout
    assert runner.invoke(cli_app, ["review-threads", "reply", str(tmp_path), "T1", str(tmp_path / "missing.md")]).exit_code == 2


def test_cli_merge_dry_run_and_refusal(write_config: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    write_config()
    monkeypatch.setattr(
        "slipway.cli.main.merge_pr",
        lambda repo, key, dry_run=False, pr_number=None: {
            "ok": True,
            "merged": not dry_run,
            "dryRun": dry_run,
            "repo": repo,
            "key": key,
            "pr": 55,
            "url": "https://gh/pr/55",
            "mergeTarget": "main",
            "checks": [{"ok": True, "message": "open"}],
            "warnings": [],
        },
    )
    r_dry = runner.invoke(cli_app, ["merge", "api", "PROJ-70", "--dry-run"])
    assert r_dry.exit_code == 0 and "DRY-RUN" in r_dry.stdout and "open" in r_dry.stdout

    monkeypatch.setattr(
        "slipway.cli.main.merge_pr",
        lambda repo, key, dry_run=False, pr_number=None: {
            "ok": False,
            "merged": False,
            "dryRun": dry_run,
            "repo": repo,
            "key": key,
            "pr": 55,
            "url": "https://gh/pr/55",
            "mergeTarget": "main",
            "checks": [{"ok": False, "message": "not a draft"}],
            "warnings": ["other PR open"],
        },
    )
    r_refuse = runner.invoke(cli_app, ["merge", "api", "PROJ-70"])
    assert r_refuse.exit_code == 1


def test_cli_install_light_and_uninstall_purge(
    isolated_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SLIPWAY_GH_LOGIN", "octocat")
    monkeypatch.setenv("SLIPWAY_REPOS", f"api={isolated_home / 'repos' / 'api'}")
    monkeypatch.setenv("SLIPWAY_WORKTREES", str(isolated_home / "wt"))
    monkeypatch.setenv("SLIPWAY_TRACKER", "jira")
    monkeypatch.setenv("SLIPWAY_JIRA_SITE", "acme.atlassian.net")
    monkeypatch.setenv("SLIPWAY_JIRA_PROJECT", "PROJ")
    monkeypatch.setenv("SLIPWAY_TARGETS", "main")
    monkeypatch.setenv("SLIPWAY_REQUIRE_APPROVAL", "true")
    monkeypatch.setenv("SLIPWAY_APP_DIR", str(isolated_home / "Applications"))
    monkeypatch.setenv("SLIPWAY_LAUNCH_AGENTS_DIR", str(isolated_home / "Library" / "LaunchAgents"))
    monkeypatch.setattr("slipway.cli.dashboard.service_uninstall", lambda: None)

    assert runner.invoke(cli_app, ["install", "--light"]).exit_code == 0
    manifest = isolated_home / ".claude" / "slipway-installed.json"
    assert manifest.is_file()
    assert (isolated_home / ".claude" / "slipway.json").is_file()
    assert (isolated_home / ".claude" / "settings.json").is_file()

    assert runner.invoke(cli_app, ["uninstall"]).exit_code == 0
    assert not manifest.exists()
    assert (isolated_home / ".claude" / "slipway.json").is_file()

    assert runner.invoke(cli_app, ["install", "--light"]).exit_code == 0
    assert runner.invoke(cli_app, ["uninstall", "--purge"]).exit_code == 0
    assert not (isolated_home / ".claude" / "slipway.json").exists()
    assert not (isolated_home / ".slipway").exists()

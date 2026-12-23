"""Tests for core domain modules: state, lock, rounds, config, keys, metrics, policy."""

from __future__ import annotations

import datetime
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from slipway import SlipwayError
from slipway import config as cfg_mod
from slipway import keys as keys_mod
from slipway import lock as lock_mod
from slipway import metrics as metrics_mod
from slipway import policy as policy_mod
from slipway import rounds as rounds_mod
from slipway import state as state_mod

# =============================================================================
# config.py
# =============================================================================

def test_config_defaults_and_normalization(isolated_home: Path, write_config: Any) -> None:
    # Missing file -> safe defaults
    default_cfg = cfg_mod.get_config()
    assert default_cfg["repos"] == []
    assert default_cfg["targets"] == ["main"]
    assert default_cfg["mergeTarget"] == "main"
    assert default_cfg["requireApproval"] is True
    assert default_cfg["tracker"] == {"type": "jira", "project": "PROJ", "site": None, "repo": None}
    assert default_cfg["worktrees"] == str(isolated_home / "slipway-wt")

    # Written config with repos dict form, custom targets, and profile
    write_config(
        repos={"api": "~/code/api", "web": "~/code/web", "BAD NAME!": "/tmp/x"},
        worktrees="~/wt",
        branches={"targets": ["dev", "staging", "main"]},
        merge={"requireApproval": False},
        tracker={"type": "github", "github": {"repo": "acme/platform"}},
    )
    loaded = cfg_mod.get_config()
    assert cfg_mod.repo_names(loaded) == ["api", "web"]
    assert cfg_mod.repo_path("api", loaded) == str(isolated_home / "code" / "api")
    assert cfg_mod.repo_path("missing", loaded) is None
    assert cfg_mod.is_repo("web", loaded) is True
    assert cfg_mod.is_repo("nope", loaded) is False
    assert cfg_mod.repo_of_worktree(isolated_home / "wt" / "api" / "GH-42", loaded) == "api"
    assert cfg_mod.repo_of_worktree(isolated_home / "wt" / "other" / "GH-42", loaded) is None
    assert loaded["mergeTarget"] == "main"
    assert loaded["requireApproval"] is False

    typed = cfg_mod.get_typed_config()
    assert typed.tracker.type == "github"
    assert typed.tracker.project == "GH"
    assert typed.tracker.repo == "acme/platform"


@pytest.mark.parametrize(
    ("tracker", "key", "expected"),
    [
        ({"type": "jira", "jira": {"project": "ACME", "site": "acme.atlassian.net"}}, "ACME-42", "https://acme.atlassian.net/browse/ACME-42"),
        ({"type": "jira", "jira": {"project": "ACME", "site": "acme.atlassian.net"}}, "SBX-1", None),
        ({"type": "jira", "jira": {"project": "ACME"}}, "ACME-42", None),
        ({"type": "github", "github": {"repo": "org/repo"}}, "GH-99", "https://github.com/org/repo/issues/99"),
        ({"type": "github", "github": {"repo": "org/repo"}}, "PROJ-99", None),
        ({"type": "github", "github": {}}, "GH-99", None),
    ],
)
def test_ticket_url(write_config: Any, tracker: dict[str, Any], key: str, expected: str | None) -> None:
    write_config(tracker=tracker)
    assert cfg_mod.ticket_url(key) == expected


def test_config_hosts_and_runtime_model_resolution(
    isolated_home: Path, write_config: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_config(
        runtime="cursor",
        tracker={"type": "jira", "jira": {"project": "PROJ", "site": "https://ACME.atlassian.net/"}},
        gateway={
            "anthropicBaseUrl": "https://gw.example.com:8443/v1",
            "extraAllowedHosts": ["pkg.internal.test", "gw.example.com"],
        },
        models={
            "claude": {"reason": "claude-opus-4-6", "code": "gpt-not-anthropic"},
            "cursor": {"code": "gemini-4-carbon"},
        },
    )
    assert cfg_mod.config_hosts() == ["acme.atlassian.net", "gw.example.com", "pkg.internal.test"]
    assert cfg_mod.resolve_runtime() == "cursor"

    # Ticket state overrides config runtime; env overrides both
    state_mod.update_state("PROJ-1", {"runtime": "claude", "models": {"claude": {"fast": "haiku"}}})
    assert cfg_mod.resolve_runtime("PROJ-1") == "claude"
    monkeypatch.setenv("SLIPWAY_RUNTIME", "cursor")
    assert cfg_mod.resolve_runtime("PROJ-1") == "cursor"
    monkeypatch.delenv("SLIPWAY_RUNTIME")

    # Tier aliases & model resolution
    assert cfg_mod.resolve_tier("opus") == "reason"
    assert cfg_mod.resolve_tier("sonnet") == "code"
    assert cfg_mod.resolve_tier("haiku") == "fast"
    assert cfg_mod.resolve_tier("custom-model") is None
    assert cfg_mod.resolve_effort("reason") == "medium"
    assert cfg_mod.resolve_effort("code") == "medium"
    assert cfg_mod.resolve_effort("fast") is None

    assert cfg_mod.resolve_model("reason", "claude") == "claude-opus-4-6"
    # Non-anthropic model configured for claude falls back to claude default for that tier
    assert cfg_mod.resolve_model("code", "claude") == cfg_mod.DEFAULT_MODELS["claude"]["code"]
    # Explicit non-anthropic model on claude falls back to sonnet[1m]
    assert cfg_mod.resolve_model("gemini-4-neon", "claude") == "sonnet[1m]"
    # Cursor accepts non-anthropic models
    assert cfg_mod.resolve_model("code", "cursor") == "gemini-4-carbon"
    assert cfg_mod.resolve_model("fast", "cursor") == cfg_mod.DEFAULT_MODELS["cursor"]["fast"]

    monkeypatch.setenv("SLIPWAY_MODEL_REASON", "opus[1m]")
    assert cfg_mod.resolve_model("reason", "claude", "PROJ-1") == "opus[1m]"


def test_sandbox_rendering_cursor_sandbox_and_result_normalize(
    isolated_home: Path, write_config: Any, make_git_repo: Any
) -> None:
    repo = make_git_repo(isolated_home / "repos" / "api")
    wt = isolated_home / "wt" / "api" / "PROJ-7"
    wt.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "-b", "feat/PROJ-7", str(wt)], check=True)

    write_config(
        repos=[{"name": "api", "path": str(repo)}],
        worktrees=str(isolated_home / "wt"),
        gateway={"extraAllowedHosts": ["mirror.internal"]},
    )

    rendered = cfg_mod.render_sandbox_settings("PROJ-7")
    allow_write = rendered["sandbox"]["filesystem"]["allowWrite"]
    assert str(isolated_home / "wt") in allow_write
    assert f"{repo}/.git" in allow_write
    assert str(isolated_home / ".slipway" / "PROJ-7") in allow_write
    assert "mirror.internal" in rendered["sandbox"]["network"]["allowedDomains"]
    assert "acme.atlassian.net" in rendered["sandbox"]["network"]["allowedDomains"]

    tmp_sb = cfg_mod.write_sandbox_settings("PROJ-7")
    try:
        assert tmp_sb.is_file()
        assert json.loads(tmp_sb.read_text(encoding="utf-8")) == rendered
    finally:
        tmp_sb.unlink(missing_ok=True)

    sb_file, cli_file = cfg_mod.write_cursor_sandbox(wt)
    assert sb_file.is_file() and cli_file.is_file()
    sb_doc = json.loads(sb_file.read_text(encoding="utf-8"))
    assert sb_doc["type"] == "workspace_readwrite"
    assert "mirror.internal" in sb_doc["networkPolicy"]["allow"]
    exclude = (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert "/.cursor/sandbox.json" in exclude
    assert "/.cursor/cli.json" in exclude

    # normalize_result_file
    res_file = isolated_home / "res.json"
    res_file.write_text('{"result": "ok"}\n', encoding="utf-8")
    cfg_mod.normalize_result_file(res_file, "claude", "sonnet[1m]")
    norm = json.loads(res_file.read_text(encoding="utf-8"))
    assert norm == {"result": "ok", "runtime": "claude", "model": "sonnet[1m]", "num_turns": None, "total_cost_usd": None}


# =============================================================================
# keys.py
# =============================================================================

@pytest.mark.parametrize(
    ("key", "valid", "real", "sandbox"),
    [
        ("ACME-1", True, True, False),
        ("ACME-99999", True, True, False),
        ("SBX-42", True, False, True),
        ("PROJ-1", False, False, False),
        ("ACME-0x", False, False, False),
        ("acme-1", False, False, False),
        ("", False, False, False),
        (None, False, False, False),
    ],
)
def test_keys_validation(
    write_config: Any, key: str | None, valid: bool, real: bool, sandbox: bool
) -> None:
    write_config(tracker={"type": "jira", "jira": {"project": "ACME"}})
    assert keys_mod.project() == "ACME"
    assert keys_mod.is_valid_key(key) is valid
    assert keys_mod.is_real_ticket(key) is real
    assert keys_mod.is_sandbox_key(key) is sandbox


def test_keys_branches_and_extract(write_config: Any) -> None:
    write_config(tracker={"type": "jira", "jira": {"project": "PROJ"}})
    assert keys_mod.is_valid_branch("fix/PROJ-12") is True
    assert keys_mod.is_valid_branch("feat/PROJ-12") is True
    assert keys_mod.is_valid_branch("feat/PROJ-12-extra") is False
    assert keys_mod.is_valid_branch("fix/SBX-1") is False
    assert keys_mod.extract_keys("Working on PROJ-5, SBX-2 and PROJ-5 plus PROJ-9") == [
        "PROJ-5",
        "SBX-2",
        "PROJ-9",
    ]
    assert keys_mod.extract_keys("") == []


# =============================================================================
# state.py
# =============================================================================

def test_state_normalize_validate_and_transitions(write_config: Any) -> None:
    write_config()
    # Bug -> fix, Story -> feature, string blocked -> dict
    st = state_mod.update_state(
        "PROJ-10",
        {"stage": "intake", "type": "Bug", "blocked": "waiting on DBA"},
    )
    assert st["type"] == "fix"
    assert st["jiraType"] == "Bug"
    assert st["blocked"]["reason"] == "waiting on DBA"
    assert st["blocked"]["stage"] == "intake"
    assert "at" in st["blocked"]

    # Stage transition appends `state: stage→intake`
    log_text = state_mod.log_file("PROJ-10").read_text(encoding="utf-8")
    assert "state: stage→intake" in log_text

    # Re-setting same stage does not log a duplicate transition; Story -> feature
    st2 = state_mod.update_state("PROJ-10", {"stage": "intake", "type": "Story", "blocked": None})
    assert st2["type"] == "feature"
    assert st2["blocked"] is None
    assert state_mod.log_file("PROJ-10").read_text(encoding="utf-8").count("stage→intake") == 1

    # Callable updater & stage transition to plan
    st3 = state_mod.update_state("PROJ-10", lambda s: {**s, "stage": "plan"})
    assert st3["stage"] == "plan"
    assert "state: stage→plan" in state_mod.log_file("PROJ-10").read_text(encoding="utf-8")

    # Stale .state.lock (>30s) is automatically cleared
    lock_dir = state_mod.ticket_dir("PROJ-10") / ".state.lock"
    lock_dir.mkdir()
    old = 1_000_000.0
    os.utime(lock_dir, (old, old))
    st4 = state_mod.update_state("PROJ-10", {"stage": "implement"})
    assert st4["stage"] == "implement"
    assert not lock_dir.exists()


@pytest.mark.parametrize(
    ("bad_state", "err_fragment"),
    [
        ({"stage": "bogus"}, "invalid stage"),
        ({"type": "chore"}, "invalid type"),
        ({"blocked": 123}, "blocked must be"),
        ({"blocked": {"stage": "plan"}}, "blocked must be"),
        ({"gates": "nope"}, "gates must be"),
        ({"gates": {"ticket": {"by": "me"}}}, "approvedAt"),
    ],
)
def test_state_validation_rejects_invalid(bad_state: dict[str, Any], err_fragment: str) -> None:
    with pytest.raises(SlipwayError, match=err_fragment):
        state_mod.validate_state(bad_state)


def test_state_helpers_nested_log_json_and_result(isolated_home: Path, write_config: Any) -> None:
    write_config()
    d = state_mod.set_nested({}, ".work.api.rounds.review", 2)
    assert state_mod.get_nested(d, "work.api.rounds.review") == 2
    assert state_mod.get_nested(d, "work.api.missing", 99) == 99

    line = state_mod.append_log("PROJ-11", "review", "line one\n\n  line   two")
    assert line.endswith("review: line one line two\n")

    jpath = isolated_home / "custom" / "data.json"
    res = state_mod.update_json(jpath, lambda cur: (cur or []) + ["a"])
    assert res == ["a"]
    assert json.loads(jpath.read_text(encoding="utf-8")) == ["a"]

    rp = state_mod.result_path("PROJ-11", "plan", "api")
    rp.parent.mkdir(parents=True, exist_ok=True)
    rp.write_text("{}", encoding="utf-8")
    state_mod.clear_result("PROJ-11", "plan", "api")
    assert not rp.exists()

    with pytest.raises(SlipwayError):
        state_mod.result_path("PROJ-11", "invalid", "api")


# =============================================================================
# lock.py
# =============================================================================

def test_lock_lifecycle_staleness_and_conflict(write_config: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    write_config()
    assert lock_mod.read("PROJ-20") is None
    assert lock_mod.check("PROJ-20", owner="ui:run1") == "free"

    # Acquire & check
    acquired = lock_mod.acquire("PROJ-20", owner="ui:run1", what="test run", pid=os.getpid())
    assert acquired["owner"] == "ui:run1"
    assert lock_mod.check("PROJ-20", owner="ui:run1") == "mine"
    assert lock_mod.read("PROJ-20")["stale"] is False

    # Reentrant acquire by same owner succeeds & preserves startedAt
    reacquired = lock_mod.acquire("PROJ-20", owner="ui:run1", what="step 2", pid=os.getpid())
    assert reacquired["startedAt"] == acquired["startedAt"]
    assert reacquired["what"] == "step 2"

    # Heartbeat refreshes
    assert lock_mod.heartbeat("PROJ-20", owner="ui:run1") is True

    # Release by owner removes lock
    assert lock_mod.release("PROJ-20", owner="ui:run1") is True
    assert lock_mod.read("PROJ-20") is None

    # Conflict with another live process (not an ancestor)
    holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        lock_mod.acquire("PROJ-20", owner=f"term:{holder.pid}", what="other", pid=holder.pid)
        assert lock_mod.check("PROJ-20", owner="ui:me") == "held"
        assert lock_mod.heartbeat("PROJ-20", owner="ui:me") is False
        assert lock_mod.release("PROJ-20", owner="ui:me") is False
        with pytest.raises(SlipwayError) as exc_info:
            lock_mod.acquire("PROJ-20", owner="ui:me", pid=os.getpid())
        assert exc_info.value.code == 409

        # Stale check via future now_ms
        future_ms = (datetime.datetime.now(datetime.UTC).timestamp() * 1000.0) + lock_mod.STALE_MS + 10_000
        assert lock_mod.read("PROJ-20", now_ms=future_ms)["stale"] is True

        # Take over forcibly removes live lock
        prior = lock_mod.take_over("PROJ-20")
        assert prior is not None and prior["owner"] == f"term:{holder.pid}"
        assert lock_mod.read("PROJ-20") is None
    finally:
        holder.terminate()
        holder.wait(timeout=5)

    # Dead PID is stale and can be acquired by someone else
    lock_mod.lock_file("PROJ-20").parent.mkdir(parents=True, exist_ok=True)
    lock_mod.lock_file("PROJ-20").write_text(
        json.dumps({
            "owner": "term:999999",
            "pid": 999999,
            "startedAt": state_mod.utc_now(),
            "heartbeat": state_mod.utc_now(),
            "what": "dead",
        }),
        encoding="utf-8",
    )
    assert lock_mod.read("PROJ-20")["stale"] is True
    assert lock_mod.check("PROJ-20", owner="ui:new") == "free"
    fresh = lock_mod.acquire("PROJ-20", owner="ui:new", pid=os.getpid())
    assert fresh["owner"] == "ui:new"

    monkeypatch.setenv("SLIPWAY_LOCK_OWNER", "ui:env-owner")
    assert lock_mod.detect_caller() == "ui:env-owner"
    assert lock_mod.is_pid_alive(os.getpid()) is True
    assert lock_mod.is_pid_alive(999999) is False
    assert lock_mod.is_pid_alive(0) is False


# =============================================================================
# rounds.py
# =============================================================================

def test_rounds_limits_overrides_and_errors(isolated_home: Path, write_config: Any) -> None:
    write_config(limits={"review": 2, "ci": 3})

    status = rounds_mod.get_round_status("PROJ-30", "api", "review")
    assert status["count"] == 0 and status["limit"] == 2 and status["allowed"] == 2 and status["available"] is True

    r1 = rounds_mod.take_round("PROJ-30", "api", "review")
    assert r1["count"] == 1 and r1["available"] is True
    r2 = rounds_mod.take_round("PROJ-30", "api", "review")
    assert r2["count"] == 2 and r2["available"] is False

    # 3rd round raises RoundLimitError (409)
    with pytest.raises(rounds_mod.RoundLimitError) as exc_info:
        rounds_mod.take_round("PROJ-30", "api", "review")
    assert exc_info.value.code == 409
    assert exc_info.value.count == 2 and exc_info.value.allowed == 2

    # User grants +1 override in override.json
    (isolated_home / ".slipway" / "PROJ-30" / "override.json").write_text('{"review": 1}\n', encoding="utf-8")
    r3 = rounds_mod.take_round("PROJ-30", "api", "review")
    assert r3["count"] == 3 and r3["extra"] == 1 and r3["allowed"] == 3

    # Log recorded all 3 rounds
    log_txt = state_mod.log_file("PROJ-30").read_text(encoding="utf-8")
    assert "review: round 1 of 2 (api)" in log_txt
    assert "review: round 3 of 3 (api)" in log_txt

    with pytest.raises(SlipwayError):
        rounds_mod.get_round_status("BAD", "api", "review")
    with pytest.raises(SlipwayError):
        rounds_mod.get_round_status("PROJ-30", "api", "unknown-kind")


# =============================================================================
# metrics.py
# =============================================================================

def test_metrics_computation(isolated_home: Path, write_config: Any) -> None:
    write_config()
    with pytest.raises(SlipwayError) as exc_info:
        metrics_mod.compute_metrics("PROJ-40")
    assert exc_info.value.code == 404

    state_mod.update_state(
        "PROJ-40",
        {
            "stage": "merged",
            "work": {
                "api": {"rounds": {"review": 2, "ci": 1}, "continuations": 1},
                "web": {"rounds": {"review": 1}, "continuations": 2},
            },
        },
    )
    tdir = isolated_home / ".slipway" / "PROJ-40"
    (tdir / "log.md").write_text(
        (
            "2026-01-01T10:00:00Z state: stage→intake\n"
            "2026-01-01T10:30:00Z Slipway: Gate 1 (intent) approved by octocat; refined v1\n"
            "2026-01-01T11:00:00Z Slipway: allowed Bash\n"
            "2026-01-01T11:10:00Z Slipway: answered a question\n"
            "2026-01-01T11:20:00Z state: stage→blocked\n"
            "2026-01-01T11:25:00Z Slipway: unblocked\n"
            "2026-01-01T11:30:00Z Slipway: allowed one more review round\n"
            "2026-01-01T11:35:00Z Slipway: took over lock\n"
            "2026-01-01T11:40:00Z Slipway: ticket resumed\n"
            "2026-01-01T12:00:00Z state: stage→pr\n"
            "2026-01-01T12:30:00Z Slipway: run done ($1.25)\n"
            "2026-01-01T13:00:00Z Slipway: run failed ($0.50)\n"
            "2026-01-01T15:00:00Z state: stage→merged\n"
        ),
        encoding="utf-8",
    )
    (tdir / "implementer-api.json").write_text('{"total_cost_usd": 2.15}\n', encoding="utf-8")
    (tdir / "reviewer-api.json").write_text('{"total_cost_usd": 0.60}\n', encoding="utf-8")
    (tdir / "approvals.json").write_text('{"total_cost_usd": 999}\n', encoding="utf-8")  # excluded

    m = metrics_mod.compute_metrics("PROJ-40", write=True)
    assert m["leadTime"]["hoursToPr"] == 2.0
    assert m["leadTime"]["hoursToMerged"] == 5.0
    assert m["interventions"] == {
        "total": 8,
        "gateDecisions": 1,
        "allows": 2,  # both "allowed Bash" and "allowed one more review round" match `allowed `
        "answers": 1,
        "unblocks": 1,
        "roundOverrides": 1,
        "takeovers": 1,
        "resumes": 1,
    }
    assert m["cost"] == {
        "totalUsd": 4.5,
        "headlessUsd": 2.75,
        "headlessRuns": 2,
        "uiUsd": 1.75,
        "uiRuns": 2,
    }
    assert m["continuations"] == 3
    assert m["blockedCount"] == 1
    assert metrics_mod.metrics_path("PROJ-40").is_file()


# =============================================================================
# policy.py
# =============================================================================

def test_policy_status_inspection(isolated_home: Path, write_config: Any) -> None:
    write_config(gateway={"extraAllowedHosts": ["policy.extra.test"]})
    status = policy_mod.get_policy_status()
    assert status["globalStop"] is False
    assert status["sandboxEnabled"] is True
    assert status["failClosed"] is True
    assert status["allowUnsandboxed"] is False
    assert "policy.extra.test" in status["allowedDomains"]
    assert "github.com" in status["allowedDomains"]
    assert any(".ui-token" in p for p in status["protectedPaths"])
    assert status["guardSummary"] == {"total": 0, "denied": 0, "asked": 0, "recent": []}

    # Create global STOP and populate guard.log
    (isolated_home / ".slipway" / "STOP").write_text("", encoding="utf-8")
    (isolated_home / ".slipway" / "guard.log").write_text(
        "\n".join([
            json.dumps({"ts": "2026-01-01T00:00:00Z", "decision": "deny", "reason": "r1", "tool": "Bash", "input": "git push"}),
            "not-json-line",
            json.dumps({"ts": "2026-01-01T00:01:00Z", "decision": "ask", "reason": "r2", "tool": "Read", "input": ".env"}),
        ]) + "\n",
        encoding="utf-8",
    )
    status2 = policy_mod.get_policy_status()
    assert status2["globalStop"] is True
    assert status2["guardSummary"]["total"] == 2
    assert status2["guardSummary"]["denied"] == 1
    assert status2["guardSummary"]["asked"] == 1
    assert len(status2["guardSummary"]["recent"]) == 2


# =============================================================================
# Additional parametrized edge cases across config, state, lock, rounds
# =============================================================================

@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("opus", True),
        ("sonnet[1m]", True),
        ("haiku", True),
        ("claude-sonnet-4-6", True),
        ("claude-opus-4-6[1m]", True),
        ("gemini-4-neon", False),
        ("gpt-5", False),
        ("composer-2.5", False),
        ("", False),
    ],
)
def test_is_anthropic_model(model: str, expected: bool) -> None:
    assert cfg_mod.is_anthropic_model(model) is expected


@pytest.mark.parametrize(
    ("raw_path", "is_home_prefixed"),
    [
        ("~", True),
        ("~/repos/api", True),
        ("/abs/path", False),
        ("", False),
        (None, False),
    ],
)
def test_expand_path(isolated_home: Path, raw_path: Any, is_home_prefixed: bool) -> None:
    res = cfg_mod.expand_path(raw_path)
    if not raw_path:
        assert res is None
    elif is_home_prefixed:
        assert res is not None and res.startswith(str(isolated_home))
    else:
        assert res == raw_path


@pytest.mark.parametrize(
    ("jira_type", "expected_type"),
    [
        ("Bug", "fix"),
        ("bug", "fix"),
        ("Story", "feature"),
        ("Task", "feature"),
        ("Improvement", "feature"),
        ("Epic", "feature"),
        ("fix", "fix"),
        ("feature", "feature"),
    ],
)
def test_normalize_state_issue_types(jira_type: str, expected_type: str) -> None:
    out = state_mod.normalize_state({"type": jira_type})
    assert out["type"] == expected_type


@pytest.mark.parametrize("kind", rounds_mod.ROUND_KINDS)
def test_rounds_all_kinds_independent(write_config: Any, kind: str) -> None:
    write_config()
    info = rounds_mod.take_round("PROJ-31", "api", kind)
    assert info["kind"] == kind and info["count"] == 1 and info["allowed"] == 3
    assert rounds_mod.check_round("PROJ-31", "api", kind)["count"] == 1


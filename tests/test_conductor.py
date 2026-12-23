"""Comprehensive tests for `slipway.runners.conductor`."""

from __future__ import annotations

import asyncio
import json
import os
import signal
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from helpers_app import seed_ticket_state

from slipway import SlipwayError
from slipway import lock as ticket_lock
from slipway.runners import conductor as mod
from slipway.runners import cursor as cursor_runner
from slipway.runners.conductor import Conductor
from slipway.state import read_state


async def _wait_until(predicate: Any, *, timeout: float = 3.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("timed out waiting for condition")
        await asyncio.sleep(0.01)


@pytest.fixture
def repo_cwd(isolated_home: Path, write_config: Any) -> Path:
    repo = isolated_home / "repos" / "api"
    repo.mkdir(parents=True, exist_ok=True)
    write_config(repos=[{"name": "api", "path": str(repo)}])
    return repo


# ---------- Pure helpers ----------


def test_clean_env_strips_claude_and_anthropic_vars() -> None:
    src = {
        "PATH": "/usr/bin",
        "HOME": "/tmp/h",
        "CLAUDE_SESSION_ID": "abc",
        "CLAUDECODE": "1",
        "ANTHROPIC_API_KEY": "sk-secret",
        "ANTHROPIC_BASE_URL": "https://gw.example",
        "SLIPWAY_CUSTOM": "keep",
    }
    cleaned = mod.clean_env(src)
    assert cleaned == {"PATH": "/usr/bin", "HOME": "/tmp/h", "SLIPWAY_CUSTOM": "keep"}


def test_is_auto_approve_and_coordinator_caps(write_config: Any) -> None:
    write_config()
    assert mod.is_auto_approve() is True
    assert mod.coordinator_caps() == {"turns": 200, "budget": 15.0}

    write_config(autoApprove=False, limits={"coordinatorTurns": 75, "coordinatorBudgetUsd": 4.5})
    assert mod.is_auto_approve() is False
    assert mod.coordinator_caps() == {"turns": 75, "budget": 4.5}


def test_parse_ticket_processes_detects_python_cli_and_legacy_scripts(write_config: Any) -> None:
    write_config()
    ps_out = (
        "100 1 /usr/bin/python3 -m slipway run-agent /wt/api/PROJ-10 PROJ-10 implementer code task.md\n"
        "101 100 /usr/local/bin/claude -p ...\n"
        "102 101 node helper.js\n"
        "200 1 /Users/u/.local/bin/slipway review /wt/api/PROJ-11 PROJ-11 code-review high\n"
        "300 1 bash /repo/skills/slipway/scripts/run-agent.sh /wt/api/PROJ-12 PROJ-12 implementer\n"
        "301 300 claude -p legacy\n"
        "400 1 bash /repo/skills/slipway/scripts/bundled-review.sh /wt/api/PROJ-13 PROJ-13 security-review\n"
        "500 1 /bin/zsh -l"
    )
    procs = mod.parse_ticket_processes(ps_out)
    by_key = {p["key"]: p for p in procs}
    assert set(by_key.keys()) == {"PROJ-10", "PROJ-11", "PROJ-12", "PROJ-13"}
    assert by_key["PROJ-10"]["pid"] == 100
    assert by_key["PROJ-10"]["descendants"] == [101, 102]
    assert by_key["PROJ-12"]["descendants"] == [301]


# ---------- Validation, locks, MAX_PARALLEL ----------


async def test_start_rejects_bad_key_sub_stopped_and_missing_cwd(
    isolated_home: Path,
    repo_cwd: Path,
) -> None:
    cond = Conductor()
    with pytest.raises(SlipwayError) as e1:
        cond.start("bad-key", cwd=repo_cwd)
    assert e1.value.code == 400

    with pytest.raises(SlipwayError) as e2:
        cond.start("PROJ-1", "not-a-sub", cwd=repo_cwd)
    assert e2.value.code == 400

    with pytest.raises(SlipwayError) as e3:
        cond.start("PROJ-1", cwd=isolated_home / "nonexistent")
    assert e3.value.code == 500

    cond.stop("PROJ-1")
    assert mod.is_stopped("PROJ-1") is True
    with pytest.raises(SlipwayError) as e4:
        cond.start("PROJ-1", cwd=repo_cwd)
    assert e4.value.code == 409


async def test_start_success_acquires_and_releases_lock_and_records_session(
    isolated_home: Path,
    repo_cwd: Path,
) -> None:
    events: list[dict[str, Any]] = []
    cond = Conductor(on_event=events.append)
    gate = asyncio.Event()
    lock_seen_while_running: list[dict[str, Any] | None] = []

    async def _runner(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        assert prompt == "/slipway PROJ-10"
        assert options["env"]["SLIPWAY_RUNTIME"] == "claude"
        lock_seen_while_running.append(ticket_lock.read("PROJ-10"))
        yield {"type": "system", "subtype": "init", "session_id": "sid-001"}
        await gate.wait()
        yield {
            "type": "result",
            "subtype": "success",
            "total_cost_usd": 0.42,
            "result": "Ticket refined.",
        }

    cond.set_runner(_runner)
    summary = cond.start("PROJ-10", cwd=repo_cwd, reason="test start")
    assert summary["status"] == "running"
    assert cond.active_count() == 1

    await _wait_until(lambda: cond.status("PROJ-10")["run"]["sessionId"] == "sid-001")
    assert lock_seen_while_running[0] is not None
    assert lock_seen_while_running[0]["owner"].startswith("ui:")

    # Duplicate start on same ticket -> 409
    with pytest.raises(SlipwayError) as dup:
        cond.start("PROJ-10", cwd=repo_cwd)
    assert dup.value.code == 409

    gate.set()
    await _wait_until(lambda: cond.status("PROJ-10")["run"]["status"] == "done")

    final = cond.status("PROJ-10")["run"]
    assert final["cost"] == 0.42
    assert final["result"] == "Ticket refined."
    assert final["endedAt"] is not None
    assert cond.active_count() == 0
    assert ticket_lock.read("PROJ-10") is None

    sessions = json.loads((isolated_home / ".slipway" / "PROJ-10" / "sessions.json").read_text())
    assert "sid-001" in sessions
    event_names = [e["event"] for e in events]
    assert event_names == ["run_started", "session_init", "run_result", "run_ended"]


async def test_max_parallel_cap_returns_429_and_recovers(repo_cwd: Path) -> None:
    cond = Conductor()
    release = asyncio.Event()

    async def _blocking(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        await release.wait()
        yield {"type": "result", "subtype": "success", "total_cost_usd": 0, "result": "ok"}

    cond.set_runner(_blocking)
    cond.start("PROJ-1", cwd=repo_cwd)
    cond.start("PROJ-2", cwd=repo_cwd)
    assert cond.active_count() == mod.MAX_PARALLEL

    with pytest.raises(SlipwayError) as err:
        cond.start("PROJ-3", cwd=repo_cwd)
    assert err.value.code == 429

    release.set()
    await _wait_until(lambda: cond.active_count() == 0)

    cond.start("PROJ-3", cwd=repo_cwd)
    await _wait_until(lambda: cond.status("PROJ-3")["run"]["status"] == "done")


# ---------- Result error caps & exceptions ----------


@pytest.mark.parametrize(
    ("subtype", "expected_fragment"),
    [
        ("error_max_turns", "turn limit"),
        ("error_max_budget_usd", "budget cap"),
        ("error_during_execution", "error_during_execution"),
    ],
)
async def test_result_error_subtypes_set_failed_and_reason(
    repo_cwd: Path,
    subtype: str,
    expected_fragment: str,
) -> None:
    cond = Conductor()

    async def _runner(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        yield {"type": "result", "subtype": subtype, "is_error": True, "total_cost_usd": 1.2, "result": ""}

    cond.set_runner(_runner)
    cond.start("PROJ-20", cwd=repo_cwd)
    await _wait_until(lambda: cond.status("PROJ-20")["run"]["status"] == "failed")
    run = cond.status("PROJ-20")["run"]
    assert expected_fragment in run["error"]
    assert ticket_lock.read("PROJ-20") is None


async def test_runner_exception_marks_failed_and_releases_lock(repo_cwd: Path) -> None:
    cond = Conductor()

    async def _boom(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        raise RuntimeError("sdk transport crashed")
        yield {}  # pragma: no cover

    cond.set_runner(_boom)
    cond.start("PROJ-21", cwd=repo_cwd)
    await _wait_until(lambda: cond.status("PROJ-21")["run"]["status"] == "failed")
    assert "sdk transport crashed" in cond.status("PROJ-21")["run"]["error"]
    assert ticket_lock.read("PROJ-21") is None


# ---------- can_use_tool interactive cards & bypasses ----------


async def test_can_use_tool_auto_approve_bypasses_normal_but_prompts_for_guard_and_ask(
    repo_cwd: Path,
) -> None:
    cond = Conductor()
    decisions: dict[str, Any] = {}

    async def _runner(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        can_use = options["can_use_tool"]
        # 1. Normal bash call auto-approved
        decisions["normal"] = await can_use("Bash", {"command": "npm test"}, {})
        # 2. AskUserQuestion always creates card
        decisions["ask"] = await can_use(
            "AskUserQuestion",
            {
                "questions": [
                    {
                        "question": "Which DB?",
                        "header": "Database",
                        "options": [{"label": "Postgres"}, {"label": "SQLite"}],
                    },
                    {
                        "question": "Features?",
                        "header": "Feat",
                        "multiSelect": True,
                        "options": [{"label": "A"}, {"label": "B"}],
                    },
                ]
            },
            {},
        )
        # 3. ExitPlanMode always creates plan card
        decisions["plan"] = await can_use("ExitPlanMode", {"plan": "# Implementation Plan\n1. Do X"}, {})
        # 4. slipway-guard prompt always creates permission card even with autoApprove=True
        decisions["guard"] = await can_use(
            "Bash",
            {"command": "git push origin main"},
            {"decisionReason": "slipway-guard asked for confirmation"},
        )
        yield {"type": "result", "subtype": "success", "total_cost_usd": 0.1, "result": "all done"}

    cond.set_runner(_runner)
    cond.start("PROJ-30", cwd=repo_cwd)

    # Wait for AskUserQuestion card
    await _wait_until(lambda: len(cond.status("PROJ-30")["run"]["pending"]) == 1)
    q_card = cond.status("PROJ-30")["run"]["pending"][0]
    assert q_card["kind"] == "question"
    assert decisions["normal"]["behavior"] == "allow"

    # Missing answer -> 400
    with pytest.raises(SlipwayError) as missing:
        cond.answer("PROJ-30", q_card["id"], {"answers": {"Which DB?": "Postgres"}})
    assert missing.value.code == 400

    # Valid answers including multiSelect list
    cond.answer(
        "PROJ-30",
        q_card["id"],
        {"answers": {"Which DB?": "Postgres", "Features?": ["A", "B"]}},
    )

    # Wait for ExitPlanMode card
    await _wait_until(
        lambda: len(cond.status("PROJ-30")["run"]["pending"]) == 1
        and cond.status("PROJ-30")["run"]["pending"][0]["kind"] == "plan"
    )
    p_card = cond.status("PROJ-30")["run"]["pending"][0]
    assert "Implementation Plan" in p_card["text"]
    cond.answer("PROJ-30", p_card["id"], {"allow": True})

    # Wait for slipway-guard permission card
    await _wait_until(
        lambda: len(cond.status("PROJ-30")["run"]["pending"]) == 1
        and cond.status("PROJ-30")["run"]["pending"][0]["kind"] == "permission"
    )
    g_card = cond.status("PROJ-30")["run"]["pending"][0]
    assert g_card["toolName"] == "Bash"
    cond.answer("PROJ-30", g_card["id"], {"allow": False, "message": "Do not push main"})

    await _wait_until(lambda: cond.status("PROJ-30")["run"]["status"] == "done")
    assert decisions["ask"]["behavior"] == "allow"
    assert decisions["ask"]["updatedInput"]["answers"] == {
        "Which DB?": "Postgres",
        "Features?": "A, B",
    }
    assert decisions["plan"]["behavior"] == "allow"
    assert decisions["guard"] == {"behavior": "deny", "message": "Do not push main"}


async def test_can_use_tool_manual_mode_bypasses_readonly_and_own_ticket_files(
    isolated_home: Path,
    write_config: Any,
    repo_cwd: Path,
) -> None:
    write_config(autoApprove=False, repos=[{"name": "api", "path": str(repo_cwd)}])
    cond = Conductor()
    results: dict[str, Any] = {}
    own_file = str(isolated_home / ".slipway" / "PROJ-31" / "plan.md")
    other_file = str(isolated_home / ".slipway" / "PROJ-99" / "plan.md")

    async def _runner(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        can_use = options["can_use_tool"]
        results["ro_bash"] = await can_use("Bash", {"command": "git status"}, {})
        results["own_write"] = await can_use("Write", {"file_path": own_file, "content": "# plan"}, {})
        results["other_write"] = await can_use("Edit", {"file_path": other_file, "new_string": "x"}, {})
        yield {"type": "result", "subtype": "success", "total_cost_usd": 0, "result": "ok"}

    cond.set_runner(_runner)
    cond.start("PROJ-31", cwd=repo_cwd)

    # First two are auto-allowed; third blocks waiting for permission card
    await _wait_until(lambda: len(cond.status("PROJ-31")["run"]["pending"]) == 1)
    assert results["ro_bash"]["behavior"] == "allow"
    assert results["own_write"]["behavior"] == "allow"

    card = cond.status("PROJ-31")["run"]["pending"][0]
    assert card["kind"] == "permission"
    assert card["toolName"] == "Edit"
    cond.answer("PROJ-31", card["id"], {"allow": True})

    await _wait_until(lambda: cond.status("PROJ-31")["run"]["status"] == "done")
    assert results["other_write"]["behavior"] == "allow"


async def test_claude_allow_always_persists_rules_and_passes_allowed_tools(
    isolated_home: Path,
    write_config: Any,
    repo_cwd: Path,
) -> None:
    write_config(autoApprove=False, repos=[{"name": "api", "path": str(repo_cwd)}])
    cond = Conductor()
    seen_decision: dict[str, Any] = {}
    seen_allowed_tools: list[Any] = []

    suggestion = {
        "type": "addRules",
        "behavior": "allow",
        "rules": [{"toolName": "Bash", "ruleContent": "pytest *"}],
    }

    async def _runner_first(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        seen_allowed_tools.append(options.get("allowed_tools"))
        seen_decision["res"] = await options["can_use_tool"](
            "Bash",
            {"command": "pytest tests/"},
            {"suggestions": [suggestion]},
        )
        yield {"type": "result", "subtype": "success", "total_cost_usd": 0, "result": "ok"}

    cond.set_runner(_runner_first)
    cond.start("PROJ-32", cwd=repo_cwd)
    await _wait_until(lambda: len(cond.status("PROJ-32")["run"]["pending"]) == 1)

    card = cond.status("PROJ-32")["run"]["pending"][0]
    assert card["always"] is True
    assert card["rules"] == ["Bash(pytest *)"]
    cond.answer("PROJ-32", card["id"], {"allow": True, "always": True})
    await _wait_until(lambda: cond.status("PROJ-32")["run"]["status"] == "done")

    assert seen_decision["res"]["updatedPermissions"][0]["destination"] == "session"
    cfg = json.loads((isolated_home / ".claude" / "slipway.json").read_text())
    assert "Bash(pytest *)" in cfg["claudeAllowAlways"]

    # Next run should pass allowed_tools from config
    async def _runner_second(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        seen_allowed_tools.append(options.get("allowed_tools"))
        yield {"type": "result", "subtype": "success", "total_cost_usd": 0, "result": "ok2"}

    cond.set_runner(_runner_second)
    cond.start("PROJ-33", cwd=repo_cwd)
    await _wait_until(lambda: cond.status("PROJ-33")["run"]["status"] == "done")
    assert seen_allowed_tools == [None, ["Bash(pytest *)"]]


async def test_answer_unknown_card_raises_404(repo_cwd: Path) -> None:
    cond = Conductor()
    with pytest.raises(SlipwayError) as err:
        cond.answer("PROJ-404", "qdeadbeef00", {"allow": True})
    assert err.value.code == 404


# ---------- Cursor waiting.json persistence & resume ----------


async def test_cursor_ask_writes_waiting_json_and_resumes_after_restart(
    isolated_home: Path,
    repo_cwd: Path,
) -> None:
    cond1 = Conductor()
    calls: list[dict[str, Any]] = []

    async def _cursor_ask(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        calls.append(kwargs)
        yield {"type": "system", "subtype": "init", "session_id": "cur-sess-1"}
        yield {
            "type": "ask",
            "questions": [{"question": "Use cache?", "header": "Cache", "multiSelect": False, "options": []}],
        }

    cond1.set_cursor_runner(_cursor_ask, runtime=lambda _k: "cursor", model=lambda _k: "sonnet")
    cond1.start("PROJ-40", cwd=repo_cwd)
    await _wait_until(lambda: cond1.status("PROJ-40")["run"]["status"] == "waiting")

    waiting_path = isolated_home / ".slipway" / "PROJ-40" / "waiting.json"
    assert waiting_path.is_file()

    # Simulate process restart with a brand new Conductor instance
    cond2 = Conductor()
    resumed_calls: list[dict[str, Any]] = []

    async def _cursor_resume(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        resumed_calls.append(kwargs)
        yield {"type": "result", "subtype": "success", "total_cost_usd": None, "result": "finished"}

    cond2.set_cursor_runner(_cursor_resume, runtime=lambda _k: "cursor", model=lambda _k: "sonnet")
    loaded = cond2.status("PROJ-40")
    assert loaded["run"]["status"] == "waiting"
    card_id = loaded["run"]["pending"][0]["id"]

    cond2.answer("PROJ-40", card_id, {"answers": {"Use cache?": "Yes"}})
    await _wait_until(lambda: cond2.status("PROJ-40")["run"]["status"] == "done")

    assert not waiting_path.exists()
    assert len(resumed_calls) == 1
    assert resumed_calls[0]["resume"] == "cur-sess-1"
    assert "Use cache?: Yes" in resumed_calls[0]["prompt"]


async def test_cursor_blocked_allow_always_persists_and_resumes_with_once(
    repo_cwd: Path,
) -> None:
    cond = Conductor()
    calls: list[dict[str, Any]] = []

    async def _cursor_flow(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        calls.append(kwargs)
        if len(calls) == 1:
            yield {"type": "system", "subtype": "init", "session_id": "cur-blk-1"}
            yield {
                "type": "blocked",
                "verb": "Run",
                "what": "npm run lint",
                "permissions": ["Shell(npm:run lint)"],
            }
            return
        yield {"type": "result", "subtype": "success", "total_cost_usd": None, "result": "lint passed"}

    cond.set_cursor_runner(_cursor_flow, runtime=lambda _k: "cursor", model=lambda _k: "sonnet")
    cond.start("PROJ-41", cwd=repo_cwd)
    await _wait_until(lambda: cond.status("PROJ-41")["run"]["status"] == "waiting")

    card = cond.status("PROJ-41")["run"]["pending"][0]
    assert card["always"] is True
    cond.answer("PROJ-41", card["id"], {"allow": True, "always": True})
    await _wait_until(lambda: cond.status("PROJ-41")["run"]["status"] == "done")

    assert "Shell(npm:run lint)" in cursor_runner.always_allowed()
    assert len(calls) == 2
    assert calls[1]["once"] == ["Shell(npm:run lint)"]
    assert calls[1]["resume"] == "cur-blk-1"


async def test_cursor_blocked_deny_resumes_with_denial_message(repo_cwd: Path) -> None:
    cond = Conductor()
    calls: list[dict[str, Any]] = []

    async def _cursor_flow(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        calls.append(kwargs)
        if len(calls) == 1:
            yield {"type": "system", "subtype": "init", "session_id": "cur-den-1"}
            yield {"type": "blocked", "verb": "Write", "what": "/etc/hosts", "permissions": ["Write(/etc/hosts)"]}
            return
        yield {"type": "result", "subtype": "success", "total_cost_usd": None, "result": "skipped"}

    cond.set_cursor_runner(_cursor_flow, runtime=lambda _k: "cursor", model=lambda _k: "sonnet")
    cond.start("PROJ-42", cwd=repo_cwd)
    await _wait_until(lambda: cond.status("PROJ-42")["run"]["status"] == "waiting")
    card_id = cond.status("PROJ-42")["run"]["pending"][0]["id"]
    cond.answer("PROJ-42", card_id, {"allow": False, "message": "not permitted"})
    await _wait_until(lambda: cond.status("PROJ-42")["run"]["status"] == "done")
    assert "denied: /etc/hosts" in calls[1]["prompt"]
    assert "not permitted" in calls[1]["prompt"]


# ---------- stop / resume / unblock / start_or_queue / shutdown ----------


async def test_stop_cancels_run_writes_stop_file_and_signals_processes(
    isolated_home: Path,
    repo_cwd: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cond = Conductor()
    killed_sigs: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: killed_sigs.append((pid, int(sig))))

    async def _hanging(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        yield {"type": "system", "subtype": "init", "session_id": "hang-1"}
        await options["can_use_tool"]("ExitPlanMode", {"plan": "wait forever"}, {})
        yield {"type": "result", "subtype": "success", "result": "never"}

    cond.set_runner(_hanging)
    cond.start("PROJ-50", cwd=repo_cwd)
    await _wait_until(lambda: len(cond.status("PROJ-50")["run"]["pending"]) == 1)

    res = cond.stop(
        "PROJ-50",
        processes=[
            {"key": "PROJ-50", "pid": 99901, "descendants": [99902]},
            {"key": "PROJ-99", "pid": 99903, "descendants": []},
        ],
    )
    assert res == {"stopped": True, "killed": 2}
    assert (isolated_home / ".slipway" / "PROJ-50" / "STOP").is_file()
    assert killed_sigs == [(99902, int(signal.SIGTERM)), (99901, int(signal.SIGTERM))]

    await _wait_until(lambda: cond.status("PROJ-50")["run"]["status"] == "stopped")
    assert cond.status("PROJ-50")["run"]["pending"] == []
    assert ticket_lock.read("PROJ-50") is None


async def test_resume_and_unblock_workflows(isolated_home: Path, repo_cwd: Path) -> None:
    seed_ticket_state(isolated_home, "PROJ-51", stage="implement", extra={"blocked": "waiting on CI"})
    cond = Conductor()

    async def _quick(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        yield {"type": "result", "subtype": "success", "total_cost_usd": 0.01, "result": "ok"}

    cond.set_runner(_quick)
    cond.stop("PROJ-51")
    with pytest.raises(SlipwayError) as blocked_stop:
        cond.unblock("PROJ-51", cwd=repo_cwd)
    assert blocked_stop.value.code == 409

    cond.resume("PROJ-51", cwd=repo_cwd)
    assert not mod.is_stopped("PROJ-51")
    await _wait_until(lambda: cond.status("PROJ-51")["run"]["status"] == "done")

    cond.unblock("PROJ-51", cwd=repo_cwd)
    await _wait_until(lambda: cond.status("PROJ-51")["run"]["status"] == "done")
    assert read_state("PROJ-51")["blocked"] is None


async def test_start_or_queue_chains_next_run_after_success_only(repo_cwd: Path) -> None:
    cond = Conductor()
    gate = asyncio.Event()
    prompts: list[str] = []

    async def _runner(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        prompts.append(prompt)
        if len(prompts) == 1:
            await gate.wait()
        yield {"type": "result", "subtype": "success", "total_cost_usd": 0, "result": f"done {len(prompts)}"}

    cond.set_runner(_runner)
    first = cond.start_or_queue("PROJ-60", "", cwd=repo_cwd, reason="initial")
    assert first.get("queued") is not True

    queued = cond.start_or_queue("PROJ-60", "status", cwd=repo_cwd, reason="follow-up")
    assert queued["queued"] is True

    gate.set()
    await _wait_until(lambda: len(prompts) == 2 and cond.status("PROJ-60")["run"]["status"] == "done")
    assert prompts == ["/slipway PROJ-60", "/slipway PROJ-60 status"]


async def test_start_or_queue_does_not_chain_after_failure(repo_cwd: Path) -> None:
    cond = Conductor()
    gate = asyncio.Event()
    prompts: list[str] = []

    async def _failing(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        prompts.append(prompt)
        await gate.wait()
        yield {"type": "result", "subtype": "error_max_turns", "is_error": True, "result": ""}

    cond.set_runner(_failing)
    cond.start("PROJ-61", cwd=repo_cwd)
    cond.start_or_queue("PROJ-61", "status", cwd=repo_cwd)
    gate.set()
    await _wait_until(lambda: cond.status("PROJ-61")["run"]["status"] == "failed")
    await asyncio.sleep(0.05)
    assert prompts == ["/slipway PROJ-61"]


async def test_shutdown_stops_all_active_runs_and_releases_locks(
    repo_cwd: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cond = Conductor()
    killed: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: killed.append((pid, int(sig))))

    async def _never_ends(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        await asyncio.sleep(30)
        yield {}  # pragma: no cover

    cond.set_runner(_never_ends)
    cond.start("PROJ-70", cwd=repo_cwd)
    cond.start("PROJ-71", cwd=repo_cwd)
    await asyncio.sleep(0.02)

    res = await cond.shutdown(
        processes=[{"key": "PROJ-70", "pid": 88801, "descendants": [88802]}],
        grace_seconds=0,
    )
    assert res == {"runs": 2, "signalled": 2}
    assert cond.active_count() == 0
    assert ticket_lock.read("PROJ-70") is None
    assert ticket_lock.read("PROJ-71") is None
    assert (88802, int(signal.SIGTERM)) in killed
    assert (88801, int(signal.SIGTERM)) in killed


async def test_async_and_one_shot_event_listeners(repo_cwd: Path) -> None:
    cond = Conductor()
    async_events: list[str] = []
    oneshot_events: list[str] = []

    async def _async_cb(payload: dict[str, Any]) -> None:
        async_events.append(payload["event"])

    cond.add_event_listener(_async_cb)

    async def _quick(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        yield {"type": "system", "subtype": "init", "session_id": "ev-1"}
        yield {"type": "result", "subtype": "success", "total_cost_usd": 0, "result": "ok"}

    cond.set_runner(_quick)
    cond.start("PROJ-80", cwd=repo_cwd, on_event=lambda p: oneshot_events.append(p["event"]))
    await _wait_until(lambda: "run_ended" in async_events)
    assert oneshot_events == ["run_started", "session_init", "run_result", "run_ended"]

    cond.remove_event_listener(_async_cb)
    async_events.clear()
    cond.start("PROJ-81", cwd=repo_cwd)
    await _wait_until(lambda: cond.status("PROJ-81")["run"]["status"] == "done")
    assert async_events == []


@pytest.mark.parametrize("sub", ["status", "fix-review", "merge", "watch", "watch stop", "watch-tick"])
async def test_start_accepts_every_valid_subcommand(repo_cwd: Path, sub: str) -> None:
    cond = Conductor()
    seen_prompts: list[str] = []

    async def _quick(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        seen_prompts.append(prompt)
        yield {"type": "result", "subtype": "success", "total_cost_usd": 0.0, "result": "ok"}

    cond.set_runner(_quick)
    cond.start("PROJ-90", sub, cwd=repo_cwd)
    await _wait_until(lambda: cond.status("PROJ-90")["run"]["status"] == "done")
    assert seen_prompts == [f"/slipway PROJ-90 {sub}"]


def test_status_on_unknown_and_invalid_key() -> None:
    cond = Conductor()
    assert cond.status("PROJ-999") == {"stopped": False, "run": None}
    assert cond.status("not-a-key") == {"stopped": False, "run": None}


async def test_start_replaces_waiting_cursor_run_and_clears_waiting_json(
    isolated_home: Path,
    repo_cwd: Path,
) -> None:
    cond = Conductor()

    async def _ask(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        yield {"type": "system", "subtype": "init", "session_id": "cur-replace-1"}
        yield {"type": "ask", "questions": [{"question": "Q?", "header": "H", "options": []}]}

    cond.set_cursor_runner(_ask, runtime=lambda _k: "cursor", model=lambda _k: "sonnet")
    cond.start("PROJ-91", cwd=repo_cwd)
    await _wait_until(lambda: cond.status("PROJ-91")["run"]["status"] == "waiting")
    waiting_file = isolated_home / ".slipway" / "PROJ-91" / "waiting.json"
    assert waiting_file.is_file()

    async def _done(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        yield {"type": "result", "subtype": "success", "total_cost_usd": None, "result": "fresh"}

    cond.set_cursor_runner(_done, runtime=lambda _k: "cursor", model=lambda _k: "sonnet")
    cond.start("PROJ-91", cwd=repo_cwd)
    await _wait_until(lambda: cond.status("PROJ-91")["run"]["status"] == "done")
    assert not waiting_file.exists()


@pytest.mark.parametrize(
    ("tool_name", "tool_input"),
    [
        ("Edit", {"file_path": "/tmp/a.py", "old_string": "a", "new_string": "b"}),
        ("Write", {"file_path": "/tmp/b.py", "content": "hello"}),
        ("Read", {"file_path": "/tmp/c.py"}),
        ("CustomTool", {"foo": "bar"}),
    ],
)
async def test_can_use_tool_builds_permission_cards_for_various_tools(
    write_config: Any,
    repo_cwd: Path,
    tool_name: str,
    tool_input: dict[str, Any],
) -> None:
    write_config(autoApprove=False, repos=[{"name": "api", "path": str(repo_cwd)}])
    cond = Conductor()

    async def _runner(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        await options["can_use_tool"](tool_name, tool_input, {})
        yield {"type": "result", "subtype": "success", "result": "ok"}

    cond.set_runner(_runner)
    cond.start("PROJ-92", cwd=repo_cwd)
    await _wait_until(lambda: len(cond.status("PROJ-92")["run"]["pending"]) == 1)
    card = cond.status("PROJ-92")["run"]["pending"][0]
    assert card["kind"] == "permission" and card["toolName"] == tool_name
    cond.answer("PROJ-92", card["id"], {"allow": True})
    await _wait_until(lambda: cond.status("PROJ-92")["run"]["status"] == "done")


@pytest.mark.parametrize("bad_val", ["   ", []])
async def test_answer_rejects_blank_or_empty_question_answers(repo_cwd: Path, bad_val: Any) -> None:
    cond = Conductor()

    async def _runner(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        await options["can_use_tool"](
            "AskUserQuestion",
            {"questions": [{"question": "Pick one", "header": "P", "options": [{"label": "A"}]}]},
            {},
        )
        yield {"type": "result", "subtype": "success", "result": "ok"}

    cond.set_runner(_runner)
    cond.start("PROJ-93", cwd=repo_cwd)
    await _wait_until(lambda: len(cond.status("PROJ-93")["run"]["pending"]) == 1)
    cid = cond.status("PROJ-93")["run"]["pending"][0]["id"]
    with pytest.raises(SlipwayError) as err:
        cond.answer("PROJ-93", cid, {"answers": {"Pick one": bad_val}})
    assert err.value.code == 400
    cond.answer("PROJ-93", cid, {"answers": {"Pick one": "A"}})
    await _wait_until(lambda: cond.status("PROJ-93")["run"]["status"] == "done")


async def test_stop_clears_waiting_cursor_run(isolated_home: Path, repo_cwd: Path) -> None:
    cond = Conductor()

    async def _ask(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        yield {"type": "system", "subtype": "init", "session_id": "cur-stop-1"}
        yield {"type": "ask", "questions": [{"question": "Q?", "header": "H", "options": []}]}

    cond.set_cursor_runner(_ask, runtime=lambda _k: "cursor", model=lambda _k: "sonnet")
    cond.start("PROJ-94", cwd=repo_cwd)
    await _wait_until(lambda: cond.status("PROJ-94")["run"]["status"] == "waiting")
    cond.stop("PROJ-94")
    assert cond.status("PROJ-94")["run"]["status"] == "stopped"
    assert not (isolated_home / ".slipway" / "PROJ-94" / "waiting.json").exists()


def test_stop_resume_and_unblock_reject_bad_keys() -> None:
    cond = Conductor()
    for fn in (cond.stop, cond.resume, cond.unblock):
        with pytest.raises(SlipwayError) as err:
            fn("bad-key")
        assert err.value.code == 400


async def test_unblock_rejects_already_running_ticket_409(repo_cwd: Path) -> None:
    cond = Conductor()
    hold = asyncio.Event()

    async def _hold(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        await hold.wait()
        yield {"type": "result", "subtype": "success", "result": "ok"}

    cond.set_runner(_hold)
    cond.start("PROJ-95", cwd=repo_cwd)
    with pytest.raises(SlipwayError) as err:
        cond.unblock("PROJ-95", cwd=repo_cwd)
    assert err.value.code == 409
    hold.set()
    await _wait_until(lambda: cond.status("PROJ-95")["run"]["status"] == "done")


async def test_set_event_listener_replaces_existing_and_parse_empty_ps(repo_cwd: Path) -> None:
    assert mod.parse_ticket_processes("") == []
    assert mod.parse_ticket_processes("not a valid ps line\n") == []

    cond = Conductor()
    first: list[str] = []
    second: list[str] = []
    cond.set_event_listener(lambda e: first.append(e["event"]))
    cond.set_event_listener(lambda e: second.append(e["event"]))

    async def _quick(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        yield {"type": "result", "subtype": "success", "result": "ok"}

    cond.set_runner(_quick)
    cond.start("PROJ-96", cwd=repo_cwd)
    await _wait_until(lambda: cond.status("PROJ-96")["run"]["status"] == "done")
    assert first == []
    assert "run_ended" in second

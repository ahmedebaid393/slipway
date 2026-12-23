"""Tests for PydanticAI structured triage/risk assessment and Jira/GitHub ticket lookup."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from helpers_app import reset_app_singletons, write_fake_script
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from slipway.ai.models import DiffRiskAssessment, TicketItem, TicketTriageResult
from slipway.ai.triage import (
    assess_diff_risk,
    assess_diff_risk_deterministic,
    parse_tickets_deterministic,
    triage_tickets,
)
from slipway.runners import jira


@pytest.fixture(autouse=True)
def _clean_ai_and_jira(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    reset_app_singletons()
    yield
    reset_app_singletons()


def _output_model(payload: dict[str, Any]) -> FunctionModel:
    """Return a FunctionModel that emits a structured output tool call with `payload`."""

    def _responder(_messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        tool_name = info.output_tools[0].name
        return ModelResponse(parts=[ToolCallPart(tool_name=tool_name, args=payload)])

    return FunctionModel(_responder)


# ---------- Pydantic models ----------


def test_ticket_item_strips_and_clips_fields() -> None:
    item = TicketItem(
        key="  PROJ-42  ",
        type="  " + "X" * 60,
        status="",
        summary="Line one\n   line   two " + "Z" * 250,
    )
    assert item.key == "PROJ-42"
    assert len(item.type) == 40
    assert item.status == "Unknown"
    assert "\n" not in item.summary
    assert len(item.summary) == 200


# ---------- Deterministic ticket parsing & AI triage ----------


def test_parse_tickets_deterministic_tsv_filters_and_caps_at_25() -> None:
    lines = [
        "noise line without tabs",
        "OTHER-1\tBug\tOpen\tWrong project",
        "PROJ-10\tStory\tIn Progress\tBuild local console",
        "PROJ-11\tBug\tTo Do\t\t",  # empty summary
    ] + [f"PROJ-{100 + i}\tTask\tTo Do\tTicket {i}" for i in range(30)]

    res = parse_tickets_deterministic("\n".join(lines), project="PROJ")
    assert res.source == "deterministic"
    assert len(res.tickets) == 25
    assert res.tickets[0].key == "PROJ-10"
    assert res.tickets[0].summary == "Build local console"
    assert "25 open tickets in PROJ" in res.summary


def test_parse_tickets_deterministic_from_dicts_and_github_items() -> None:
    raw = [
        {"number": 7, "title": "Fix login redirect", "labels": [{"name": "bug"}], "state": "OPEN"},
        {"key": "GH-8", "summary": "Add dark mode", "type": "Feature", "status": "OPEN"},
        {"number": 9, "title": "", "state": "OPEN"},  # skipped (empty summary)
        "not-a-dict",
    ]
    res = parse_tickets_deterministic(raw, project="GH")
    assert [t.key for t in res.tickets] == ["GH-7", "GH-8"]
    assert res.tickets[0].type == "bug"
    assert res.tickets[1].summary == "Add dark mode"


async def test_triage_tickets_falls_back_deterministically_without_api_key() -> None:
    raw = "PROJ-1\tStory\tTo Do\tAdd health endpoint\n"
    res = await triage_tickets(raw, project="PROJ")
    assert res.source == "deterministic"
    assert len(res.tickets) == 1
    assert res.tickets[0].key == "PROJ-1"


async def test_triage_tickets_with_test_model_preserves_valid_tickets() -> None:
    raw = "PROJ-101\tStory\tTo Do\tImplement telemetry hub\nPROJ-102\tBug\tIn Progress\tFix PTY resize\n"
    res = await triage_tickets(raw, project="PROJ", model=TestModel())
    assert isinstance(res, TicketTriageResult)
    assert res.source == "ai"
    # TestModel produces synthetic keys like "a"; triage_tickets falls back to valid deterministic items
    assert [t.key for t in res.tickets] == ["PROJ-101", "PROJ-102"]


async def test_triage_tickets_with_function_model_uses_ai_structured_output() -> None:
    model = _output_model(
        {
            "tickets": [
                {"key": "PROJ-55", "type": "Bug", "status": "In Progress", "summary": "Normalized summary"},
                {"key": "EVIL-99", "type": "Bug", "status": "Open", "summary": "Should be filtered out"},
            ],
            "summary": "One active bug in PROJ.",
            "source": "ai",
        }
    )
    res = await triage_tickets("PROJ-55\tBug\tIn Progress\tRaw bug\n", project="PROJ", model=model)
    assert res.source == "ai"
    assert [t.key for t in res.tickets] == ["PROJ-55"]
    assert res.tickets[0].summary == "Normalized summary"
    assert res.summary == "One active bug in PROJ."


async def test_triage_tickets_handles_model_error_with_deterministic_fallback() -> None:
    def _boom(_msgs: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        raise RuntimeError("simulated model outage")

    res = await triage_tickets(
        "PROJ-7\tTask\tTo Do\tKeep going\n",
        project="PROJ",
        model=FunctionModel(_boom),
    )
    assert res.source == "deterministic"
    assert [t.key for t in res.tickets] == ["PROJ-7"]


# ---------- Diff risk assessment & floor invariant ----------


def test_assess_diff_risk_deterministic_tiers() -> None:
    empty = assess_diff_risk_deterministic([])
    assert empty.tier == "Automated"

    docs_only = assess_diff_risk_deterministic(["README.md", "docs/guide.md", "tests/test_app.py"])
    assert docs_only.tier == "Automated"

    standard = assess_diff_risk_deterministic(
        {
            "repo": "api",
            "mode": "branch",
            "stats": {"files": 1, "additions": 12, "deletions": 2},
            "files": [{"path": "src/orders/service.py", "status": "modified", "additions": 12, "deletions": 2}],
        }
    )
    assert standard.tier == "Attested"

    sensitive_diff = (
        "diff --git a/src/auth/token.py b/src/auth/token.py\n"
        "+++ b/src/auth/token.py\n"
        "@@ -1 +1 @@\n+pass\n"
    )
    reviewed = assess_diff_risk_deterministic(sensitive_diff)
    assert reviewed.tier == "Reviewed"
    assert "src/auth/token.py" in reviewed.high_risk_paths


async def test_assess_diff_risk_deterministic_when_no_key_or_use_ai_false() -> None:
    res_no_key = await assess_diff_risk(["src/app.py"])
    assert res_no_key.source == "deterministic"
    assert res_no_key.tier == "Attested"

    res_disabled = await assess_diff_risk(["src/app.py"], model=TestModel(), use_ai=False)
    assert res_disabled.source == "deterministic"


async def test_assess_diff_risk_with_test_model() -> None:
    res = await assess_diff_risk(["README.md"], model=TestModel())
    assert isinstance(res, DiffRiskAssessment)
    assert res.source == "ai"
    assert res.tier in ("Automated", "Attested", "Reviewed")


async def test_assess_diff_risk_floor_invariant_never_downgrades_reviewed() -> None:
    downgrade_model = _output_model(
        {
            "tier": "Automated",
            "summary": "Looks harmless!",
            "reasons": ["model tried to downgrade"],
            "high_risk_paths": [],
            "source": "ai",
        }
    )
    res = await assess_diff_risk(
        ["db/migrations/0042_drop_idx.sql", "src/auth/permissions.py"],
        model=downgrade_model,
    )
    assert res.source == "ai"
    assert res.tier == "Reviewed"
    assert "db/migrations/0042_drop_idx.sql" in res.high_risk_paths
    assert "src/auth/permissions.py" in res.high_risk_paths


async def test_assess_diff_risk_floor_invariant_never_downgrades_attested_but_allows_upgrade() -> None:
    downgrade_model = _output_model(
        {
            "tier": "Automated",
            "summary": "Just a helper change",
            "reasons": ["simple"],
            "high_risk_paths": [],
            "source": "ai",
        }
    )
    res_attested = await assess_diff_risk(["src/billing/calc.py"], model=downgrade_model)
    assert res_attested.tier == "Attested"

    upgrade_model = _output_model(
        {
            "tier": "Reviewed",
            "summary": "Touches payment calculation logic",
            "reasons": ["financial logic"],
            "high_risk_paths": ["src/billing/calc.py"],
            "source": "ai",
        }
    )
    res_upgraded = await assess_diff_risk(["src/billing/calc.py"], model=upgrade_model)
    assert res_upgraded.tier == "Reviewed"
    assert "src/billing/calc.py" in res_upgraded.high_risk_paths


# ---------- slipway.runners.jira ----------


def test_jira_jql_and_query_description(write_config: Any) -> None:
    write_config(tracker={"type": "jira", "jira": {"project": "ENG", "site": "x.atlassian.net"}})
    assert "project = ENG" in jira.jql()
    assert jira.query_description() == jira.jql("ENG")

    write_config(tracker={"type": "github", "github": {"repo": "acme/web"}})
    assert jira.query_description() == "gh issue list --repo acme/web --assignee @me --state open"


def test_jira_parsers_jira_lines_and_gh_issues(write_config: Any) -> None:
    write_config(tracker={"type": "jira", "jira": {"project": "PROJ", "site": "x.atlassian.net"}})
    parsed = jira.parse_jira_lines(
        "PROJ-1\tStory\tTo Do\tFirst ticket\n"
        "NOPE-2\tBug\tOpen\tIgnored\n"
        "PROJ-2\tBug\tIn Progress\tSecond\twith tab\n"
    )
    assert [p["key"] for p in parsed] == ["PROJ-1", "PROJ-2"]
    assert parsed[1]["summary"] == "Second with tab"

    gh_parsed = jira.parse_gh_issues(
        json.dumps([{"number": 12, "title": "Ship v1", "labels": [{"name": "enhancement"}], "state": "OPEN"}])
    )
    assert gh_parsed == [{"key": "GH-12", "type": "enhancement", "status": "OPEN", "summary": "Ship v1"}]

    with pytest.raises(RuntimeError, match="could not read the gh answer"):
        jira.parse_gh_issues("{not valid json")


async def test_jira_only_the_search_hook_forces_jql_and_denies_other_tools(write_config: Any) -> None:
    write_config(tracker={"type": "jira", "jira": {"project": "ENG", "site": "x.atlassian.net"}})
    allow = await jira.only_the_search(
        {"tool_name": jira.TOOL, "tool_input": {"jql": "DELETE ALL", "cloudId": "abc"}}
    )
    out = allow["hookSpecificOutput"]
    assert out["permissionDecision"] == "allow"
    assert out["updatedInput"]["jql"] == jira.jql("ENG")
    assert out["updatedInput"]["maxResults"] == 25
    assert out["updatedInput"]["cloudId"] == "abc"

    deny = await jira.only_the_search(
        {"tool_name": "mcp__atlassian__editJiraIssue", "tool_input": {"issueId": "ENG-1"}}
    )
    assert deny["hookSpecificOutput"]["permissionDecision"] == "deny"


async def test_jira_my_tickets_claude_runner_and_10_min_cache(write_config: Any) -> None:
    write_config(tracker={"type": "jira", "jira": {"project": "PROJ", "site": "x.atlassian.net"}})
    calls: list[dict[str, Any]] = []

    async def _fake_runner(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        calls.append({"prompt": prompt, "options": options})
        # Exercise can_use_tool as well
        allowed = await options["can_use_tool"](jira.TOOL, {"jql": "spoofed"}, None)
        denied = await options["can_use_tool"]("Bash", {"command": "id"}, None)
        assert getattr(allowed, "updated_input", None) or allowed.get("behavior") == "allow"
        assert getattr(denied, "message", None) or denied.get("behavior") == "deny"
        yield {
            "type": "result",
            "subtype": "success",
            "result": f"PROJ-{len(calls)}\tStory\tTo Do\tTicket call {len(calls)}\n",
        }

    jira.set_runner(_fake_runner)

    t1 = await jira.my_tickets(now=1000.0)
    assert [t["key"] for t in t1] == ["PROJ-1"]
    assert len(calls) == 1
    assert calls[0]["options"]["tools"] == []

    # Within 10-min TTL -> served from cache
    t2 = await jira.my_tickets(now=1599.0)
    assert t2 == t1
    assert len(calls) == 1

    # Explicit refresh bypasses cache
    t3 = await jira.my_tickets(refresh=True, now=1599.0)
    assert [t["key"] for t in t3] == ["PROJ-2"]
    assert len(calls) == 2

    # Past 10-min TTL -> refetches
    t4 = await jira.my_tickets(now=2300.0)
    assert [t["key"] for t in t4] == ["PROJ-3"]
    assert len(calls) == 3


async def test_jira_my_tickets_handles_empty_and_clears_cache_on_error(write_config: Any) -> None:
    write_config(tracker={"type": "jira", "jira": {"project": "PROJ", "site": "x.atlassian.net"}})
    attempt = 0

    async def _flaky(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        nonlocal attempt
        attempt += 1
        if attempt == 1:
            yield {"type": "result", "subtype": "error_max_turns", "result": ""}
            return
        yield {"type": "result", "subtype": "success", "result": "No tickets assigned to you."}

    jira.set_runner(_flaky)
    with pytest.raises(RuntimeError, match="error_max_turns"):
        await jira.my_tickets(now=100.0)

    # Error should have cleared cache so retry succeeds
    empty = await jira.my_tickets(now=101.0)
    assert empty == []
    assert attempt == 2


async def test_jira_my_tickets_raises_on_unparseable_output(write_config: Any) -> None:
    write_config(tracker={"type": "jira", "jira": {"project": "PROJ", "site": "x.atlassian.net"}})

    async def _garbage(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        yield {"type": "result", "subtype": "success", "result": "Here is some prose without TSV rows."}

    jira.set_runner(_garbage)
    with pytest.raises(RuntimeError, match="could not read the Jira answer"):
        await jira.my_tickets(now=200.0)


async def test_jira_github_missing_repo_and_nonzero_exit_raise(
    write_config: Any,
    tmp_path: Path,
) -> None:
    write_config(tracker={"type": "github", "github": {"repo": ""}})
    with pytest.raises(RuntimeError, match="tracker.github.repo"):
        await jira.my_tickets(now=300.0)

    write_config(tracker={"type": "github", "github": {"repo": "acme/slipway"}})
    bad_gh = write_fake_script(
        tmp_path / "bin" / "gh-fail",
        "import sys; print('auth required', file=sys.stderr); sys.exit(1)\n",
    )
    jira.set_gh(str(bad_gh))
    with pytest.raises(RuntimeError, match="auth required"):
        await jira.my_tickets(now=301.0)


async def test_jira_my_tickets_github_tracker(write_config: Any, tmp_path: Path) -> None:
    write_config(tracker={"type": "github", "github": {"repo": "acme/slipway"}})
    fake_gh = write_fake_script(
        tmp_path / "bin" / "gh",
        """
import json, sys
assert sys.argv[1:3] == ["issue", "list"]
print(json.dumps([
    {"number": 42, "title": "Add diff viewer", "labels": [{"name": "feature"}], "state": "OPEN"},
    {"number": 43, "title": "Fix flaky ws", "labels": [], "state": "OPEN"},
]))
""",
    )
    jira.set_gh(str(fake_gh))
    tickets = await jira.my_tickets(now=500.0)
    assert [t["key"] for t in tickets] == ["GH-42", "GH-43"]
    assert tickets[0]["type"] == "feature"
    assert tickets[1]["type"] == "Issue"


async def test_jira_my_tickets_cursor_lookup_locks_down_workspace(
    isolated_home: Path,
    write_config: Any,
    tmp_path: Path,
) -> None:
    write_config(tracker={"type": "jira", "jira": {"project": "PROJ", "site": "x.atlassian.net"}})
    fake_agent = write_fake_script(
        tmp_path / "bin" / "agent",
        """
import json, sys
assert "--mode" in sys.argv and "ask" in sys.argv
print(json.dumps({
    "subtype": "success",
    "is_error": False,
    "result": "PROJ-77\\tTask\\tTo Do\\tFetched via Cursor",
}))
""",
    )
    jira.set_cursor(runtime=lambda: "cursor", bin_path=str(fake_agent))
    tickets = await jira.my_tickets(now=100.0)
    assert tickets == [{"key": "PROJ-77", "type": "Task", "status": "To Do", "summary": "Fetched via Cursor"}]

    cli_json = json.loads((isolated_home / ".slipway" / "jira-lookup" / ".cursor" / "cli.json").read_text())
    assert "Shell(*)" in cli_json["permissions"]["deny"]
    assert "Write(**)" in cli_json["permissions"]["deny"]
    assert "Mcp(atlassian:searchJiraIssuesUsingJql)" in cli_json["permissions"]["allow"]

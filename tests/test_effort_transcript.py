"""Tests for slipway.transcript (incremental Claude/Cursor parsing & tool descriptions) and slipway.effort."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from slipway import effort as effort_mod
from slipway import transcript as tr_mod


def _write_lines(path: Path, records: list[dict[str, Any] | str], *, append: bool = False) -> None:
    mode = "a" if append else "w"
    with path.open(mode, encoding="utf-8") as f:
        for rec in records:
            line = rec if isinstance(rec, str) else json.dumps(rec)
            f.write(line + "\n")


# =============================================================================
# transcript.py: incremental byte-offset Claude JSONL reader
# =============================================================================

def test_transcript_claude_incremental_and_truncation(isolated_home: Path, write_config: Any) -> None:
    write_config()
    p = isolated_home / "session.jsonl"
    assert tr_mod.read_transcript(p) is None

    # First batch: title, queue-operation, user slash command, assistant with tokens & tool_use
    _write_lines(
        p,
        [
            {"type": "ai-title", "aiTitle": "Fix OAuth bug", "timestamp": "2026-01-01T10:00:00Z"},
            {
                "type": "queue-operation",
                "operation": "enqueue",
                "content": "/slipway PROJ-100 implement",
                "cwd": "/repo/api",
                "sessionId": "sess-1",
                "timestamp": "2026-01-01T10:00:01Z",
            },
            {
                "type": "user",
                "timestamp": "2026-01-01T10:00:02Z",
                "message": {"content": "<local-command>ignored</local-command>"},
            },
            {
                "type": "assistant",
                "timestamp": "2026-01-01T10:00:05Z",
                "message": {
                    "id": "msg_1",
                    "model": "claude-sonnet-4-6",
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": 50,
                        "cache_read_input_tokens": 200,
                        "cache_creation_input_tokens": 25,
                    },
                    "content": [
                        {"type": "text", "text": "Checking git status."},
                        {
                            "type": "tool_use",
                            "id": "tu_1",
                            "name": "Bash",
                            "input": {"command": "git status"},
                        },
                        {
                            "type": "tool_use",
                            "id": "tu_2",
                            "name": "TodoWrite",
                            "input": {
                                "todos": [
                                    {"content": "Step 1", "status": "completed"},
                                    {"content": "Step 2", "status": "in_progress"},
                                ]
                            },
                        },
                        {
                            "type": "tool_use",
                            "id": "tu_3",
                            "name": "Skill",
                            "input": {"skill": "slipway", "args": "PROJ-200"},
                        },
                    ],
                },
            },
            # Duplicate msg_1 should NOT double-count tokens or turns
            {
                "type": "assistant",
                "timestamp": "2026-01-01T10:00:06Z",
                "message": {
                    "id": "msg_1",
                    "model": "claude-sonnet-4-6",
                    "usage": {"input_tokens": 999, "output_tokens": 999},
                    "content": [],
                },
            },
            "not valid json line",
        ],
    )

    t1 = tr_mod.read_transcript(p)
    assert t1 is not None
    assert t1["title"] == "Fix OAuth bug"
    assert t1["sessionId"] == "sess-1"
    assert t1["cwd"] == "/repo/api"
    assert t1["model"] == "claude-sonnet-4-6"
    assert "PROJ-100" in t1["keys"]
    assert "PROJ-200" in t1["mentions"]
    assert t1["busy"] is True
    assert t1["counts"] == {"tools": 3, "errors": 0, "turns": 1}
    assert t1["tokens"] == {"input": 100, "output": 50, "cacheRead": 200, "cacheWrite": 25}
    assert len(t1["todos"]) == 2
    assert t1["lastSay"] == "Checking git status."

    # Append a partial line (no trailing newline) -> buffered, not lost
    with p.open("a", encoding="utf-8") as f:
        part = json.dumps({
            "type": "user",
            "timestamp": "2026-01-01T10:00:10Z",
            "message": {
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "tu_1",
                        "is_error": True,
                        "content": [{"type": "text", "text": "fatal: bad"}, {"type": "image"}],
                    }
                ]
            },
        })
        f.write(part[:25])
    t_mid = tr_mod.read_transcript(p)
    assert t_mid["counts"]["errors"] == 0

    # Complete the line + append task-notification and final assistant say
    with p.open("a", encoding="utf-8") as f:
        f.write(part[25:] + "\n")
    _write_lines(
        p,
        [
            {
                "type": "user",
                "timestamp": "2026-01-01T10:00:12Z",
                "message": {"content": "<task-notification><status>completed</status><summary>tests green</summary></task-notification>"},
            },
            {
                "type": "assistant",
                "timestamp": "2026-01-01T10:00:15Z",
                "message": {
                    "id": "msg_2",
                    "model": "<synthetic>",
                    "content": [{"type": "text", "text": "All done."}],
                },
            },
            {
                "type": "user",
                "timestamp": "2026-01-01T10:00:16Z",
                "message": {"content": "[Request interrupted by user]"},
            },
        ],
        append=True,
    )

    t2 = tr_mod.read_transcript(p)
    assert t2["counts"]["errors"] == 1
    assert t2["counts"]["turns"] == 2
    assert t2["toolIndex"]["tu_1"]["result"]["isError"] is True
    assert "[image]" in t2["toolIndex"]["tu_1"]["result"]["text"]
    assert any(e["kind"] == "system" and "tests green" in e["text"] for e in t2["events"])
    assert t2["model"] == "claude-sonnet-4-6"  # <synthetic> did not overwrite model
    assert t2["busy"] is False

    # Shrinking/truncating the file resets incremental offset cleanly
    _write_lines(
        p,
        [
            {
                "type": "user",
                "timestamp": "2026-01-02T00:00:00Z",
                "sessionId": "sess-reset",
                "message": {"content": "<command-name>/slipway</command-name><command-args>PROJ-300</command-args>"},
            }
        ],
    )
    t3 = tr_mod.read_transcript(p)
    assert t3["sessionId"] == "sess-reset"
    assert t3["counts"]["turns"] == 0
    assert "PROJ-300" in t3["keys"]


# =============================================================================
# transcript.py: Cursor NDJSON translation
# =============================================================================

def test_transcript_cursor_ndjson(isolated_home: Path) -> None:
    p = isolated_home / "cursor-run.ndjson"
    _write_lines(
        p,
        [
            {
                "type": "system",
                "subtype": "init",
                "session_id": "cur-1",
                "cwd": "/work/api",
                "model": "gemini-4-carbon",
                "timestamp_ms": 1700000000000,
            },
            {
                "type": "user",
                "session_id": "cur-1",
                "timestamp_ms": 1700000001000,
                "message": {"content": "Fix failing test"},
            },
            {
                "type": "tool_call",
                "subtype": "started",
                "call_id": "c1",
                "timestamp_ms": 1700000002000,
                "tool_call": {"shellToolCall": {"args": {"command": "pytest -q"}}},
            },
            {
                "type": "tool_call",
                "subtype": "completed",
                "call_id": "c1",
                "timestamp_ms": 1700000003000,
                "tool_call": {
                    "shellToolCall": {
                        "result": {"success": {"exitCode": 1, "stdout": "", "stderr": "1 failed"}}
                    }
                },
            },
            {
                "type": "tool_call",
                "subtype": "started",
                "call_id": "c2",
                "timestamp_ms": 1700000004000,
                "tool_call": {
                    "mcpToolCall": {
                        "args": {"name": "atlassian-getJiraIssue", "args": {"issueIdOrKey": "PROJ-1"}}
                    }
                },
            },
            {
                "type": "tool_call",
                "subtype": "completed",
                "call_id": "c2",
                "timestamp_ms": 1700000005000,
                "tool_call": {
                    "mcpToolCall": {"result": {"rejected": {"reason": "sandbox"}}}
                },
            },
            {
                "type": "result",
                "session_id": "cur-1",
                "timestamp_ms": 1700000006000,
            },
        ],
    )
    t = tr_mod.read_transcript(p)
    assert t is not None
    assert t["sessionId"] == "cur-1"
    assert t["model"] == "gemini-4-carbon"
    assert t["cwd"] == "/work/api"
    assert t["counts"]["tools"] == 2
    assert t["counts"]["errors"] == 2
    assert t["toolIndex"]["c1"]["name"] == "Bash"
    assert t["toolIndex"]["c1"]["result"] == {"isError": True, "text": "1 failed"}
    assert t["toolIndex"]["c2"]["name"] == "mcp__atlassian__getJiraIssue"
    assert "refused: sandbox" in t["toolIndex"]["c2"]["result"]["text"]
    assert t["busy"] is False


# =============================================================================
# transcript.py: describe() tool formatting
# =============================================================================

@pytest.mark.parametrize(
    ("name", "tin", "cwd", "exp_verb", "exp_summary_sub"),
    [
        ("Bash", {"command": "pytest -q", "description": "Run tests"}, "/w", "Ran", "Run tests"),
        ("Bash", {"command": "echo hi\necho bye"}, "/w", "Ran", "echo hi"),
        ("Read", {"file_path": "/w/src/a.py"}, "/w", "Read", "src/a.py"),
        ("Edit", {"file_path": "/w/src/a.py", "old_string": "a", "new_string": "b"}, "/w", "Edited", "src/a.py"),
        ("MultiEdit", {"file_path": "/w/src/a.py", "edits": [{"old_string": "1", "new_string": "2"}, {"old_string": "3", "new_string": "4"}]}, "/w", "Edited", "2 changes"),
        ("Write", {"file_path": "/w/new.py", "content": "a\nb\nc"}, "/w", "Wrote", "3 lines"),
        ("NotebookEdit", {"notebook_path": "/w/nb.ipynb", "new_source": "x=1"}, "/w", "Edited", "nb.ipynb"),
        ("Grep", {"pattern": "TODO", "path": "/w/src", "glob": "*.py"}, "/w", "Searched", '"TODO" in src (*.py)'),
        ("Glob", {"pattern": "**/*.ts", "path": "/w/web"}, "/w", "Listed", "**/*.ts in web"),
        ("TodoWrite", {"todos": [{"content": "A", "status": "completed"}, {"content": "B", "status": "in_progress"}]}, "/w", "Planned", "1/2 done · now: B"),
        ("Agent", {"subagent_type": "reviewer", "description": "Check PR", "prompt": "review"}, "/w", "Delegated", "reviewer: Check PR"),
        ("Task", {"subagent_type": "coder", "description": "Fix bug", "prompt": "fix"}, "/w", "Delegated", "coder: Fix bug"),
        ("Skill", {"skill": "slipway", "args": "PROJ-1"}, "/w", "Skill", "/slipway PROJ-1"),
        ("WebFetch", {"url": "https://example.com", "prompt": "read"}, "/w", "Fetched", "https://example.com"),
        ("WebSearch", {"query": "pytest fixtures"}, "/w", "Searched", '"pytest fixtures"'),
        ("AskUserQuestion", {"questions": [{"question": "Ship it?"}, {"question": "Target?"}]}, "/w", "Asked", "Ship it? · Target?"),
        ("mcp__atlassian__getJiraIssue", {"issueIdOrKey": "PROJ-9"}, "/w", "Jira", "getJiraIssue PROJ-9"),
        ("mcp__github__listPulls", {"repo": "o/r"}, "/w", "Tool", "github · listPulls"),
        ("CustomTool", {"k": "v"}, "/w", "Tool", "CustomTool"),
    ],
)
def test_describe_tools(
    name: str, tin: dict[str, Any], cwd: str, exp_verb: str, exp_summary_sub: str
) -> None:
    d = tr_mod.describe(name, tin, cwd)
    assert d["verb"] == exp_verb
    assert exp_summary_sub in d["summary"]


def test_describe_home_tilde_shortening(isolated_home: Path) -> None:
    target = str(isolated_home / ".slipway" / "PROJ-1" / "refined.md")
    d = tr_mod.describe("Read", {"file_path": target}, cwd="/other")
    assert d["summary"] == "~/.slipway/PROJ-1/refined.md"


# =============================================================================
# effort.py: role_group, learn_rates, ticket_effort, active time
# =============================================================================

@pytest.mark.parametrize(
    ("role", "expected"),
    [
        ("implementer", "build"),
        ("implementer-api", "build"),
        ("fixer", "build"),
        ("code-review", "review"),
        ("security-review", "review"),
        ("slipway-reviewer", "review"),
        ("slipway-verifier", "review"),
        ("coordinator", "coord"),
        ("planner", "coord"),
        (None, "coord"),
    ],
)
def test_role_group(role: str | None, expected: str) -> None:
    assert effort_mod.role_group(role) == expected


def test_learn_rates_median_and_weighting() -> None:
    # Weighted tokens: 100*1 + 20*5 + 200*0.05 + 40*1.25 = 100 + 100 + 10 + 50 = 260
    r1 = {
        "modelUsage": {
            "sonnet": {
                "inputTokens": 100,
                "outputTokens": 20,
                "cacheReadInputTokens": 200,
                "cacheCreationInputTokens": 40,
                "costUSD": 2.60,  # rate = 0.01
            }
        }
    }
    r2 = {
        "modelUsage": {
            "sonnet": {
                "inputTokens": 100,
                "outputTokens": 0,
                "cacheReadInputTokens": 0,
                "cacheCreationInputTokens": 0,
                "costUSD": 3.00,  # rate = 0.03
            }
        }
    }
    r3 = {
        "modelUsage": {
            "sonnet": {
                "inputTokens": 100,
                "outputTokens": 0,
                "cacheReadInputTokens": 0,
                "cacheCreationInputTokens": 0,
                "costUSD": 2.00,  # rate = 0.02 (median!)
            },
            "ignored": {"inputTokens": 0, "costUSD": 0},
        }
    }
    rates = effort_mod.learn_rates([r1, r2, r3, None, {}])
    assert pytest.approx(rates["sonnet"], rel=1e-9) == 0.02
    assert "ignored" not in rates


def test_ticket_effort_breakdown_rates_window_and_idle_gaps() -> None:
    t0 = 1_700_000_000_000.0
    m1 = 60_000.0  # 1 minute
    # Idle gap is 10 minutes (600_000 ms)
    rates = {"claude-opus-4-6": 0.001}

    agents = [
        # Coordinator: one usage inside window (priced), one outside window (excluded)
        {
            "kind": "coordinator",
            "role": "coordinator",
            "model": "claude-opus-4-6",
            "t": {
                "usage": [
                    {"ms": t0 - 5 * m1, "model": "claude-opus-4-6", "input": 1000, "output": 0, "cacheRead": 0, "cacheWrite": 0},
                    {"ms": t0 + 2 * m1, "model": "claude-opus-4-6", "input": 500, "output": 100, "cacheRead": 0, "cacheWrite": 0},
                ],
                "activity": [t0, t0 + 2 * m1, t0 + 20 * m1, t0 + 23 * m1],  # 2m active, 18m idle (>10m), 3m active
            },
        },
        # Headless implementer with exact cost
        {
            "kind": "headless",
            "role": "implementer",
            "model": "claude-sonnet-4-6",
            "result": {"cost": 1.50},
            "t": {
                "tokens": {"input": 2000, "output": 400, "cacheRead": 0, "cacheWrite": 0},
                "activity": [t0 + 20 * m1, t0 + 25 * m1],  # +2m past 23m -> active = 2m + 5m = 7m
            },
        },
        # Covered subagent (cost = 0, rateSource = covered)
        {
            "kind": "subagent",
            "role": "code-review",
            "coveredByParent": True,
            "t": {"usage": [{"ms": t0 + 21 * m1, "model": "claude-opus-4-6", "input": 100, "output": 10}]},
        },
        # Unpriced model review agent
        {
            "kind": "headless",
            "role": "security-review",
            "t": {
                "usage": [
                    {"ms": t0 + 22 * m1, "model": "unknown-model", "input": 300, "output": 50, "cacheRead": 10, "cacheWrite": 0}
                ],
                "activity": [t0 + 22 * m1],
            },
        },
        # Agent with no usage and no exact cost -> rateSource = none
        {
            "kind": "subagent",
            "role": "planner",
            "t": {},
        },
    ]

    log_times = [t0, t0 + 25 * m1]
    res = effort_mod.ticket_effort(agents, log_times, rates)

    assert res["agents"] == {"total": 5, "coordinator": 1, "headless": 2, "subagents": 2}
    # Coordinator weighted = 500*1 + 100*5 = 1000; cost = 1000 * 0.001 = 1.0
    assert pytest.approx(res["cost"]["exact"]) == 1.50
    assert pytest.approx(res["cost"]["estimated"]) == 1.00
    assert pytest.approx(res["cost"]["total"]) == 2.50
    assert res["cost"]["unpriced"] == {"unknown-model": 360}
    assert res["spendByGroup"] == res["cost"]["byGroup"]
    assert pytest.approx(res["spendByGroup"]["build"]) == 1.50
    assert pytest.approx(res["spendByGroup"]["coord"]) == 1.00
    assert pytest.approx(res["spendByGroup"]["review"]) == 0.0

    # Per-run breakdown
    assert [r["rateSource"] for r in res["runs"]] == ["learned", "exact", "covered", "unpriced", "none"]
    assert res["runs"][0]["tokens"] == {"input": 500, "output": 100, "cacheRead": 0, "cacheWrite": 0}
    assert res["runs"][1]["group"] == "build"

    # Active time: sorted timestamps inside [t0, t0+25m]:
    # [t0, t0, t0+2m, t0+20m, t0+20m, t0+22m, t0+23m, t0+25m, t0+25m]
    # Gaps <= 10m: 2m + 2m + 1m + 2m = 7m = 420_000 ms (18m gap excluded!)
    assert res["time"]["activeMs"] == int(7 * m1)
    assert res["time"]["spanMs"] == int(25 * m1)
    assert res["time"]["idleGapMs"] == effort_mod.IDLE_GAP_MS
    assert res["time"]["startedAt"] is not None and res["time"]["endedAt"] is not None


@pytest.mark.parametrize(
    ("cursor_kind", "args", "exp_name"),
    [
        ("shellToolCall", {"command": "ls"}, "Bash"),
        ("readToolCall", {"path": "a.py"}, "Read"),
        ("editToolCall", {"path": "a.py", "fileText": "x"}, "Write"),
        ("writeToolCall", {"path": "a.py", "content": "x"}, "Write"),
        ("deleteToolCall", {"path": "a.py"}, "Write"),
        ("grepToolCall", {"pattern": "foo", "path": "src"}, "Grep"),
        ("globToolCall", {"globPattern": "*.py", "targetDirectory": "src"}, "Glob"),
        ("askQuestionToolCall", {"questions": [{"prompt": "Q?"}]}, "AskUserQuestion"),
        ("taskToolCall", {"description": "d", "prompt": "p", "subagentType": "t"}, "Task"),
        ("customToolCall", {"a": 1}, "custom"),
    ],
)
def test_cursor_tool_mapping_parametrized(
    isolated_home: Path, cursor_kind: str, args: dict[str, Any], exp_name: str
) -> None:
    p = isolated_home / f"{cursor_kind}.ndjson"
    _write_lines(
        p,
        [
            {
                "type": "tool_call",
                "subtype": "started",
                "call_id": "id1",
                "timestamp_ms": 1700000000000,
                "tool_call": {cursor_kind: {"args": args}},
            }
        ],
    )
    t = tr_mod.read_transcript(p)
    assert t is not None and t["toolIndex"]["id1"]["name"] == exp_name


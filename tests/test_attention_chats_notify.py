"""Tests for slipway.attention, slipway.readonly, slipway.notify, and slipway.chats."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from slipway import attention as attn_mod
from slipway import chats as chats_mod
from slipway import notify as notify_mod
from slipway import readonly as ro_mod
from slipway.chats import claude as claude_chats
from slipway.chats import cursor_ide as cursor_chats

# =============================================================================
# attention.py: rules, level ordering, and headlines
# =============================================================================

def test_attention_emergency_brake_control_and_sorting() -> None:
    now_ms = 1_700_000_000_000.0
    ticket: dict[str, Any] = {
        "key": "PROJ-1",
        "stage": "implement",
        "control": {
            "stopped": True,
            "run": {
                "runtime": "cursor",
                "status": "failed",
                "error": "boom",
                "endedAt": "2026-01-01T00:00:00Z",
                "pending": [
                    {"kind": "question", "questions": [{"question": "Use Redis?"}], "at": "2026-01-01T00:00:00Z"},
                    {"kind": "plan", "at": "2026-01-01T00:00:00Z"},
                    {"kind": "tool", "verb": "Ran", "summary": "npm test", "at": "2026-01-01T00:00:00Z"},
                ],
            },
        },
        "blocked": {"stage": "review", "repo": "api", "reason": "round limit: review"},
        "guard": [
            {"decision": "deny", "reason": "force push", "ts": "2023-11-14T22:00:00Z"},  # recent (<24h before now_ms)
        ],
        "work": {
            "api": {"git": {"uncommitted": [{"file": "a.py"}, {"file": "b.py"}]}},
        },
    }
    items = attn_mod.ticket_attention(ticket, stop=True, now_ms=now_ms)
    levels = [i["level"] for i in items]
    # Sorted strictly by LEVEL_ORDER
    order_idx = [attn_mod.LEVEL_ORDER.index(lvl) for lvl in levels]
    assert order_idx == sorted(order_idx)
    assert any("emergency brake" in i["title"] for i in items)
    assert any("Stopped in Slipway" in i["title"] for i in items)
    assert any("round limit" in i["title"] and i["control"] == "unblock" for i in items)
    assert any("Cursor is asking you: Use Redis?" in i["title"] for i in items)
    assert any("Cursor wants your OK on a plan" in i["title"] for i in items)
    assert any("Cursor asks to run: Ran npm test" in i["title"] for i in items)
    assert any("2 uncommitted files" in i["title"] for i in items)

    hl = attn_mod.headline(ticket, items)
    assert hl["owner"] == "blocked"


def test_attention_pr_states_and_threads() -> None:
    ticket: dict[str, Any] = {
        "key": "PROJ-2",
        "stage": "in-review",
        "mergeTarget": "main",
        "requireApproval": True,
        "work": {
            "api": {
                "prs": [
                    {
                        "number": 10,
                        "base": "development",
                        "state": "OPEN",
                        "url": "https://github.com/o/r/pull/10",
                        "mergeable": "CONFLICTING",
                        "checks": {"failed": 1, "pending": 0, "failing": ["lint"]},
                        "openThreads": 2,
                        "answeredThreads": 1,
                        "reviewDecision": "CHANGES_REQUESTED",
                    },
                    {
                        "number": 11,
                        "base": "main",
                        "state": "OPEN",
                        "url": "https://github.com/o/r/pull/11",
                        "mergeable": "MERGEABLE",
                        "checks": {"failed": 0, "pending": 0, "failing": []},
                        "openThreads": 0,
                        "answeredThreads": 0,
                        "reviewDecision": "APPROVED",
                    },
                    {
                        "number": 9,
                        "base": "main",
                        "state": "CLOSED",
                        "url": "https://github.com/o/r/pull/9",
                    },
                ]
            }
        },
    }
    items = attn_mod.ticket_attention(ticket)
    titles = [i["title"] for i in items]
    assert any("conflicts with development" in t for t in titles)
    assert any("1 check failing on PR #10" in t for t in titles)
    assert any("Changes requested on PR #10" in t for t in titles)
    assert any("1 new review thread on #10" in t for t in titles)
    assert any("1 review thread answered by the agent on #10" in t for t in titles)
    ready = next(i for i in items if "ready to merge" in i["title"])
    assert ready["run"] == "merge"
    assert "development" in ready["hint"]
    assert any("closed without merging" in t for t in titles)


def test_attention_agents_and_review_gates() -> None:
    now_ms = 1_700_000_600_000.0
    old_since = "2023-11-14T22:15:00Z"  # > 120s before now_ms (22:23:20Z)
    ticket: dict[str, Any] = {
        "key": "PROJ-3",
        "stage": "refine",
        "agents": [
            {"id": "a1", "kind": "coordinator", "runtime": "claude", "waiting": {"kind": "question", "text": "Which DB?", "since": old_since}},
            {"id": "a2", "kind": "coordinator", "runtime": "claude", "waiting": {"kind": "tool", "text": "npm install", "since": old_since}},
            {"id": "a3", "kind": "coordinator", "runtime": "cursor", "waiting": {"kind": "question", "text": "ignored"}},
            {"id": "a4", "kind": "headless", "role": "implementer", "status": "failed", "startedAt": "2026-01-02T00:00:00Z", "result": {"text": "Tests failed\nmore"}},
            {"id": "a5", "kind": "headless", "role": "reviewer", "status": "stopped", "startedAt": "2026-01-02T00:00:00Z"},
        ],
        "review": {
            "docs": [{"doc": "refined", "label": "Intent", "gate": "ticket"}],
            "open": {"refined": 2},
            "gates": {"ticket": {"waiting": True, "pendingAt": "2026-01-02T00:00:00Z"}},
        },
    }
    items = attn_mod.ticket_attention(ticket, now_ms=now_ms)
    titles = [i["title"] for i in items]
    assert any("Claude is asking you: Which DB?" in t for t in titles)
    assert any("coordinator has waited" in t for t in titles)
    assert not any("ignored" in t for t in titles)
    assert any("last implementer run failed" in t for t in titles)
    assert any("last reviewer run stopped" in t for t in titles)
    assert any("intent is ready for your review (Gate 1)" in t for t in titles)
    # Because review handled gate 1, fallback gate 1 prompt is not duplicated
    assert sum(1 for t in titles if "gate 1" in t.lower()) == 1


@pytest.mark.parametrize(
    ("ticket", "exp_owner", "exp_sub"),
    [
        ({"key": "SBX-1", "finished": True, "sandbox": True}, "done", "Sandbox finished"),
        ({"key": "PROJ-1", "finished": True, "sandbox": False}, "done", "Merged"),
        ({"key": "PROJ-1", "stage": "implement", "control": {"run": {"status": "running", "prompt": "/slipway PROJ-1"}}}, "agents", "Slipway is running"),
        ({"key": "PROJ-1", "stage": "implement", "agents": [{"status": "running", "role": "implementer"}]}, "agents", "1 agent is working: implementer"),
        ({"key": "PROJ-1", "stage": "review", "agents": [{"status": "running", "role": "r1"}, {"status": "running", "role": "r2"}]}, "agents", "2 agents are working"),
        ({"key": "PROJ-1", "stage": "in-review", "work": {"api": {"prs": [{"number": 5, "base": "main", "state": "OPEN", "reviewDecision": "REVIEW_REQUIRED", "checks": {"failed": 0, "pending": 0}}]}}}, "others", "Waiting for a teammate"),
        ({"key": "PROJ-1", "stage": "intake"}, "agents", "Reading the ticket"),
    ],
)
def test_attention_headlines(ticket: dict[str, Any], exp_owner: str, exp_sub: str) -> None:
    items = attn_mod.ticket_attention(ticket)
    hl = attn_mod.headline(ticket, items)
    assert hl["owner"] == exp_owner
    assert exp_sub in hl["text"]


# =============================================================================
# readonly.py: strict read-only shell classifier
# =============================================================================

@pytest.mark.parametrize(
    ("cmd", "key", "expected"),
    [
        ("git status", None, True),
        ("git -C /repo log --oneline -5", None, True),
        ("git diff main...HEAD | head -n 50", None, True),
        ("git fetch -q origin main", None, True),
        ("git fetch origin evil-branch", None, False),
        ("git log --output=/tmp/x", None, False),
        ("git diff --ext-diff", None, False),
        ("git push origin main", None, False),
        ("git commit -m hi", None, False),
        ("rg TODO src/ | sort | uniq -c", None, True),
        ("sed -n '1,20p' README.md", None, True),
        ("sed -i 's/a/b/' README.md", None, False),
        ("cd /repo && ls -la 2>/dev/null", None, True),
        ("mkdir -p ~/.slipway/PROJ-123", None, True),
        ("mkdir -p /tmp/other", None, False),
        ("for f in a.py b.py; do head -n 5 $f; done", None, True),
        ("X=src/app.py; cat $X", None, True),
        ("cat $UNKNOWN_VAR", None, False),
        ("echo 'done' >> ~/.slipway/PROJ-123/log.md", "PROJ-123", True),
        ("echo $SECRET >> ~/.slipway/PROJ-123/log.md", "PROJ-123", False),
        ("echo hi > /tmp/out.txt", None, False),
        ("cat $(whoami)", None, False),
        ("cat `id`", None, False),
        ("(ls)", None, False),
        ("cat 'unclosed", None, False),
        ("cat .env", None, False),
        ("cat ~/.ssh/id_ed25519", None, False),
        ("cat ~/.slipway/.ui-token", None, False),
        ("date -u +%Y-%m-%d", None, True),
        ("date -s '2026-01-01'", None, False),
        ("sort -o out.txt file.txt", None, False),
        ("uniq in.txt out.txt", None, False),
        ("rm -rf dist", None, False),
        ("python3 -c 'print(1)'", None, False),
        ("", None, False),
    ],
)
def test_read_only_shell(write_config: Any, cmd: str, key: str | None, expected: bool) -> None:
    write_config(branches={"targets": ["development", "main"]})
    assert ro_mod.read_only_shell(cmd, key=key) is expected


# =============================================================================
# notify.py: filtering, dedup, cap, and osascript argv
# =============================================================================

def test_notify_dedup_cap_and_show(monkeypatch: pytest.MonkeyPatch) -> None:
    tickets = [
        {
            "key": "PROJ-1",
            "attention": [
                {"level": "you", "title": "Gate 1 ready"},
                {"level": "warn", "title": "CI flaky"},
                {"level": "blocked", "title": "Round limit"},
            ],
        },
        {
            "key": "PROJ-2",
            "attention": [
                {"level": "you", "title": "PR ready to merge"},
                {"level": "you", "title": "Answer question"},
                {"level": "others", "title": "Waiting review"},
            ],
        },
    ]

    # First pass (prev=None) takes stock with fresh=[] so restart never replays alerts
    p1 = notify_mod.diff_notifications(None, tickets)
    assert len(p1["ids"]) == 4
    assert p1["fresh"] == []

    # Same state -> no new notifications
    p2 = notify_mod.diff_notifications(p1["ids"], tickets)
    assert p2["fresh"] == []

    # Item clears, then reappears -> notifies once again
    tickets_fewer = [tickets[1]]
    p3 = notify_mod.diff_notifications(p2["ids"], tickets_fewer)
    assert len(p3["ids"]) == 2
    p4 = notify_mod.diff_notifications(p3["ids"], tickets)
    assert len(p4["fresh"]) == 2

    # Cap at MAX_PER_PASS (3) + overflow summary
    all_items = notify_mod.items_needing_you(tickets)
    formatted = notify_mod.format_lines(all_items)
    assert len(formatted) == 4  # 3 items + 1 overflow line
    assert formatted[0]["title"] == "Slipway · PROJ-1"
    assert formatted[-1] == {"title": "Slipway", "text": "and 1 more things need you"}

    # show() passes argv directly without shell interpolation
    mock_run = MagicMock()
    monkeypatch.setattr(notify_mod.subprocess, "run", mock_run)
    notify_mod.show('Slipway "title"', "Body with $(rm -rf /)" + "x" * 300)
    mock_run.assert_called_once()
    args = mock_run.call_args[0][0]
    assert args[0] == "/usr/bin/osascript"
    assert mock_run.call_args[1]["shell"] is False
    assert len(args[-2]) <= 80 and len(args[-1]) <= 180


# =============================================================================
# chats/: allowlist, Claude JSONL & Cursor IDE read-only SQLite indexing, setup
# =============================================================================

def _make_cursor_db(db_file: Path, chat_uuid: str) -> None:
    db_file.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_file))
    try:
        conn.execute("CREATE TABLE cursorDiskKV (key TEXT PRIMARY KEY, value TEXT)")
        composer = {
            "name": "Refactor auth middleware",
            "createdAt": 1700000000000,
            "lastUpdatedAt": 1700000060000,
            "workspaceIdentifier": {"uri": {"fsPath": "/work/api"}},
            "fullConversationHeadersOnly": [{"bubbleId": "b1"}, {"bubbleId": "b2"}],
            "unifiedMode": "agent",
        }
        empty_composer = {
            "name": "Empty chat",
            "createdAt": 1700000000000,
            "fullConversationHeadersOnly": [],
        }
        conn.execute("INSERT INTO cursorDiskKV VALUES (?, ?)", (f"composerData:{chat_uuid}", json.dumps(composer)))
        conn.execute("INSERT INTO cursorDiskKV VALUES (?, ?)", ("composerData:00000000-0000-0000-0000-000000000000", json.dumps(empty_composer)))
        conn.execute(
            "INSERT INTO cursorDiskKV VALUES (?, ?)",
            (f"bubbleId:{chat_uuid}:b2", json.dumps({"type": 2, "text": "Done refactoring.", "createdAt": "2026-01-01T10:01:00Z"})),
        )
        conn.execute(
            "INSERT INTO cursorDiskKV VALUES (?, ?)",
            (f"bubbleId:{chat_uuid}:b1", json.dumps({"type": 1, "text": "Refactor auth please", "createdAt": "2026-01-01T10:00:00Z"})),
        )
        conn.commit()
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_chats_claude_and_cursor_sqlite_readonly_indexing(
    isolated_home: Path, write_config: Any
) -> None:
    wt_root = isolated_home / "wt"
    # Seed Claude project transcript
    claude_proj = isolated_home / ".claude" / "projects" / "my-proj"
    claude_proj.mkdir(parents=True, exist_ok=True)
    jsonl = claude_proj / "c-sess-1.jsonl"
    jsonl.write_text(
        "\n".join([
            json.dumps({"type": "user", "sessionId": "c-sess-1", "cwd": f"{wt_root}/api/PROJ-1", "timestamp": "2026-01-02T12:00:00Z", "message": {"content": "Implement feature"}}),
            json.dumps({"type": "assistant", "sessionId": "c-sess-1", "timestamp": "2026-01-02T12:01:00Z", "message": {"id": "m1", "model": "sonnet", "content": [{"type": "text", "text": "Working on it."}, {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": f"{wt_root}/api/PROJ-1/app.py"}}]}}),
        ]) + "\n",
        encoding="utf-8",
    )

    # Seed Cursor IDE state.vscdb
    chat_uuid = "12345678-1234-5678-1234-567812345678"
    db_file = cursor_chats.db_path()
    _make_cursor_db(db_file, chat_uuid)

    write_config(worktrees=str(wt_root), chats={"sources": ["claude", "cursor-ide", "cursor-cli", "unknown"]})

    # allowlist & sources enforce settings/agents.json + adapter availability
    assert {a["id"] for a in chats_mod.allowlist()} >= {"claude", "cursor-ide"}
    assert [a["id"] for a in chats_mod.sources()] == ["claude", "cursor-ide"]
    assert {a["id"] for a in chats_mod.detected()} >= {"claude", "cursor-ide"}

    # list_all builds 0600 index, strips private `file` paths, sorts newest first
    listing = await chats_mod.list_all()
    assert len(listing["groups"]) == 2
    by_src = {g["source"]: g for g in listing["groups"]}
    assert by_src["claude"]["count"] == 1
    assert "file" not in by_src["claude"]["items"][0]
    assert by_src["claude"]["items"][0]["agentRun"] is True
    assert by_src["cursor-ide"]["count"] == 1
    assert by_src["cursor-ide"]["items"][0]["title"] == "Refactor auth middleware"

    idx_file = isolated_home / ".slipway" / "chats-index.json"
    assert idx_file.is_file()
    assert stat.S_IMODE(os.stat(idx_file).st_mode) == 0o600
    # Verify read-only SQLite did not create WAL/SHM sidecars
    assert not Path(f"{db_file}-wal").exists()
    assert not Path(f"{db_file}-shm").exists()

    # Fetch individual chat messages from both adapters
    c_detail = await chats_mod.chat("claude", "c-sess-1")
    assert c_detail is not None
    assert [m["role"] for m in c_detail["messages"]] == ["you", "agent", "tool"]

    cur_detail = await chats_mod.chat("cursor-ide", chat_uuid)
    assert cur_detail is not None
    assert [m["role"] for m in cur_detail["messages"]] == ["you", "agent"]
    assert cur_detail["messages"][0]["text"] == "Refactor auth please"

    # Invalid UUID or unallowlisted source returns empty/None
    assert cursor_chats.get_messages({"id": "not-a-uuid"}) == []
    assert await chats_mod.chat("not-allowed", "123") is None
    assert claude_chats.get_messages({}) == []


def test_setup_chats_noninteractive_and_prompted(isolated_home: Path, write_config: Any) -> None:
    # No config -> skipped
    res_skip = chats_mod.setup_chats()
    assert res_skip["skipped"] is True

    # Config exists but no agent paths detected -> skipped
    write_config()
    assert chats_mod.setup_chats()["skipped"] is True

    # Create Claude projects dir and Cursor DB, prompt selects only Claude
    (isolated_home / ".claude" / "projects").mkdir(parents=True, exist_ok=True)
    _make_cursor_db(cursor_chats.db_path(), "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
    answers = iter(["y", "n"])
    res = chats_mod.setup_chats(ask=True, prompt_fn=lambda _q: next(answers))
    assert res["skipped"] is False
    assert res["sources"] == ["claude"]
    assert res["sourceNames"] == ["Claude Code"]
    cfg_after = json.loads((isolated_home / ".claude" / "slipway.json").read_text(encoding="utf-8"))
    assert cfg_after["chats"]["sources"] == ["claude"]

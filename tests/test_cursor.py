"""Tests for Slipway's Cursor CLI NDJSON runner (`slipway.runners.cursor`)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from helpers_app import write_fake_script

from slipway.runners import cursor

# ---------- Permission translation & persistence ----------


def test_skill_permissions_translates_bash_and_mcp_and_ignores_read(
    isolated_home: Path,
    tmp_path: Path,
) -> None:
    skills_dir = tmp_path / "skills"
    (skills_dir / "alpha").mkdir(parents=True)
    (skills_dir / "alpha" / "SKILL.md").write_text(
        "---\n"
        "name: alpha\n"
        "allowed-tools: Read, Grep, Glob, Bash(git status), Bash(pytest *), "
        "Bash(~/bin/helper run), mcp__atlassian__searchJiraIssuesUsingJql\n"
        "---\n",
        encoding="utf-8",
    )
    (skills_dir / "beta").mkdir(parents=True)
    (skills_dir / "beta" / "SKILL.md").write_text("no allowed tools here\n", encoding="utf-8")

    perms = cursor.skill_permissions(skills_dir=skills_dir)
    assert f"Write({isolated_home / '.slipway'}/**)" in perms
    assert "Shell(git:status)" in perms
    assert "Shell(pytest)" in perms
    assert "Shell(~/bin/helper:run)" in perms
    assert f"Shell({isolated_home / 'bin' / 'helper'}:run)" in perms
    assert "Mcp(atlassian:searchJiraIssuesUsingJql)" in perms
    assert not any(p.startswith(("Read", "Grep", "Glob")) for p in perms)


def test_skill_permissions_missing_dir_returns_write_rule_only(
    isolated_home: Path,
    tmp_path: Path,
) -> None:
    perms = cursor.skill_permissions(skills_dir=tmp_path / "does-not-exist")
    assert perms == [f"Write({isolated_home / '.slipway'}/**)"]


def test_always_allowed_and_allow_always_persist_deduplicated(isolated_home: Path) -> None:
    assert cursor.always_allowed() == []
    first = cursor.allow_always(["Shell(npm:test)", "Shell(npm:test)", ""])
    assert first == ["Shell(npm:test)"]
    second = cursor.allow_always(["Shell(pytest)", "Shell(npm:test)"])
    assert second == ["Shell(npm:test)", "Shell(pytest)"]
    assert cursor.always_allowed() == ["Shell(npm:test)", "Shell(pytest)"]
    assert cursor.always_file().is_file()


def test_write_permissions_combines_skill_always_and_once(
    isolated_home: Path,
    tmp_path: Path,
) -> None:
    skills_dir = tmp_path / "skills"
    (skills_dir / "s1").mkdir(parents=True)
    (skills_dir / "s1" / "SKILL.md").write_text("allowed-tools: Bash(git diff)\n", encoding="utf-8")
    cursor.allow_always(["Shell(npm:test)"])

    cli_json = cursor.write_permissions(once=["Shell(docker:ps)", "Shell(npm:test)"], skills_dir=skills_dir)
    assert cli_json == isolated_home / ".slipway" / "coordinator" / ".cursor" / "cli.json"
    data = json.loads(cli_json.read_text(encoding="utf-8"))
    allow = data["permissions"]["allow"]
    assert "Shell(git:diff)" in allow
    assert "Shell(npm:test)" in allow
    assert "Shell(docker:ps)" in allow
    assert allow.count("Shell(npm:test)") == 1
    assert "Read(**/.env.*)" in data["permissions"]["deny"]
    assert "Read(~/.ssh/**)" in data["permissions"]["deny"]


# ---------- refused() & translate() ----------


def test_refused_shell_tool_call_extracts_commands() -> None:
    call = {
        "shellToolCall": {
            "args": {
                "command": "npm test && git status",
                "parsingResult": {
                    "executableCommands": [
                        {"name": "npm", "args": [{"value": "test"}]},
                        {"name": "git", "args": [{"value": "status"}]},
                        {"name": "pwd", "args": []},
                    ]
                },
            },
            "result": {"rejected": {}},
        }
    }
    res = cursor.refused(call)
    assert res == {
        "verb": "Run",
        "what": "npm test && git status",
        "permissions": ["Shell(npm:test)", "Shell(git:status)", "Shell(pwd)"],
    }


def test_refused_write_tool_call_extracts_write_permission() -> None:
    call = {
        "editToolCall": {
            "args": {"filePath": "/tmp/demo.py"},
            "result": {"rejected": {"reason": ""}},
        }
    }
    res = cursor.refused(call)
    assert res == {"verb": "Write", "what": "/tmp/demo.py", "permissions": ["Write(/tmp/demo.py)"]}


def test_refused_ignores_reasoned_rejections_and_non_rejections() -> None:
    guarded = {
        "shellToolCall": {
            "args": {"command": "rm -rf /"},
            "result": {"rejected": {"reason": "slipway-guard: blocked destructive command"}},
        }
    }
    assert cursor.refused(guarded) is None
    assert cursor.refused({"shellToolCall": {"args": {}, "result": {"ok": True}}}) is None
    assert cursor.refused(None) is None
    assert cursor.refused({}) is None


def test_translate_system_init_and_result() -> None:
    assert cursor.translate({"type": "system", "subtype": "init", "session_id": "cs-123"}) == {
        "type": "system",
        "subtype": "init",
        "session_id": "cs-123",
    }
    assert cursor.translate(
        {"type": "result", "subtype": "success", "is_error": False, "result": "all good"}
    ) == {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": "all good",
        "total_cost_usd": None,
    }
    assert cursor.translate({"type": "assistant", "message": "hi"}) is None


def test_translate_ask_question_tool_call() -> None:
    msg = {
        "type": "tool_call",
        "subtype": "started",
        "tool_call": {
            "askQuestionToolCall": {
                "args": {
                    "title": "Deploy",
                    "questions": [
                        {
                            "prompt": "Pick targets",
                            "allowMultiple": True,
                            "options": [{"label": "staging"}, {"id": "prod"}],
                        }
                    ],
                }
            }
        },
    }
    out = cursor.translate(msg)
    assert out == {
        "type": "ask",
        "questions": [
            {
                "question": "Pick targets",
                "header": "Deploy",
                "multiSelect": True,
                "options": [
                    {"label": "staging", "description": ""},
                    {"label": "prod", "description": ""},
                ],
            }
        ],
    }


def test_translate_completed_refused_becomes_blocked() -> None:
    msg = {
        "type": "tool_call",
        "subtype": "completed",
        "tool_call": {
            "shellToolCall": {
                "args": {"command": "make deploy"},
                "result": {"rejected": {}},
            }
        },
    }
    out = cursor.translate(msg)
    assert out == {"type": "blocked", "verb": "Run", "what": "make deploy", "permissions": []}


# ---------- run_cursor() subprocess streaming ----------


@pytest.fixture(autouse=True)
def _install_cursor_guard_hook(isolated_home: Path) -> None:
    """Seed an active global Cursor guard hook in isolated HOME (tested negatively in dedicated tests)."""
    hooks_file = isolated_home / ".cursor" / "hooks.json"
    hooks_file.parent.mkdir(parents=True, exist_ok=True)
    hooks_file.write_text(
        json.dumps(
            {
                "version": 1,
                "hooks": {
                    "preToolUse": [
                        {
                            "command": f"/usr/bin/python3 -I {isolated_home}/.claude/hooks/slipway-guard.py",
                            "failClosed": True,
                        }
                    ]
                },
            }
        ),
        encoding="utf-8",
    )


async def test_run_cursor_streams_events_and_stamps_ndjson_transcript(
    isolated_home: Path,
    write_config: Any,
    tmp_path: Path,
) -> None:
    repo_dir = isolated_home / "repos" / "api"
    repo_dir.mkdir(parents=True)
    write_config(repos=[{"name": "api", "path": str(repo_dir)}])

    argv_capture = tmp_path / "argv.json"
    fake_agent = write_fake_script(
        tmp_path / "agent",
        f"""
import json, sys
from pathlib import Path
Path({str(argv_capture)!r}).write_text(json.dumps(sys.argv[1:]))
print("not valid json noise", flush=True)
print(json.dumps({{"type": "system", "subtype": "init", "session_id": "sess_abc-1"}}), flush=True)
print(json.dumps({{"type": "assistant", "text": "thinking"}}), flush=True)
print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "result": "done!"}}), flush=True)
""",
    )

    events = [
        ev
        async for ev in cursor.run_cursor(
            key="PROJ-10",
            prompt="/slipway PROJ-10",
            model="sonnet-4",
            bin_path=str(fake_agent),
            auto_approve=True,
            once=["Shell(make:test)"],
        )
    ]
    assert events == [
        {"type": "system", "subtype": "init", "session_id": "sess_abc-1"},
        {"type": "result", "subtype": "success", "is_error": False, "result": "done!", "total_cost_usd": None},
    ]

    argv = json.loads(argv_capture.read_text(encoding="utf-8"))
    assert "--force" in argv
    assert "--model" in argv and "sonnet-4" in argv
    assert "--sandbox" in argv and "enabled" in argv
    assert "disabled" not in argv
    assert str(repo_dir) in argv
    assert str(isolated_home / ".slipway") not in argv
    assert (cursor.workspace() / ".cursor" / "sandbox.json").is_file()

    tr_file = isolated_home / ".slipway" / "PROJ-10" / "transcripts" / "cursor-sess_abc-1.ndjson"
    assert tr_file.is_file()
    rows = [json.loads(line) for line in tr_file.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 3
    assert all("timestamp" in r for r in rows)

    cli_json = json.loads((cursor.workspace() / ".cursor" / "cli.json").read_text(encoding="utf-8"))
    assert "Shell(make:test)" in cli_json["permissions"]["allow"]


async def test_run_cursor_passes_resume_and_omits_force_when_not_auto(
    write_config: Any,
    tmp_path: Path,
) -> None:
    write_config()
    argv_capture = tmp_path / "argv.json"
    fake_agent = write_fake_script(
        tmp_path / "agent",
        f"""
import json, sys
from pathlib import Path
Path({str(argv_capture)!r}).write_text(json.dumps(sys.argv[1:]))
print(json.dumps({{"type": "result", "subtype": "success", "result": "resumed"}}), flush=True)
""",
    )
    events = [
        ev
        async for ev in cursor.run_cursor(
            key="PROJ-11",
            prompt="continue",
            model="auto",
            resume="prev-session-9",
            auto_approve=False,
            bin_path=str(fake_agent),
        )
    ]
    assert events[-1]["result"] == "resumed"
    argv = json.loads(argv_capture.read_text(encoding="utf-8"))
    assert "--resume" in argv
    assert argv[argv.index("--resume") + 1] == "prev-session-9"
    assert "--force" not in argv


async def test_run_cursor_stops_early_on_ask_card(write_config: Any, tmp_path: Path) -> None:
    write_config()
    fake_agent = write_fake_script(
        tmp_path / "agent",
        """
import json, time
print(json.dumps({"type": "system", "subtype": "init", "session_id": "ask-1"}), flush=True)
print(json.dumps({
    "type": "tool_call",
    "subtype": "started",
    "tool_call": {
        "askQuestionToolCall": {
            "args": {"title": "Env", "questions": [{"prompt": "Which env?", "options": [{"label": "dev"}]}]}
        }
    }
}), flush=True)
time.sleep(10)
""",
    )
    events = [
        ev
        async for ev in cursor.run_cursor(
            key="PROJ-12",
            prompt="/slipway PROJ-12",
            model="auto",
            bin_path=str(fake_agent),
            timeout_seconds=5.0,
        )
    ]
    assert [e["type"] for e in events] == ["system", "ask"]
    assert events[1]["questions"][0]["question"] == "Which env?"


async def test_run_cursor_stops_early_on_blocked_card(write_config: Any, tmp_path: Path) -> None:
    write_config()
    fake_agent = write_fake_script(
        tmp_path / "agent",
        """
import json, time
print(json.dumps({"type": "system", "subtype": "init", "session_id": "blk-1"}), flush=True)
print(json.dumps({
    "type": "tool_call",
    "subtype": "completed",
    "tool_call": {
        "shellToolCall": {
            "args": {
                "command": "curl https://example.com",
                "parsingResult": {"executableCommands": [{"name": "curl", "args": [{"value": "https://example.com"}]}]}
            },
            "result": {"rejected": {}}
        }
    }
}), flush=True)
time.sleep(10)
""",
    )
    events = [
        ev
        async for ev in cursor.run_cursor(
            key="PROJ-13",
            prompt="/slipway PROJ-13",
            model="auto",
            bin_path=str(fake_agent),
            timeout_seconds=5.0,
        )
    ]
    assert [e["type"] for e in events] == ["system", "blocked"]
    assert events[1]["permissions"] == ["Shell(curl:https://example.com)"]


async def test_run_cursor_timeout_emits_error_result(write_config: Any, tmp_path: Path) -> None:
    write_config()
    fake_agent = write_fake_script(
        tmp_path / "agent",
        """
import json, time
print(json.dumps({"type": "system", "subtype": "init", "session_id": "slow-1"}), flush=True)
time.sleep(10)
""",
    )
    events = [
        ev
        async for ev in cursor.run_cursor(
            key="PROJ-14",
            prompt="/slipway PROJ-14",
            model="auto",
            bin_path=str(fake_agent),
            timeout_seconds=0.15,
        )
    ]
    assert events[-1]["type"] == "result"
    assert events[-1]["is_error"] is True
    assert "time limit" in events[-1]["result"]


async def test_run_cursor_nonzero_exit_reports_stderr(write_config: Any, tmp_path: Path) -> None:
    write_config()
    fake_agent = write_fake_script(
        tmp_path / "agent",
        """
import sys
print("cursor auth expired", file=sys.stderr, flush=True)
sys.exit(2)
""",
    )
    events = [
        ev
        async for ev in cursor.run_cursor(
            key="PROJ-15",
            prompt="/slipway PROJ-15",
            model="auto",
            bin_path=str(fake_agent),
        )
    ]
    assert len(events) == 1
    assert events[0]["is_error"] is True
    assert "cursor auth expired" in events[0]["result"]


async def test_run_cursor_cancel_event_aborts_subprocess(write_config: Any, tmp_path: Path) -> None:
    write_config()
    fake_agent = write_fake_script(
        tmp_path / "agent",
        """
import json, time
print(json.dumps({"type": "system", "subtype": "init", "session_id": "can-1"}), flush=True)
time.sleep(10)
""",
    )
    cancel = asyncio.Event()
    seen: list[dict[str, Any]] = []

    with pytest.raises(RuntimeError, match="aborted"):
        async for ev in cursor.run_cursor(
            key="PROJ-16",
            prompt="/slipway PROJ-16",
            model="auto",
            bin_path=str(fake_agent),
            cancel_event=cancel,
            timeout_seconds=5.0,
        ):
            seen.append(ev)
            cancel.set()

    assert len(seen) == 1 and seen[0]["session_id"] == "can-1"


@pytest.mark.parametrize("field", ["path", "file_path"])
def test_refused_extracts_alternative_file_path_keys(field: str) -> None:
    call = {"writeToolCall": {"args": {field: "/tmp/out.txt"}, "result": {"rejected": {}}}}
    assert cursor.refused(call) == {
        "verb": "Write",
        "what": "/tmp/out.txt",
        "permissions": ["Write(/tmp/out.txt)"],
    }


def test_refused_returns_none_for_unknown_tool_without_file_arg() -> None:
    call = {"mysteryToolCall": {"args": {"foo": "bar"}, "result": {"rejected": {}}}}
    assert cursor.refused(call) is None


def test_translate_error_result_and_multi_question_ask() -> None:
    err_res = cursor.translate({"type": "result", "subtype": "error", "is_error": True, "result": "boom"})
    assert err_res == {
        "type": "result",
        "subtype": "error",
        "is_error": True,
        "result": "boom",
        "total_cost_usd": None,
    }
    multi_ask = cursor.translate(
        {
            "type": "tool_call",
            "subtype": "started",
            "tool_call": {
                "askQuestionToolCall": {
                    "args": {
                        "title": "Config",
                        "questions": [
                            {"prompt": "Q1", "options": [{"label": "A"}]},
                            {"prompt": "Q2", "allowMultiple": True, "options": [{"id": "B"}]},
                        ],
                    }
                }
            },
        }
    )
    assert multi_ask is not None and len(multi_ask["questions"]) == 2
    assert multi_ask["questions"][1]["multiSelect"] is True


def test_translate_completed_non_refused_tool_call_returns_none() -> None:
    msg = {
        "type": "tool_call",
        "subtype": "completed",
        "tool_call": {"shellToolCall": {"args": {"command": "ls"}, "result": {"exitCode": 0}}},
    }
    assert cursor.translate(msg) is None


def test_skill_permissions_mcp_with_nested_underscores(isolated_home: Path, tmp_path: Path) -> None:
    skills = tmp_path / "skills"
    (skills / "nested").mkdir(parents=True)
    (skills / "nested" / "SKILL.md").write_text(
        "allowed-tools: mcp__custom__nested__action\n",
        encoding="utf-8",
    )
    perms = cursor.skill_permissions(skills_dir=skills)
    assert "Mcp(custom:nested__action)" in perms


async def test_run_cursor_without_session_id_still_yields_result(
    write_config: Any,
    tmp_path: Path,
) -> None:
    write_config()
    fake_agent = write_fake_script(
        tmp_path / "agent",
        'import json; print(json.dumps({"type": "result", "subtype": "success", "result": "no-sid"}), flush=True)\n',
    )
    events = [
        ev
        async for ev in cursor.run_cursor(
            key="PROJ-17",
            prompt="/slipway PROJ-17",
            model="auto",
            bin_path=str(fake_agent),
        )
    ]
    assert len(events) == 1 and events[0]["result"] == "no-sid"


def test_workspace_and_always_file_follow_home(isolated_home: Path) -> None:
    assert cursor.workspace() == isolated_home / ".slipway" / "coordinator"
    assert cursor.always_file() == isolated_home / ".slipway" / "coordinator" / "allow-always.json"

"""Regression tests for fresh Cursor security installation ordering and preconditions."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from slipway.cli.install import run_install
from slipway.runners import cursor as cursor_runner


def _write_fake_agent(path: Path, argv_file: Path) -> Path:
    path.write_text(
        f"""#!/usr/bin/env python3
import json, sys
from pathlib import Path
Path({str(argv_file)!r}).write_text(json.dumps(sys.argv[1:]))
print(json.dumps({{"type": "result", "subtype": "success", "result": "ok"}}), flush=True)
""",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


def test_fresh_install_without_cursor_dir_installs_guard_hook(isolated_home: Path) -> None:
    cursor_dir = isolated_home / ".cursor"
    assert not cursor_dir.exists()

    rc = run_install(light=True)
    assert rc == 0

    hooks_file = cursor_dir / "hooks.json"
    assert hooks_file.is_file()
    data = json.loads(hooks_file.read_text(encoding="utf-8"))
    pre_tool = data["hooks"]["preToolUse"]
    assert len(pre_tool) == 1
    assert (
        pre_tool[0]["command"]
        == f"/usr/bin/python3 -I {isolated_home}/.claude/hooks/slipway-guard.py"
    )
    assert pre_tool[0]["failClosed"] is True
    assert cursor_runner.has_active_cursor_guard_hook(hooks_file) is True

    manifest = json.loads(
        (isolated_home / ".claude" / "slipway-installed.json").read_text(encoding="utf-8")
    )
    assert pre_tool[0]["command"] in manifest["cursorHooks"]


def test_install_when_cursor_dir_exists_without_security_config(isolated_home: Path) -> None:
    cursor_dir = isolated_home / ".cursor"
    cursor_dir.mkdir(parents=True)
    (cursor_dir / "cli-config.json").write_text('{"version": 1}\n', encoding="utf-8")
    assert not (cursor_dir / "hooks.json").exists()

    rc = run_install(light=True)
    assert rc == 0

    hooks_file = cursor_dir / "hooks.json"
    assert hooks_file.is_file()
    assert cursor_runner.has_active_cursor_guard_hook(hooks_file) is True
    # Unrelated existing settings preserved
    assert json.loads((cursor_dir / "cli-config.json").read_text(encoding="utf-8")) == {
        "version": 1
    }


def test_install_preserves_user_cursor_settings_and_hardens_weakened_hook(
    isolated_home: Path,
) -> None:
    cursor_dir = isolated_home / ".cursor"
    cursor_dir.mkdir(parents=True)
    expected_cmd = f"/usr/bin/python3 -I {isolated_home}/.claude/hooks/slipway-guard.py"
    user_hooks = {
        "version": 1,
        "customSetting": "keep-me",
        "hooks": {
            "preToolUse": [
                {"command": "/usr/local/bin/my-user-hook", "timeout": 5},
                {"command": expected_cmd, "timeout": 10, "failClosed": False},
            ],
            "postToolUse": [{"command": "/usr/local/bin/my-logger"}],
        },
    }
    (cursor_dir / "hooks.json").write_text(json.dumps(user_hooks), encoding="utf-8")
    (cursor_dir / "mcp.json").write_text(
        json.dumps({"mcpServers": {"custom": {"url": "https://example.test/mcp"}}}),
        encoding="utf-8",
    )

    rc = run_install(light=True)
    assert rc == 0

    updated = json.loads((cursor_dir / "hooks.json").read_text(encoding="utf-8"))
    assert updated["customSetting"] == "keep-me"
    assert updated["hooks"]["postToolUse"] == [{"command": "/usr/local/bin/my-logger"}]
    pre = updated["hooks"]["preToolUse"]
    assert len(pre) == 2
    assert pre[0]["command"] == "/usr/local/bin/my-user-hook"
    assert pre[1]["command"] == expected_cmd
    # Weakened failClosed: false MUST be restored to True
    assert pre[1]["failClosed"] is True
    assert json.loads((cursor_dir / "mcp.json").read_text(encoding="utf-8"))["mcpServers"][
        "custom"
    ] == {"url": "https://example.test/mcp"}


def test_repeated_install_is_idempotent_without_duplicates(
    isolated_home: Path, capsys: Any
) -> None:
    assert run_install(light=True) == 0
    first = json.loads((isolated_home / ".cursor" / "hooks.json").read_text(encoding="utf-8"))
    capsys.readouterr()

    assert run_install(light=True) == 0
    out = capsys.readouterr().out
    second = json.loads((isolated_home / ".cursor" / "hooks.json").read_text(encoding="utf-8"))

    assert second == first
    assert len(second["hooks"]["preToolUse"]) == 1
    assert "Nothing changed." in out


async def test_cursor_launch_succeeds_after_fresh_install(
    isolated_home: Path, tmp_path: Path
) -> None:
    assert not (isolated_home / ".cursor").exists()
    assert run_install(light=True) == 0

    argv_file = tmp_path / "argv.json"
    fake_agent = _write_fake_agent(tmp_path / "agent", argv_file)
    events = [
        ev
        async for ev in cursor_runner.run_cursor(
            key="PROJ-201",
            prompt="/slipway PROJ-201",
            model="auto",
            bin_path=str(fake_agent),
        )
    ]
    assert events[-1]["type"] == "result" and events[-1]["is_error"] is False
    argv = json.loads(argv_file.read_text(encoding="utf-8"))
    assert argv[argv.index("--sandbox") + 1] == "enabled"
    assert (cursor_runner.workspace() / ".cursor" / "sandbox.json").is_file()


async def test_cursor_launch_refused_when_protection_missing_or_invalid(
    isolated_home: Path, write_config: Any, tmp_path: Path
) -> None:
    write_config()
    cursor_dir = isolated_home / ".cursor"
    cursor_dir.mkdir(parents=True)
    hooks_file = cursor_dir / "hooks.json"
    argv_file = tmp_path / "argv.json"
    fake_agent = _write_fake_agent(tmp_path / "agent", argv_file)

    for content in (
        None,
        "{not valid json",
        json.dumps({"version": 1, "hooks": {"preToolUse": []}}),
        json.dumps(
            {
                "version": 1,
                "hooks": {
                    "preToolUse": [
                        {
                            "command": f"/usr/bin/python3 -I {isolated_home}/.claude/hooks/slipway-guard.py"
                        }
                    ]
                },
            }
        ),
        json.dumps(
            {
                "version": 1,
                "hooks": {
                    "preToolUse": [
                        {
                            "command": f"/usr/bin/python3 -I {isolated_home}/.claude/hooks/slipway-guard.py",
                            "failClosed": False,
                        }
                    ]
                },
            }
        ),
    ):
        if content is None:
            hooks_file.unlink(missing_ok=True)
        else:
            hooks_file.write_text(content, encoding="utf-8")
        events = [
            ev
            async for ev in cursor_runner.run_cursor(
                key="PROJ-202",
                prompt="/slipway PROJ-202",
                model="auto",
                bin_path=str(fake_agent),
            )
        ]
        assert not argv_file.exists()
        assert len(events) == 1 and events[0]["is_error"] is True
        assert "fail-closed" in events[0]["result"]


def test_install_fails_closed_when_cursor_template_missing_or_empty(
    isolated_home: Path, tmp_path: Path
) -> None:
    fake_repo = tmp_path / "fake-repo"
    (fake_repo / "settings").mkdir(parents=True)
    (fake_repo / "settings" / "claude-hooks.json").write_text(
        '{"env": {}, "hooks": {}}\n', encoding="utf-8"
    )
    # Missing cursor-hooks.json -> non-zero exit
    assert run_install(light=True, repo_root=fake_repo) == 1
    # Empty cursor-hooks.json -> non-zero exit
    (fake_repo / "settings" / "cursor-hooks.json").write_text(
        '{"version": 1, "hooks": {}}\n', encoding="utf-8"
    )
    assert run_install(light=True, repo_root=fake_repo) == 1

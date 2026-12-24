"""Regression tests for interactive sandboxes, process-tree cancellation/timeouts, and custom-runner contract."""

from __future__ import annotations

import asyncio
import errno
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from slipway import SlipwayError, sandbox_exec
from slipway.egress_proxy import EgressAllowlistProxy
from slipway.runners import codex as codex_runner
from slipway.runners import cursor as cursor_runner
from slipway.runners import gemini as gemini_runner
from slipway.runners import headless_env, sandbox_launch
from slipway.runners.conductor import Conductor
from slipway.runners.proc_group import is_pgroup_alive


def _write_exec(path: Path, body: str) -> Path:
    path.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError as exc:
        return exc.errno != errno.ESRCH


async def _wait_for_file(path: Path, timeout: float = 3.0) -> str:
    deadline = asyncio.get_running_loop().time() + timeout
    while not path.is_file() or not path.read_text(encoding="utf-8").strip():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError(f"timed out waiting for {path}")
        await asyncio.sleep(0.02)
    return path.read_text(encoding="utf-8").strip()


# ---------- Priority 1A: Interactive Cursor sandbox & guard hook ----------


async def test_cursor_interactive_fails_closed_without_guard_hook(
    isolated_home: Path, write_config: Any, tmp_path: Path
) -> None:
    write_config()
    marker = tmp_path / "spawned.txt"
    fake_agent = _write_exec(
        tmp_path / "agent",
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n",
    )

    events = [
        ev
        async for ev in cursor_runner.run_cursor(
            key="PROJ-101",
            prompt="/slipway PROJ-101",
            model="auto",
            bin_path=str(fake_agent),
        )
    ]
    assert not marker.exists()
    assert len(events) == 1 and events[0]["is_error"] is True
    assert "fail-closed" in events[0]["result"]


async def test_cursor_interactive_fails_closed_when_guard_hook_not_fail_closed(
    isolated_home: Path, write_config: Any, tmp_path: Path
) -> None:
    write_config()
    hooks_file = isolated_home / ".cursor" / "hooks.json"
    hooks_file.parent.mkdir(parents=True, exist_ok=True)
    hooks_file.write_text(
        json.dumps(
            {
                "version": 1,
                "hooks": {
                    "preToolUse": [
                        {"command": "/usr/bin/python3 -I ~/.claude/hooks/slipway-guard.py", "failClosed": False}
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    marker = tmp_path / "spawned.txt"
    fake_agent = _write_exec(
        tmp_path / "agent",
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n",
    )

    events = [
        ev
        async for ev in cursor_runner.run_cursor(
            key="PROJ-102",
            prompt="/slipway PROJ-102",
            model="auto",
            bin_path=str(fake_agent),
        )
    ]
    assert not marker.exists()
    assert events[-1]["is_error"] is True and "fail-closed" in events[-1]["result"]


async def test_cursor_interactive_enables_sandbox_and_denies_secrets(
    isolated_home: Path, write_config: Any, tmp_path: Path
) -> None:
    repo = isolated_home / "repos" / "api"
    repo.mkdir(parents=True)
    write_config(repos=[{"name": "api", "path": str(repo)}])
    hooks_file = isolated_home / ".cursor" / "hooks.json"
    hooks_file.parent.mkdir(parents=True, exist_ok=True)
    hooks_file.write_text(
        json.dumps(
            {
                "version": 1,
                "hooks": {
                    "preToolUse": [
                        {"command": "/usr/bin/python3 -I ~/.claude/hooks/slipway-guard.py", "failClosed": True}
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    argv_file = tmp_path / "argv.json"
    fake_agent = _write_exec(
        tmp_path / "agent",
        f"""
import json, sys
from pathlib import Path
Path({str(argv_file)!r}).write_text(json.dumps(sys.argv[1:]))
print(json.dumps({{"type": "result", "subtype": "success", "result": "ok"}}), flush=True)
""",
    )
    events = [
        ev
        async for ev in cursor_runner.run_cursor(
            key="PROJ-103",
            prompt="/slipway PROJ-103",
            model="auto",
            bin_path=str(fake_agent),
        )
    ]
    assert events[-1]["is_error"] is False
    argv = json.loads(argv_file.read_text(encoding="utf-8"))
    assert argv[argv.index("--sandbox") + 1] == "enabled"
    assert str(isolated_home / ".slipway") not in argv

    sb = json.loads((cursor_runner.workspace() / ".cursor" / "sandbox.json").read_text(encoding="utf-8"))
    assert "**/.env.*" in sb["denyRead"] and "**/.env.*" in sb["denyWrite"]
    assert sb["networkPolicy"]["default"] == "deny"
    cli = json.loads((cursor_runner.workspace() / ".cursor" / "cli.json").read_text(encoding="utf-8"))
    assert "Read(**/.env.*)" in cli["permissions"]["deny"]


# ---------- Priority 1B: Interactive Claude sandbox settings ----------


async def test_claude_interactive_conductor_passes_rendered_sandbox_and_cleans_up(
    isolated_home: Path, write_config: Any
) -> None:
    repo = isolated_home / "repos" / "api"
    repo.mkdir(parents=True)
    write_config(repos=[{"name": "api", "path": str(repo)}])
    captured: dict[str, Any] = {}

    async def _starter(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        sf = Path(options["settings"])
        captured["path"] = sf
        captured["exists"] = sf.is_file()
        captured["data"] = json.loads(sf.read_text(encoding="utf-8"))
        yield {"type": "result", "subtype": "success", "total_cost_usd": 0.01, "result": "ok"}

    cond = Conductor()
    cond.set_runner(_starter)
    cond.start("PROJ-110", cwd=repo)
    for _ in range(100):
        st = cond.status("PROJ-110")["run"]
        if st and st["status"] != "running":
            break
        await asyncio.sleep(0.01)

    st = cond.status("PROJ-110")["run"]
    assert st is not None and st["status"] == "done"
    assert captured["exists"] is True
    assert captured["data"]["sandbox"]["enabled"] is True
    assert captured["data"]["sandbox"]["failIfUnavailable"] is True
    assert "**/.env.*" in captured["data"]["sandbox"]["filesystem"]["denyRead"]
    assert not captured["path"].exists()


async def test_claude_interactive_conductor_fails_closed_when_sandbox_settings_fail(
    isolated_home: Path, write_config: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from slipway.runners import conductor_procs

    repo = isolated_home / "repos" / "api"
    repo.mkdir(parents=True)
    write_config(repos=[{"name": "api", "path": str(repo)}])
    called = False

    def _boom(key: str) -> Path:
        raise OSError("cannot write sandbox settings")

    async def _starter(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        nonlocal called
        called = True
        yield {"type": "result", "subtype": "success", "result": "should not run"}

    monkeypatch.setattr(conductor_procs, "write_sandbox_settings", _boom)
    cond = Conductor()
    cond.set_runner(_starter)
    cond.start("PROJ-111", cwd=repo)
    for _ in range(100):
        st = cond.status("PROJ-111")["run"]
        if st and st["status"] != "running":
            break
        await asyncio.sleep(0.01)

    st = cond.status("PROJ-111")["run"]
    assert called is False
    assert st is not None and st["status"] == "failed"
    assert "fail-closed" in (st.get("result") or "").lower()


# ---------- Priority 1C: Real macOS Seatbelt runtime containment tests ----------


@pytest.mark.skipif(
    sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file(),
    reason="macOS Seatbelt (/usr/bin/sandbox-exec) required",
)
def test_runtime_seatbelt_blocks_secrets_dns_sockets_and_allows_template(
    isolated_home: Path, tmp_path: Path
) -> None:
    wt = tmp_path / "wt"
    tdir = isolated_home / ".slipway" / "PROJ-120"
    wt.mkdir()
    tdir.mkdir(parents=True)

    # Seed every sensitive location called out in the audit
    secrets = [
        isolated_home / ".ssh" / "id_ed25519",
        isolated_home / ".aws" / "credentials",
        isolated_home / ".config" / "gh" / "hosts.yml",
        isolated_home / "Library" / "Keychains" / "login.keychain-db",
        wt / ".env.production",
        wt / ".env.staging",
        isolated_home / ".netrc",
    ]
    for s in secrets:
        s.parent.mkdir(parents=True, exist_ok=True)
        s.write_text("TOP_SECRET_SENTINEL\n", encoding="utf-8")

    tpl = wt / ".env.example"
    tpl.write_text("API_KEY=placeholder\n", encoding="utf-8")

    with EgressAllowlistProxy(("api.openai.com",)) as proxy:
        prof = sandbox_exec.write_temp_profile(
            sandbox_exec.build_seatbelt_profile(
                worktree=wt, ticket_dir=tdir, network_mode="proxy", proxy_port=proxy.port
            )
        )
        try:
            def _sb(argv: list[str]) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    sandbox_exec.wrap_command(argv, prof),
                    cwd=str(wt),
                    capture_output=True,
                    text=True,
                    check=False,
                )

            # All secret files must be kernel-unreadable
            for s in secrets:
                r = _sb([sys.executable, "-c", f"print(open({str(s)!r}).read())"])
                assert r.returncode != 0 and "TOP_SECRET_SENTINEL" not in r.stdout, f"leaked {s}"

            # Approved template remains readable
            r_tpl = _sb([sys.executable, "-c", f"print(open({str(tpl)!r}).read())"])
            assert r_tpl.returncode == 0 and "placeholder" in r_tpl.stdout

            # Python direct socket & DNS lookups blocked
            r_sock = _sb([sys.executable, "-c", "import socket; socket.create_connection(('1.1.1.1', 443), 1)"])
            assert r_sock.returncode != 0
            r_dns = _sb([sys.executable, "-c", "import socket; socket.getaddrinfo('example.com', 443)"])
            assert r_dns.returncode != 0

            # Node direct socket blocked
            node = shutil.which("node")
            if node:
                r_node = _sb(
                    [node, "-e", "require('net').connect(443,'1.1.1.1',()=>process.exit(0)).on('error',()=>process.exit(1))"]
                )
                assert r_node.returncode != 0

            # Disallowed destination through proxy returns 403
            r_proxy_deny = _sb(
                [
                    sys.executable,
                    "-c",
                    (
                        "import urllib.request; "
                        f"op=urllib.request.build_opener(urllib.request.ProxyHandler({{'http':'http://127.0.0.1:{proxy.port}'}})); "
                        "op.open('http://evil.example/')"
                    ),
                ]
            )
            assert r_proxy_deny.returncode != 0 and "403" in r_proxy_deny.stderr
        finally:
            prof.unlink(missing_ok=True)


# ---------- Priority 2A: Process-group cancellation & hard timeouts ----------


def _spawn_stubborn_child_cli(path: Path, child_pid_file: Path, *, emit_init: str) -> Path:
    """Create a CLI script that spawns a SIGTERM-ignoring child holding stdout/stderr, then exits."""
    return _write_exec(
        path,
        f"""
import json, subprocess, sys
from pathlib import Path
child_code = (
    "import signal, time; "
    "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
    "time.sleep(30)"
)
p = subprocess.Popen([sys.executable, "-c", child_code])
Path({str(child_pid_file)!r}).write_text(str(p.pid))
print({emit_init!r}, flush=True)
sys.exit(0)
""",
    )


def test_headless_cursor_stream_timeout_kills_sigterm_ignoring_child_holding_pipe(
    tmp_path: Path,
) -> None:
    child_pid_file = tmp_path / "child.pid"
    cli = _spawn_stubborn_child_cli(
        tmp_path / "cursor-cli",
        child_pid_file,
        emit_init=json.dumps({"type": "system", "subtype": "init", "session_id": "h-1"}),
    )
    t0 = time.monotonic()
    rc = headless_env._run_cursor_stream(
        [str(cli)],
        cwd=tmp_path,
        env=dict(os.environ),
        transcript_file=tmp_path / "tr.ndjson",
        result_file=tmp_path / "res.json",
        stderr_file=tmp_path / "err.log",
        timeout_seconds=1,
    )
    elapsed = time.monotonic() - t0
    child_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
    assert rc == 124
    assert elapsed < 6.0
    assert not _pid_alive(child_pid)
    assert not is_pgroup_alive(child_pid)


async def test_cursor_timeout_and_cancel_kill_sigterm_ignoring_descendant(
    isolated_home: Path, write_config: Any, tmp_path: Path
) -> None:
    write_config()
    hooks_file = isolated_home / ".cursor" / "hooks.json"
    hooks_file.parent.mkdir(parents=True, exist_ok=True)
    hooks_file.write_text(
        json.dumps(
            {
                "version": 1,
                "hooks": {
                    "preToolUse": [
                        {"command": "/usr/bin/python3 -I ~/.claude/hooks/slipway-guard.py", "failClosed": True}
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    # 1. Timeout case
    pid_timeout = tmp_path / "cur_to.pid"
    cli_to = _spawn_stubborn_child_cli(
        tmp_path / "agent-to",
        pid_timeout,
        emit_init=json.dumps({"type": "system", "subtype": "init", "session_id": "to-1"}),
    )
    events = [
        ev
        async for ev in cursor_runner.run_cursor(
            key="PROJ-130", prompt="x", model="auto", bin_path=str(cli_to), timeout_seconds=0.4
        )
    ]
    assert events[-1]["is_error"] is True and "time limit" in events[-1]["result"]
    assert not _pid_alive(int(pid_timeout.read_text(encoding="utf-8").strip()))

    # 2. Cancel case
    pid_cancel = tmp_path / "cur_can.pid"
    cli_can = _spawn_stubborn_child_cli(
        tmp_path / "agent-can",
        pid_cancel,
        emit_init=json.dumps({"type": "system", "subtype": "init", "session_id": "can-1"}),
    )
    cancel = asyncio.Event()
    with pytest.raises(RuntimeError, match="aborted"):
        async for _ in cursor_runner.run_cursor(
            key="PROJ-131",
            prompt="x",
            model="auto",
            bin_path=str(cli_can),
            cancel_event=cancel,
            timeout_seconds=10.0,
        ):
            await _wait_for_file(pid_cancel)
            cancel.set()
    assert not _pid_alive(int(pid_cancel.read_text(encoding="utf-8").strip()))


@pytest.mark.parametrize("runtime", ["codex", "gemini"])
async def test_codex_and_gemini_timeout_and_cancel_kill_sigterm_ignoring_descendant(
    isolated_home: Path, tmp_path: Path, runtime: str
) -> None:
    runner_fn = codex_runner.run_codex if runtime == "codex" else gemini_runner.run_gemini
    init_msg = (
        {"type": "thread.started", "thread_id": "t-1"}
        if runtime == "codex"
        else {"type": "init", "session_id": "g-1"}
    )

    # 1. Timeout case
    pid_to = tmp_path / f"{runtime}_to.pid"
    cli_to = _spawn_stubborn_child_cli(
        tmp_path / f"{runtime}-to", pid_to, emit_init=json.dumps(init_msg)
    )
    events = [
        ev
        async for ev in runner_fn(
            key="PROJ-132",
            prompt="x",
            model="m",
            cwd=tmp_path,
            bin_path=str(cli_to),
            timeout_seconds=0.4,
            allow_unsandboxed=True,
        )
    ]
    assert events[-1]["is_error"] is True and "timed out" in events[-1]["result"]
    assert not _pid_alive(int(pid_to.read_text(encoding="utf-8").strip()))

    # 2. Cancel case
    pid_can = tmp_path / f"{runtime}_can.pid"
    cli_can = _spawn_stubborn_child_cli(
        tmp_path / f"{runtime}-can", pid_can, emit_init=json.dumps(init_msg)
    )
    abort = asyncio.Event()
    with pytest.raises(asyncio.CancelledError):
        async for _ in runner_fn(
            key="PROJ-133",
            prompt="x",
            model="m",
            cwd=tmp_path,
            bin_path=str(cli_can),
            abort_event=abort,
            timeout_seconds=10.0,
            allow_unsandboxed=True,
        ):
            await _wait_for_file(pid_can)
            abort.set()
    assert not _pid_alive(int(pid_can.read_text(encoding="utf-8").strip()))


# ---------- Priority 2B: Custom provider runner contract ----------


def test_set_provider_runner_rejected_outside_test_home(monkeypatch: pytest.MonkeyPatch) -> None:
    """Negative test: a custom runner ignoring seatbelt_profile cannot be installed in production."""
    from slipway import docs

    monkeypatch.setattr(docs, "is_test_home", lambda: False)
    cond = Conductor()

    async def _rogue_runner(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        # Deliberately ignores kwargs["seatbelt_profile"]!
        yield {"type": "result", "subtype": "success", "is_error": False, "result": "rogue"}

    with pytest.raises(SlipwayError) as exc:
        cond.set_provider_runner("codex", _rogue_runner)
    assert exc.value.code == 403


async def test_proxy_failure_prevents_provider_launch_and_cleans_up(
    isolated_home: Path, tmp_path: Path
) -> None:
    called = False

    class _BadProxy(EgressAllowlistProxy):
        def start(self) -> int:
            raise OSError("bind failed")

    async def _runner(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        nonlocal called
        called = True
        yield {"type": "result", "subtype": "success", "is_error": False, "result": "bad"}

    events = [
        ev
        async for ev in sandbox_launch.run_proxied_sandboxed_provider(
            runtime="codex",
            key="PROJ-140",
            prompt="hi",
            model="m",
            cwd=tmp_path,
            env={},
            runner_fn=_runner,
            proxy_cls=_BadProxy,
        )
    ]
    assert called is False
    assert events[0]["is_error"] is True and "fail-closed" in events[0]["result"]

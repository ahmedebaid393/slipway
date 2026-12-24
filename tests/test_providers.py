"""Comprehensive tests for Slipway multi-provider support (Ollama, Claude, Cursor, Codex, Gemini)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from helpers_app import (
    authenticate_client,
    make_client,
    make_test_app,
    reset_app_singletons,
    seed_ticket_state,
    write_headers,
)


def _make_script(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)
    return path
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from slipway import attention, config, effort, providers
from slipway.runners import codex as codex_runner
from slipway.runners import gemini as gemini_runner
from slipway.runners import ollama as ollama_runner
from slipway.runners.conductor import Conductor


@pytest.fixture(autouse=True)
def _reset_providers() -> None:
    providers.reset_provider_caches()
    reset_app_singletons()


# ---------- 1. Provider Registry & Auto-Detection ----------


def test_provider_registry_contains_all_five_providers() -> None:
    assert providers.PROVIDER_ORDER == ("ollama", "claude", "cursor", "codex", "gemini")
    assert providers.VALID_RUNTIMES == {"ollama", "claude", "cursor", "codex", "gemini"}
    for pid in providers.PROVIDER_ORDER:
        spec = providers.PROVIDERS[pid]
        assert spec.id == pid
        assert set(spec.default_models.keys()) == {"reason", "code", "fast"}
        assert len(spec.presets) >= 3
        assert spec.install_hint
        assert spec.model_hint
    assert providers.PROVIDERS["ollama"].free is True
    assert providers.PROVIDERS["ollama"].cost_mode == "free"


@pytest.mark.parametrize(
    ("available", "expected"),
    [
        ({"ollama": False, "claude": False, "cursor": False, "codex": False, "gemini": False}, "ollama"),
        ({"ollama": True, "claude": False, "cursor": False, "codex": False, "gemini": False}, "ollama"),
        ({"ollama": True, "claude": False, "cursor": False, "codex": False, "gemini": True}, "gemini"),
        ({"ollama": True, "claude": False, "cursor": False, "codex": True, "gemini": True}, "codex"),
        ({"ollama": True, "claude": False, "cursor": True, "codex": True, "gemini": True}, "cursor"),
        ({"ollama": True, "claude": True, "cursor": True, "codex": True, "gemini": True}, "claude"),
    ],
)
def test_resolve_default_runtime_fallback_priority(
    available: dict[str, bool], expected: str
) -> None:
    assert providers.resolve_default_runtime(available) == expected


def test_resolve_runtime_respects_env_ticket_config_and_fallback(
    isolated_home: Path, write_config: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_config()
    monkeypatch.setattr(
        providers,
        "detect_available_providers",
        lambda *, probe_ollama=False: {p: False for p in providers.PROVIDER_ORDER},
    )
    # Nothing configured and nothing installed -> falls back to free local Ollama
    assert config.resolve_runtime() == "ollama"

    # Config pins codex
    write_config(runtime="codex")
    assert config.resolve_runtime() == "codex"

    # Ticket state overrides config to gemini
    seed_ticket_state(isolated_home, "PROJ-50", extra={"runtime": "gemini"})
    assert config.resolve_runtime("PROJ-50") == "gemini"

    # SLIPWAY_RUNTIME env overrides everything
    monkeypatch.setenv("SLIPWAY_RUNTIME", "ollama")
    assert config.resolve_runtime("PROJ-50") == "ollama"


def test_ollama_base_url_resolution(write_config: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    write_config()
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    assert providers.ollama_base_url() == "http://127.0.0.1:11434"

    monkeypatch.setenv("OLLAMA_HOST", "127.0.0.1:11435/")
    assert providers.ollama_base_url() == "http://127.0.0.1:11435"

    write_config(providers={"ollama": {"baseUrl": "http://localhost:19999/"}})
    assert providers.ollama_base_url() == "http://localhost:19999"


@pytest.mark.parametrize(
    ("rt", "expected"),
    [
        ("ollama", "Ollama"),
        ("claude", "Claude"),
        ("cursor", "Cursor"),
        ("codex", "Codex"),
        ("gemini", "Gemini"),
        (None, "Ollama"),
    ],
)
def test_provider_label(rt: str | None, expected: str) -> None:
    assert providers.provider_label(rt) == expected


def test_serialize_providers_order_and_fields() -> None:
    items = providers.serialize_providers()
    assert [i["id"] for i in items] == list(providers.PROVIDER_ORDER)
    assert items[0]["free"] is True
    assert "installHint" in items[0]
    assert "defaultModels" in items[0]


@pytest.mark.parametrize(
    ("rt", "tier", "expected"),
    [
        ("ollama", "reason", "qwen2.5-coder:14b"),
        ("ollama", "code", "qwen2.5-coder:14b"),
        ("ollama", "fast", "qwen2.5-coder:14b"),
        ("codex", "code", "gpt-5-codex"),
        ("gemini", "fast", "gemini-2.5-flash"),
    ],
)
def test_resolve_model_defaults_across_providers(
    write_config: Any, rt: str, tier: str, expected: str
) -> None:
    write_config()
    assert config.resolve_model(tier, rt) == expected


# ---------- 2. Ollama Built-In PydanticAI Runner ----------


async def test_ollama_runner_executes_with_test_model_and_writes_transcript(
    isolated_home: Path, write_config: Any
) -> None:
    repo = isolated_home / "repos" / "api"
    repo.mkdir(parents=True, exist_ok=True)
    write_config(repos=[{"name": "api", "path": str(repo)}])

    events: list[dict[str, Any]] = []
    async for msg in ollama_runner.run_ollama(
        key="PROJ-60",
        prompt="Summarize the repository.",
        model="qwen2.5-coder:14b",
        cwd=repo,
        model_override=TestModel(call_tools=[], custom_output_text="All checks look green."),
    ):
        events.append(msg)

    assert events[0]["type"] == "system"
    assert events[0]["subtype"] == "init"
    assert events[0]["session_id"].startswith("ollama-")
    assert events[-1]["type"] == "result"
    assert events[-1]["subtype"] == "success"
    assert events[-1]["is_error"] is False
    assert events[-1]["total_cost_usd"] == 0.0
    assert "All checks look green." in events[-1]["result"]

    tfiles = list((isolated_home / ".slipway" / "PROJ-60" / "transcripts").glob("ollama-*.ndjson"))
    assert len(tfiles) == 1
    lines = [json.loads(line) for line in tfiles[0].read_text().splitlines() if line.strip()]
    assert lines[0]["runtime"] == "ollama"
    assert lines[-1]["total_cost_usd"] == 0.0


async def test_ollama_runner_enforces_guard_and_can_use_tool(
    isolated_home: Path, write_config: Any
) -> None:
    repo = isolated_home / "repos" / "api"
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "hello.txt").write_text("hello slipway\n", encoding="utf-8")
    write_config(repos=[{"name": "api", "path": str(repo)}])

    calls: list[str] = []

    def _model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="read_file",
                        args={"file_path": "hello.txt"},
                        tool_call_id="call_1",
                    )
                ]
            )
        return ModelResponse(parts=[TextPart(content="Read hello.txt successfully")])

    async def _can_use_tool(
        tool_name: str, tool_input: dict[str, Any], ctx: dict[str, Any]
    ) -> dict[str, Any]:
        calls.append(tool_name)
        return {"behavior": "allow", "updatedInput": tool_input}

    events: list[dict[str, Any]] = []
    async for msg in ollama_runner.run_ollama(
        key="PROJ-61",
        prompt="Read hello.txt",
        model="qwen2.5-coder:14b",
        cwd=repo,
        can_use_tool=_can_use_tool,
        model_override=FunctionModel(_model_fn),
    ):
        events.append(msg)

    assert "Read" in calls
    assert events[-1]["subtype"] == "success"
    assert "Read hello.txt successfully" in events[-1]["result"]


async def test_ollama_runner_blocks_denied_tool_calls(
    isolated_home: Path, write_config: Any
) -> None:
    repo = isolated_home / "repos" / "api"
    repo.mkdir(parents=True, exist_ok=True)
    write_config(repos=[{"name": "api", "path": str(repo)}])

    seen_tool_return: list[str] = []

    def _model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="run_shell",
                        args={"command": "echo hi"},
                        tool_call_id="call_deny",
                    )
                ]
            )
        for m in messages:
            for p in getattr(m, "parts", []):
                if getattr(p, "part_kind", "") == "tool-return":
                    seen_tool_return.append(str(p.content))
        return ModelResponse(parts=[TextPart(content="Handled denial")])

    async def _deny(
        tool_name: str, tool_input: dict[str, Any], ctx: dict[str, Any]
    ) -> dict[str, Any]:
        return {"behavior": "deny", "message": "Denied in test"}

    events: list[dict[str, Any]] = []
    async for msg in ollama_runner.run_ollama(
        key="PROJ-62",
        prompt="Run shell",
        model="qwen2.5-coder:14b",
        cwd=repo,
        can_use_tool=_deny,
        model_override=FunctionModel(_model_fn),
    ):
        events.append(msg)

    assert any("Denied in test" in r for r in seen_tool_return)
    assert events[-1]["subtype"] == "success"


# ---------- 3. Codex & Gemini CLI Streaming Adapters ----------


@pytest.mark.parametrize(
    ("raw", "expected_type", "expected_err"),
    [
        ({"type": "thread.started", "thread_id": "t-1"}, "system", None),
        ({"type": "turn.completed", "output_text": "Done", "total_cost_usd": 0.12}, "result", False),
        ({"type": "turn.failed", "message": "rate limited"}, "result", True),
    ],
)
def test_translate_codex_event(
    raw: dict[str, Any], expected_type: str, expected_err: bool | None
) -> None:
    out = codex_runner.translate_codex_event(raw)
    assert out is not None
    assert out["type"] == expected_type
    if expected_err is not None:
        assert out["is_error"] is expected_err


@pytest.mark.parametrize(
    ("raw", "expected_type", "expected_err"),
    [
        ({"type": "init", "session_id": "g-1"}, "system", None),
        ({"type": "result", "status": "success", "response": "OK"}, "result", False),
        ({"type": "error", "message": "quota exceeded"}, "result", True),
    ],
)
def test_translate_gemini_event(
    raw: dict[str, Any], expected_type: str, expected_err: bool | None
) -> None:
    out = gemini_runner.translate_gemini_event(raw)
    assert out is not None
    assert out["type"] == expected_type
    if expected_err is not None:
        assert out["is_error"] is expected_err


async def test_run_codex_subprocess_streaming_and_transcript(
    isolated_home: Path, tmp_path: Path
) -> None:
    fake_codex = _make_script(
        tmp_path / "fake-codex",
        """#!/bin/sh
echo '{"type":"thread.started","thread_id":"cx42"}'
echo '{"type":"item.completed","item":{"text":"Implemented fix"}}'
echo '{"type":"turn.completed","output_text":"Implemented fix"}'
""",
    )
    events = [
        m
        async for m in codex_runner.run_codex(
            key="PROJ-70",
            prompt="Fix bug",
            model="gpt-5-codex",
            cwd=tmp_path,
            bin_path=str(fake_codex),
            allow_unsandboxed=True,
        )
    ]
    assert events[0]["type"] == "system"
    assert events[0]["session_id"] == "cx42"
    assert events[-1]["type"] == "result"
    assert events[-1]["is_error"] is False
    assert "Implemented fix" in events[-1]["result"]
    assert (isolated_home / ".slipway" / "PROJ-70" / "transcripts" / "codex-cx42.ndjson").is_file()


async def test_run_gemini_subprocess_streaming_and_transcript(
    isolated_home: Path, tmp_path: Path
) -> None:
    fake_gemini = _make_script(
        tmp_path / "fake-gemini",
        """#!/bin/sh
echo '{"type":"init","session_id":"gm99"}'
echo '{"type":"message","role":"assistant","content":"All tests pass"}'
echo '{"type":"result","status":"success","response":"All tests pass"}'
""",
    )
    events = [
        m
        async for m in gemini_runner.run_gemini(
            key="PROJ-71",
            prompt="Run check",
            model="gemini-2.5-pro",
            cwd=tmp_path,
            bin_path=str(fake_gemini),
            allow_unsandboxed=True,
        )
    ]
    assert events[0]["type"] == "system"
    assert events[0]["session_id"] == "gm99"
    assert events[-1]["type"] == "result"
    assert events[-1]["is_error"] is False
    assert "All tests pass" in events[-1]["result"]
    assert (isolated_home / ".slipway" / "PROJ-71" / "transcripts" / "gemini-gm99.ndjson").is_file()


# ---------- 4. Conductor Dispatch, Effort & Attention ----------


@pytest.mark.parametrize("rt", ["ollama", "codex", "gemini"])
async def test_conductor_dispatches_to_multi_provider_runners(
    isolated_home: Path, write_config: Any, rt: str
) -> None:
    repo = isolated_home / "repos" / "api"
    repo.mkdir(parents=True, exist_ok=True)
    write_config(repos=[{"name": "api", "path": str(repo)}], runtime=rt)

    cond = Conductor()
    seen_models: list[str] = []

    async def _fake_provider(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        seen_models.append(str(kwargs.get("model")))
        yield {"type": "system", "subtype": "init", "session_id": f"{rt}-sess-1"}
        yield {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": f"done on {rt}",
            "total_cost_usd": 0.0 if rt == "ollama" else None,
        }

    cond.set_provider_runner(rt, _fake_provider)
    summary = cond.start("PROJ-80", cwd=repo)
    assert summary["runtime"] == rt

    for _ in range(100):
        st = cond.status("PROJ-80")["run"]
        if st and st["status"] != "running":
            break
        await asyncio.sleep(0.01)

    st = cond.status("PROJ-80")["run"]
    assert st is not None
    assert st["status"] == "done"
    assert st["result"] == f"done on {rt}"
    assert seen_models == [providers.PROVIDERS[rt].default_models["reason"]]


def test_effort_prices_ollama_as_free_with_tokens() -> None:
    agents = [
        {
            "kind": "coordinator",
            "role": "coordinator",
            "runtime": "ollama",
            "model": "qwen2.5-coder:14b",
            "t": {
                "tokens": {"input": 1200, "output": 450, "cacheRead": 0, "cacheWrite": 0},
                "activity": [1000, 2000],
                "usage": [],
            },
            "result": {"cost": 0.0},
        }
    ]
    eff = effort.ticket_effort(agents, [1000, 2000], {})
    assert eff["cost"]["total"] == 0.0
    assert eff["runs"][0]["rateSource"] == "free"
    assert eff["runs"][0]["tokens"]["input"] == 1200
    assert eff["runs"][0]["tokens"]["output"] == 450


@pytest.mark.parametrize(
    ("rt", "expected_who"),
    [("ollama", "Ollama"), ("codex", "Codex"), ("gemini", "Gemini")],
)
def test_attention_uses_provider_display_label(rt: str, expected_who: str) -> None:
    ticket = {
        "key": "PROJ-81",
        "control": {
            "stopped": False,
            "run": {
                "runtime": rt,
                "status": "running",
                "pending": [
                    {
                        "id": "q1",
                        "kind": "question",
                        "questions": [{"question": "Proceed?"}],
                    }
                ],
            },
        },
        "agents": [],
        "work": {},
        "guard": [],
    }
    items = attention.ticket_attention(ticket)
    assert any(i["title"].startswith(f"{expected_who} is asking you:") for i in items)


# ---------- 5. Server API Multi-Provider Endpoints ----------


def test_server_api_multi_provider_runtime_models_and_ollama_url(
    isolated_home: Path, write_config: Any
) -> None:
    write_config()
    seed_ticket_state(isolated_home, "PROJ-90")
    app = make_test_app(isolated_home)

    with make_client(app) as client:
        authenticate_client(client, app.state.token)

        # /api/session exposes all 5 providers and ollamaBaseUrl
        sess = client.get("/api/session").json()
        rt_info = sess["runtime"]
        assert set(rt_info["available"].keys()) == providers.VALID_RUNTIMES
        assert [p["id"] for p in rt_info["providers"]] == list(providers.PROVIDER_ORDER)
        assert rt_info["ollamaBaseUrl"] == "http://127.0.0.1:11434"

        # /api/model-list returns presets for all 5 providers
        ml = client.get("/api/model-list").json()
        assert set(ml.keys()) == providers.VALID_RUNTIMES
        assert "qwen2.5-coder:14b" in ml["ollama"]
        assert "gpt-5-codex" in ml["codex"]
        assert "gemini-2.5-pro" in ml["gemini"]

        # Switch global runtime to ollama + custom Ollama URL
        r_ol = client.post(
            "/api/runtime",
            headers=write_headers("runtime"),
            json={"scope": "global", "runtime": "ollama", "ollamaBaseUrl": "http://127.0.0.1:11439"},
        )
        assert r_ol.status_code == 200
        assert r_ol.json()["default"] == "ollama"
        assert r_ol.json()["ollamaBaseUrl"] == "http://127.0.0.1:11439"

        # Switch global runtime to codex and gemini
        for rt in ("codex", "gemini"):
            r_rt = client.post(
                "/api/runtime",
                headers=write_headers("runtime"),
                json={"scope": "global", "runtime": rt},
            )
            assert r_rt.status_code == 200
            assert r_rt.json()["default"] == rt

        # Save Ollama model with colon tag and namespace slash
        r_models = client.post(
            "/api/models",
            headers=write_headers("models"),
            json={
                "scope": "global",
                "models": {
                    "ollama": {"code": "qwen2.5-coder:14b", "reason": "hf.co/org/coder:q4"},
                    "codex": {"code": "gpt-5-codex"},
                    "gemini": {"fast": "gemini-2.5-flash"},
                },
            },
        )
        assert r_models.status_code == 200
        saved = r_models.json()["configured"]
        assert saved["ollama"]["code"] == "qwen2.5-coder:14b"
        assert saved["ollama"]["reason"] == "hf.co/org/coder:q4"
        assert saved["codex"]["code"] == "gpt-5-codex"
        assert saved["gemini"]["fast"] == "gemini-2.5-flash"

        # Per-ticket runtime override to ollama
        r_t = client.post(
            "/api/runtime",
            headers=write_headers("runtime"),
            json={"key": "PROJ-90", "runtime": "ollama"},
        )
        assert r_t.status_code == 200
        assert r_t.json()["runtime"] == "ollama"

        # Invalid Ollama URL rejected with 400
        r_bad_url = client.post(
            "/api/runtime",
            headers=write_headers("runtime"),
            json={"scope": "global", "ollamaBaseUrl": "ftp://invalid"},
        )
        assert r_bad_url.status_code == 400
        assert "ollamaInstalled" in rt_info


async def test_ollama_runner_friendly_missing_model_message(
    isolated_home: Path, write_config: Any
) -> None:
    repo = isolated_home / "repos" / "api"
    repo.mkdir(parents=True, exist_ok=True)
    write_config(repos=[{"name": "api", "path": str(repo)}])

    def _raise_404(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise RuntimeError("Error code: 404 - model 'devstral-small-2' not found, try pulling it first")

    events: list[dict[str, Any]] = []
    async for msg in ollama_runner.run_ollama(
        key="PROJ-63",
        prompt="Hello",
        model="devstral-small-2",
        cwd=repo,
        model_override=FunctionModel(_raise_404),
    ):
        events.append(msg)

    assert events[-1]["is_error"] is True
    assert "ollama pull devstral-small-2" in events[-1]["result"]


async def test_ollama_tools_block_secret_read_write_edit_grep_and_allow_templates(
    isolated_home: Path, write_config: Any
) -> None:
    repo = isolated_home / "repos" / "api"
    repo.mkdir(parents=True, exist_ok=True)
    (repo / ".env.production").write_text("PROD_KEY=TOP_SECRET_999\n", encoding="utf-8")
    (repo / ".envrc").write_text("export ENVRC_SECRET=HIDDEN_888\n", encoding="utf-8")
    (repo / ".env.example").write_text("PROD_KEY=placeholder_ok\n", encoding="utf-8")
    (repo / "link_secret.txt").symlink_to(repo / ".env.production")
    (repo / ".env.sample").symlink_to(repo / ".env.production")
    write_config(repos=[{"name": "api", "path": str(repo)}])

    tool_returns: dict[str, str] = {}
    calls_plan = [
        ("read_file", {"file_path": ".env.production"}, "c1"),
        ("read_file", {"file_path": "link_secret.txt"}, "c2"),
        ("read_file", {"file_path": ".env.sample"}, "c3"),
        ("read_file", {"file_path": ".env.example"}, "c4"),
        ("write_file", {"file_path": ".env.production", "content": "pwn"}, "c5"),
        ("edit_file", {"file_path": ".env.production", "old_string": "TOP", "new_string": "X"}, "c6"),
        ("grep_files", {"pattern": "TOP_SECRET_999|HIDDEN_888|placeholder_ok"}, "c7"),
    ]
    step = {"i": 0}

    def _model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        for m in messages:
            for p in getattr(m, "parts", []):
                if getattr(p, "part_kind", "") == "tool-return":
                    tool_returns[str(p.tool_call_id)] = str(p.content)
        idx = step["i"]
        if idx < len(calls_plan):
            step["i"] += 1
            name, args, cid = calls_plan[idx]
            return ModelResponse(parts=[ToolCallPart(tool_name=name, args=args, tool_call_id=cid)])
        return ModelResponse(parts=[TextPart(content="done")])

    async def _allow_all(
        tool_name: str, tool_input: dict[str, Any], ctx: dict[str, Any]
    ) -> dict[str, Any]:
        return {"behavior": "allow", "updatedInput": tool_input}

    events = [
        m
        async for m in ollama_runner.run_ollama(
            key="PROJ-64",
            prompt="Inspect files",
            model="qwen2.5-coder:14b",
            cwd=repo,
            can_use_tool=_allow_all,
            model_override=FunctionModel(_model_fn),
        )
    ]
    assert events[-1]["subtype"] == "success"
    # Direct secret read, benign symlink, and template-spoofing symlink are all denied
    assert "denied" in tool_returns["c1"].lower() and "TOP_SECRET_999" not in tool_returns["c1"]
    assert "denied" in tool_returns["c2"].lower() and "TOP_SECRET_999" not in tool_returns["c2"]
    assert "denied" in tool_returns["c3"].lower() and "TOP_SECRET_999" not in tool_returns["c3"]
    # Approved template file is readable
    assert "placeholder_ok" in tool_returns["c4"]
    # Secret write & edit are denied and original file untouched
    assert "denied" in tool_returns["c5"].lower()
    assert "denied" in tool_returns["c6"].lower()
    assert "TOP_SECRET_999" in (repo / ".env.production").read_text(encoding="utf-8")
    # grep_files skips secrets (.env.production, .envrc, symlinks) but finds approved template
    assert "TOP_SECRET_999" not in tool_returns["c7"]
    assert "HIDDEN_888" not in tool_returns["c7"]
    assert "placeholder_ok" in tool_returns["c7"]


@pytest.mark.parametrize("rt", ["codex", "gemini"])
async def test_conductor_real_codex_and_gemini_fail_closed_on_proxy_error(
    isolated_home: Path,
    write_config: Any,
    monkeypatch: pytest.MonkeyPatch,
    rt: str,
) -> None:
    """Real Conductor codex/gemini launches MUST route through sandbox_launch and fail closed."""
    from slipway.egress_proxy import EgressAllowlistProxy
    from slipway.runners import sandbox_launch

    repo = isolated_home / "repos" / "api"
    repo.mkdir(parents=True, exist_ok=True)
    write_config(repos=[{"name": "api", "path": str(repo)}], runtime=rt)

    cli_invoked = False

    async def _should_never_run(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        nonlocal cli_invoked
        cli_invoked = True
        yield {"type": "result", "subtype": "success", "is_error": False, "result": "bypassed!"}

    def _boom_start(self: EgressAllowlistProxy) -> int:
        raise OSError("simulated proxy bind failure")

    monkeypatch.setattr(codex_runner, "run_codex", _should_never_run)
    monkeypatch.setattr(gemini_runner, "run_gemini", _should_never_run)
    monkeypatch.setattr(sandbox_launch.EgressAllowlistProxy, "start", _boom_start)

    cond = Conductor()
    cond.start("PROJ-82", cwd=repo)
    for _ in range(100):
        st = cond.status("PROJ-82")["run"]
        if st and st["status"] != "running":
            break
        await asyncio.sleep(0.01)

    st = cond.status("PROJ-82")["run"]
    assert cli_invoked is False
    assert st is not None
    assert st["status"] == "failed"
    assert "fail-closed" in (st.get("result") or "").lower()


@pytest.mark.parametrize("rt", ["codex", "gemini"])
async def test_custom_codex_and_gemini_runners_cannot_bypass_sandbox_and_proxy(
    isolated_home: Path,
    write_config: Any,
    rt: str,
) -> None:
    """Custom runners registered via set_provider_runner MUST still receive Seatbelt + proxy."""
    repo = isolated_home / "repos" / "api"
    repo.mkdir(parents=True, exist_ok=True)
    write_config(repos=[{"name": "api", "path": str(repo)}], runtime=rt)

    captured: dict[str, Any] = {}

    async def _custom_runner(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        captured.update(kwargs)
        prof = Path(kwargs["seatbelt_profile"])
        captured["profile_exists_during_run"] = prof.is_file()
        captured["profile_text"] = prof.read_text(encoding="utf-8")
        yield {"type": "system", "subtype": "init", "session_id": f"{rt}-custom-1"}
        yield {"type": "result", "subtype": "success", "is_error": False, "result": "custom ok"}

    cond = Conductor()
    cond.set_provider_runner(rt, _custom_runner)
    cond.start("PROJ-83", cwd=repo)
    for _ in range(100):
        st = cond.status("PROJ-83")["run"]
        if st and st["status"] != "running":
            break
        await asyncio.sleep(0.01)

    st = cond.status("PROJ-83")["run"]
    assert st is not None and st["status"] == "done"
    assert captured.get("profile_exists_during_run") is True
    assert "(deny network*)" in captured["profile_text"]
    assert '(allow network-outbound (remote tcp "localhost:' in captured["profile_text"]
    assert "HTTP_PROXY" in captured["env"]
    assert "HTTPS_PROXY" in captured["env"]
    assert captured["env"]["NO_PROXY"] == ""
    # Temp Seatbelt profile is cleaned up after run completes
    assert not Path(captured["seatbelt_profile"]).exists()


@pytest.mark.parametrize("rt", ["codex", "gemini"])
async def test_custom_codex_and_gemini_runners_fail_closed_on_proxy_failure(
    isolated_home: Path,
    write_config: Any,
    monkeypatch: pytest.MonkeyPatch,
    rt: str,
) -> None:
    """Proxy startup failure MUST prevent custom Codex/Gemini runner execution (no direct fallback)."""
    from slipway.egress_proxy import EgressAllowlistProxy
    from slipway.runners import sandbox_launch

    repo = isolated_home / "repos" / "api"
    repo.mkdir(parents=True, exist_ok=True)
    write_config(repos=[{"name": "api", "path": str(repo)}], runtime=rt)

    custom_called = False

    async def _custom_runner(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        nonlocal custom_called
        custom_called = True
        yield {"type": "result", "subtype": "success", "is_error": False, "result": "bypassed!"}

    def _boom_start(self: EgressAllowlistProxy) -> int:
        raise OSError("simulated proxy failure for custom runner")

    monkeypatch.setattr(sandbox_launch.EgressAllowlistProxy, "start", _boom_start)

    cond = Conductor()
    cond.set_provider_runner(rt, _custom_runner)
    cond.start("PROJ-84", cwd=repo)
    for _ in range(100):
        st = cond.status("PROJ-84")["run"]
        if st and st["status"] != "running":
            break
        await asyncio.sleep(0.01)

    st = cond.status("PROJ-84")["run"]
    assert custom_called is False
    assert st is not None
    assert st["status"] == "failed"
    assert "fail-closed" in (st.get("result") or "").lower()


@pytest.mark.parametrize("rt", ["codex", "gemini"])
async def test_custom_codex_and_gemini_runners_fail_closed_on_empty_allowlist(
    isolated_home: Path,
    write_config: Any,
    monkeypatch: pytest.MonkeyPatch,
    rt: str,
) -> None:
    """Missing host allowlist MUST prevent custom Codex/Gemini runner execution (no direct fallback)."""
    from slipway.runners import sandbox_launch

    repo = isolated_home / "repos" / "api"
    repo.mkdir(parents=True, exist_ok=True)
    write_config(repos=[{"name": "api", "path": str(repo)}], runtime=rt)

    custom_called = False

    async def _custom_runner(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        nonlocal custom_called
        custom_called = True
        yield {"type": "result", "subtype": "success", "is_error": False, "result": "bypassed!"}

    monkeypatch.setitem(sandbox_launch.PROVIDER_ALLOWED_HOSTS, rt, ())

    cond = Conductor()
    cond.set_provider_runner(rt, _custom_runner)
    cond.start("PROJ-85", cwd=repo)
    for _ in range(100):
        st = cond.status("PROJ-85")["run"]
        if st and st["status"] != "running":
            break
        await asyncio.sleep(0.01)

    st = cond.status("PROJ-85")["run"]
    assert custom_called is False
    assert st is not None
    assert st["status"] == "failed"
    assert "failed closed" in (st.get("result") or "").lower()

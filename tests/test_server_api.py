"""Comprehensive REST API & security tests for `slipway.server.app` (`create_app()`)."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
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

from slipway import lock as run_lock
from slipway.docs import IMAGE_MAX, add_comment
from slipway.runners import jira
from slipway.runners.conductor import Conductor
from slipway.server.app import COOKIE_NAME, load_or_create_token
from slipway.state import read_state

PORT = 4370
VALID_PNG = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


@pytest.fixture(autouse=True)
def _clean_singletons(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("SLIPWAY_UI_TEST_LOGIN", "octocat")
    reset_app_singletons()
    yield
    reset_app_singletons()


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
        shell=False,
    )


# ---------- Security: Token, Host, Methods, CSP, Cookie Swap, Static Assets ----------


def test_load_or_create_token_creates_0600_file(isolated_home: Path) -> None:
    tok1 = load_or_create_token()
    token_file = isolated_home / ".slipway" / ".ui-token"
    assert token_file.is_file()
    assert (token_file.stat().st_mode & 0o777) == 0o600
    assert load_or_create_token() == tok1


def test_load_or_create_token_rotates_on_loose_permissions_or_new_link(isolated_home: Path) -> None:
    tok1 = load_or_create_token()
    token_file = isolated_home / ".slipway" / ".ui-token"
    os.chmod(token_file, 0o644)
    tok2 = load_or_create_token()
    assert tok2 != tok1
    assert (token_file.stat().st_mode & 0o777) == 0o600
    tok3 = load_or_create_token(new_link=True)
    assert tok3 != tok2


@pytest.mark.parametrize("bad_host", ["evil.example:4370", "127.0.0.1:9999", "attacker.local"])
def test_rejects_foreign_host_header(tmp_path: Path, write_config: Any, bad_host: str) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        r = client.get("/api/session", headers={"Host": bad_host})
        assert r.status_code == 403
        assert r.text == "forbidden host"


def test_accepts_localhost_host_header(tmp_path: Path, write_config: Any) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        r = client.get("/api/session", headers={"Host": f"localhost:{PORT}"})
        assert r.status_code == 200


@pytest.mark.parametrize("method", ["PUT", "DELETE", "PATCH"])
def test_rejects_disallowed_http_methods(tmp_path: Path, write_config: Any, method: str) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        assert client.request(method, "/api/session").status_code == 405


def test_cookie_swap_rejects_wrong_token(tmp_path: Path, write_config: Any) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        r = client.get("/?t=wrong-token-value", follow_redirects=False)
        assert r.status_code == 403


def test_cookie_swap_sets_httponly_samesite_strict_cookie_and_valid_hash_route(
    tmp_path: Path,
    write_config: Any,
) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        ok = client.get(f"/?t={app.state.token}&r=%23/PROJ-12/review", follow_redirects=False)
        assert ok.status_code == 302
        assert ok.headers["location"] == "/#/PROJ-12/review"
        set_cookie = ok.headers["set-cookie"].lower()
        assert f"{COOKIE_NAME}=" in set_cookie
        assert "httponly" in set_cookie
        assert "samesite=strict" in set_cookie


def test_cookie_swap_strips_untrusted_redirect_route(tmp_path: Path, write_config: Any) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        r = client.get(f"/?t={app.state.token}&r=//evil.example/phish", follow_redirects=False)
        assert r.status_code == 302
        assert r.headers["location"] == "/"


def test_root_injects_unique_csp_nonce_and_security_headers(tmp_path: Path, write_config: Any) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        r1 = client.get("/")
        r2 = client.get("/")
        assert r1.status_code == 200
        assert r1.headers["x-content-type-options"] == "nosniff"
        assert r1.headers["x-frame-options"] == "DENY"
        assert r1.headers["referrer-policy"] == "no-referrer"
        assert r1.headers["cache-control"] == "no-store"
        assert f"ws://127.0.0.1:{PORT}" in r1.headers["content-security-policy"]
        assert f"ws://localhost:{PORT}" in r1.headers["content-security-policy"]

        m1 = re.search(r'<meta name="slipway-nonce" content="([^"]+)">', r1.text)
        m2 = re.search(r'<meta name="slipway-nonce" content="([^"]+)">', r2.text)
        assert m1 and m2 and m1.group(1) != m2.group(1)
        assert f"'nonce-{m1.group(1)}'" in r1.headers["content-security-policy"]


def test_root_returns_503_when_dist_unbuilt(tmp_path: Path, write_config: Any) -> None:
    write_config()
    empty_dist = tmp_path / "empty-dist"
    empty_dist.mkdir()
    app = make_test_app(tmp_path, port=PORT, dist_dir=empty_dist)
    with make_client(app, port=PORT) as client:
        r = client.get("/")
        assert r.status_code == 503
        assert "isn't built yet" in r.text


def test_static_assets_serve_allowlisted_mimes_and_block_others(tmp_path: Path, write_config: Any) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        js = client.get("/assets/app.js")
        assert js.status_code == 200 and "text/javascript" in js.headers["content-type"]
        css = client.get("/assets/style.css")
        assert css.status_code == 200 and "text/css" in css.headers["content-type"]
        assert client.get("/secret.txt").status_code == 404
        assert client.get("/../secret.txt").status_code == 404


# ---------- CSRF / Write POST Guards ----------


def test_write_post_rejects_foreign_origin(tmp_path: Path, write_config: Any) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)
        r = client.post(
            "/api/override",
            headers={"Origin": "http://evil.example", "X-Slipway-Action": "override", "Content-Type": "application/json"},
            json={"key": "PROJ-1", "kind": "review"},
        )
        assert r.status_code == 403


def test_write_post_rejects_wrong_action_header(tmp_path: Path, write_config: Any) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)
        r = client.post("/api/override", headers=write_headers("wrong", port=PORT), json={})
        assert r.status_code == 403


def test_write_post_rejects_non_json_content_type(tmp_path: Path, write_config: Any) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)
        r = client.post(
            "/api/override",
            headers=write_headers("override", port=PORT, content_type="text/plain"),
            content="{}",
        )
        assert r.status_code == 403


def test_write_post_requires_auth_cookie(tmp_path: Path, write_config: Any) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        r = client.post(
            "/api/override",
            headers=write_headers("override", port=PORT),
            json={"key": "PROJ-1", "kind": "review"},
        )
        assert r.status_code == 401


def test_write_post_rejects_oversized_and_malformed_json(tmp_path: Path, write_config: Any) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)
        r_big = client.post(
            "/api/override",
            headers=write_headers("override", port=PORT),
            content=b'{"x":"' + (b"a" * 17000) + b'"}',
        )
        assert r_big.status_code == 413
        assert client.post("/api/override", headers=write_headers("override", port=PORT), content=b"{bad").status_code == 400
        assert client.post("/api/override", headers=write_headers("override", port=PORT), content=b"[1,2]").status_code == 400


# ---------- GET API routes ----------


def test_get_session_unauthenticated_and_authenticated(tmp_path: Path, write_config: Any) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        unauth = client.get("/api/session").json()
        assert unauth["canWrite"] is False
        assert unauth["login"] is None
        assert unauth["project"] == "PROJ"
        assert unauth["repos"] == ["api"]

        authenticate_client(client, app.state.token)
        auth = client.get("/api/session").json()
        assert auth["canWrite"] is True
        assert auth["login"] == "octocat"


def test_get_overview_returns_tickets_kpis_and_build(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
) -> None:
    write_config()
    seed_ticket_state(isolated_home, "PROJ-1", stage="refine")
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        resp = client.get("/api/overview")
        assert resp.status_code == 200
        data = resp.json()
        assert data["restartPending"] is False
        assert isinstance(data["build"], str) and len(data["build"]) == 12
        assert any(t["key"] == "PROJ-1" for t in data["tickets"])
        assert "kpis" in data


def test_get_docs_returns_summary_and_rejects_bad_key(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
) -> None:
    write_config()
    tdir = seed_ticket_state(isolated_home, "PROJ-2", stage="refine")
    (tdir / "refined.md").write_text("# PROJ-2\n\n## Goal\nBuild it.\n", encoding="utf-8")

    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        summary = client.get("/api/docs?key=PROJ-2")
        assert summary.status_code == 200
        assert any(d["doc"] == "refined" for d in summary.json()["docs"])
        assert client.get("/api/docs?key=invalid").status_code == 400


def test_get_doc_returns_etag_and_304_not_modified(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
) -> None:
    write_config()
    tdir = seed_ticket_state(isolated_home, "PROJ-2", stage="refine")
    (tdir / "refined.md").write_text("# PROJ-2\n\n## Goal\nBuild it.\n", encoding="utf-8")

    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        r1 = client.get("/api/doc?key=PROJ-2&doc=refined")
        assert r1.status_code == 200
        etag = r1.headers["etag"]
        assert r1.json()["doc"] == "refined"

        r2 = client.get("/api/doc?key=PROJ-2&doc=refined", headers={"If-None-Match": etag})
        assert r2.status_code == 304
        assert client.get("/api/doc?key=PROJ-2&doc=spec").status_code == 404


def test_get_agent_auth_404_and_etag_304(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
) -> None:
    write_config()
    tdir = seed_ticket_state(isolated_home, "PROJ-3", stage="implement")
    tr_dir = tdir / "transcripts"
    tr_dir.mkdir(parents=True)
    tr_file = tr_dir / "cursor-sess1.ndjson"
    tr_file.write_text(
        "\n".join(
            [
                json.dumps({"type": "system", "subtype": "init", "session_id": "sess1", "timestamp": "2026-01-01T00:00:00Z"}),
                json.dumps(
                    {
                        "type": "user",
                        "message": {"content": [{"type": "text", "text": "/slipway PROJ-3"}]},
                        "timestamp": "2026-01-01T00:00:01Z",
                    }
                ),
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {"content": [{"type": "text", "text": "Working on PROJ-3"}]},
                        "timestamp": "2026-01-01T00:00:05Z",
                    }
                ),
                json.dumps({"type": "result", "subtype": "success", "result": "ok", "timestamp": "2026-01-01T00:01:00Z"}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        assert client.get("/api/agent?id=anything").status_code == 401
        authenticate_client(client, app.state.token)
        assert client.get("/api/agent?id=unknown-agent-id").status_code == 404

        ov = client.get("/api/overview").json()
        t = next(x for x in ov["tickets"] if x["key"] == "PROJ-3")
        assert t["agents"], "expected cursor transcript to be discovered"
        agent_id = t["agents"][0]["id"]

        r1 = client.get(f"/api/agent?id={agent_id}")
        assert r1.status_code == 200
        etag = r1.headers["etag"]

        r2 = client.get(f"/api/agent?id={agent_id}", headers={"If-None-Match": etag})
        assert r2.status_code == 304


@pytest.mark.parametrize(
    "path",
    [
        "/api/chats",
        "/api/chat?source=claude&id=1",
        "/api/model-list",
        "/api/terms",
        "/api/attachment?key=PROJ-1&id=x",
    ],
)
def test_private_get_endpoints_return_401_without_cookie(
    tmp_path: Path,
    write_config: Any,
    path: str,
) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        assert client.get(path).status_code == 401


def test_private_get_endpoints_when_authenticated(tmp_path: Path, write_config: Any) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)
        assert client.get("/api/chats").status_code == 200
        assert client.get("/api/chat?source=claude&id=missing").status_code == 404
        ml = client.get("/api/model-list")
        assert ml.status_code == 200
        assert "claude" in ml.json() and "cursor" in ml.json()
        terms = client.get("/api/terms")
        assert terms.status_code == 200
        assert terms.json() == {"terms": [], "max": 6}
        assert client.get("/api/attachment?key=PROJ-1&id=missing").status_code == 404


def test_get_diff_branch_uncommitted_and_explain(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
    make_git_repo: Any,
) -> None:
    wt_root = isolated_home / "wt"
    wt_dir = wt_root / "api" / "PROJ-4"
    make_git_repo(wt_dir, branch="main", files={"README.md": "# API\n"})
    _git(wt_dir, "checkout", "-q", "-b", "feat/PROJ-4")
    (wt_dir / "src").mkdir()
    (wt_dir / "src" / "auth_guard.py").write_text("def check():\n    return True\n", encoding="utf-8")
    _git(wt_dir, "add", "-A")
    _git(wt_dir, "commit", "-q", "-m", "Add auth guard")
    (wt_dir / "README.md").write_text("# API updated\n", encoding="utf-8")

    write_config(
        repos=[{"name": "api", "path": str(isolated_home / "repos" / "api")}],
        worktrees=str(wt_root),
        branches={"targets": ["main"]},
    )
    seed_ticket_state(
        isolated_home,
        "PROJ-4",
        stage="review",
        work={"api": {"worktree": str(wt_dir), "branch": "feat/PROJ-4"}},
    )

    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        # Unauthenticated GET /api/diff is rejected (401) to prevent cross-site CSRF / paid LLM calls
        assert client.get("/api/diff?key=PROJ-4&repo=api&mode=branch&explain=1").status_code == 401
        authenticate_client(client, app.state.token)

        r_branch = client.get("/api/diff?key=PROJ-4&repo=api&mode=branch")
        assert r_branch.status_code == 200
        b_data = r_branch.json()
        assert b_data["riskTier"] == "Reviewed"
        assert b_data["riskSummary"] is None
        assert any(f["path"] == "src/auth_guard.py" for f in b_data["files"])

        r_explain = client.get("/api/diff?key=PROJ-4&repo=api&mode=branch&explain=1")
        assert r_explain.status_code == 200
        e_data = r_explain.json()
        assert e_data["riskTier"] == "Reviewed"
        assert isinstance(e_data["riskSummary"], str) and len(e_data["riskSummary"]) > 0

        r_uncomm = client.get("/api/diff?key=PROJ-4&repo=api&mode=uncommitted")
        assert r_uncomm.status_code == 200
        assert any(f["path"] == "README.md" for f in r_uncomm.json()["files"])


def test_get_diff_rejects_bad_key_and_unknown_repo(tmp_path: Path, write_config: Any) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        assert client.get("/api/diff?key=bad&repo=api").status_code == 401
        authenticate_client(client, app.state.token)
        assert client.get("/api/diff?key=bad&repo=api").status_code == 400
        assert client.get("/api/diff?key=PROJ-1&repo=unknown").status_code == 404


def test_get_policy_reflects_stop_file_and_jsonl_guard_log(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
) -> None:
    write_config()
    guard_log = isolated_home / ".slipway" / "guard.log"
    guard_log.write_text(
        json.dumps({"ts": "2026-01-01T00:00:00Z", "decision": "deny", "reason": "rm -rf", "tool": "Bash"})
        + "\n"
        + json.dumps({"ts": "2026-01-01T00:01:00Z", "decision": "ask", "reason": "git push", "tool": "Bash"})
        + "\n",
        encoding="utf-8",
    )
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        p1 = client.get("/api/policy").json()
        assert p1["globalStop"] is False
        assert p1["failClosed"] is True
        assert p1["guardSummary"]["total"] == 2
        assert p1["guardSummary"]["denied"] == 1
        assert p1["guardSummary"]["asked"] == 1

        (isolated_home / ".slipway" / "STOP").write_text("halted\n", encoding="utf-8")
        p2 = client.get("/api/policy").json()
        assert p2["globalStop"] is True


# ---------- POST API routes ----------


def test_post_run_rejects_bad_op_and_sandbox_violations(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
) -> None:
    write_config()
    seed_ticket_state(isolated_home, "SBX-1", stage="refine", extra={"sandbox": True})
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)
        assert client.post("/api/run", headers=write_headers("run"), json={"key": "PROJ-10", "op": "bogus"}).status_code == 400
        assert client.post("/api/run", headers=write_headers("run"), json={"key": "SBX-9", "op": "start"}).status_code == 400
        assert (
            client.post("/api/run", headers=write_headers("run"), json={"key": "SBX-1", "op": "start", "sub": "fix-review"}).status_code
            == 400
        )
        assert client.post("/api/run", headers=write_headers("run"), json={"key": "SBX-1", "op": "unblock"}).status_code == 400


def test_post_run_and_answer_interactive_lifecycle(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
) -> None:
    repo = isolated_home / "repos" / "api"
    repo.mkdir(parents=True)
    write_config(repos=[{"name": "api", "path": str(repo)}])
    seed_ticket_state(isolated_home, "PROJ-10", stage="refine", extra={"blocked": "stuck"})

    cond = Conductor()

    async def _interactive(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        yield {"type": "system", "subtype": "init", "session_id": "api-run-1"}
        decision = await options["can_use_tool"](
            "AskUserQuestion",
            {"questions": [{"question": "Continue?", "header": "Go", "options": [{"label": "Yes"}]}]},
            {},
        )
        yield {"type": "result", "subtype": "success", "total_cost_usd": 0.05, "result": json.dumps(decision)}

    cond.set_runner(_interactive)
    app = make_test_app(tmp_path, port=PORT, conductor_instance=cond)

    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)
        r_start = client.post("/api/run", headers=write_headers("run"), json={"key": "PROJ-10", "op": "start"})
        assert r_start.status_code == 200
        assert r_start.json()["status"] == "running"

        card_id = None
        for _ in range(50):
            ov = client.get("/api/overview").json()
            t = next(x for x in ov["tickets"] if x["key"] == "PROJ-10")
            pending = (t["control"]["run"] or {}).get("pending") or []
            if pending:
                card_id = pending[0]["id"]
                break
        assert card_id is not None

        r_ans = client.post(
            "/api/answer",
            headers=write_headers("answer"),
            json={"key": "PROJ-10", "id": card_id, "answers": {"Continue?": "Yes"}},
        )
        assert r_ans.status_code == 200 and r_ans.json() == {"ok": True}

        r_stop = client.post("/api/run", headers=write_headers("run"), json={"key": "PROJ-10", "op": "stop"})
        assert r_stop.status_code == 200 and r_stop.json()["stopped"] is True

        r_res = client.post("/api/run", headers=write_headers("run"), json={"key": "PROJ-10", "op": "resume"})
        assert r_res.status_code == 200

        client.post("/api/run", headers=write_headers("run"), json={"key": "PROJ-10", "op": "stop"})
        (isolated_home / ".slipway" / "PROJ-10" / "STOP").unlink()
        r_unb = client.post("/api/run", headers=write_headers("run"), json={"key": "PROJ-10", "op": "unblock"})
        assert r_unb.status_code == 200
        assert read_state("PROJ-10")["blocked"] is None
        client.post("/api/run", headers=write_headers("run"), json={"key": "PROJ-10", "op": "stop"})


def test_post_answer_unknown_card_returns_404(tmp_path: Path, write_config: Any) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)
        r = client.post("/api/answer", headers=write_headers("answer"), json={"key": "PROJ-1", "id": "qmissing"})
        assert r.status_code == 404


def test_post_comment_add_edit_delete_and_errors(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_config()
    tdir = seed_ticket_state(isolated_home, "PROJ-11", stage="refine")
    (tdir / "refined.md").write_text("# PROJ-11\n\n## Details\nBody paragraph.\n", encoding="utf-8")

    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)

        doc = client.get("/api/doc?key=PROJ-11&doc=refined").json()
        block_id = doc["blocks"][0]["id"]

        r_add = client.post(
            "/api/comment",
            headers=write_headers("comment"),
            json={"op": "add", "key": "PROJ-11", "doc": "refined", "blockId": block_id, "kind": "change", "text": "Needs detail"},
        )
        assert r_add.status_code == 200
        cid = r_add.json()["id"]

        r_edit = client.post(
            "/api/comment",
            headers=write_headers("comment"),
            json={"op": "edit", "key": "PROJ-11", "doc": "refined", "id": cid, "text": "Updated comment"},
        )
        assert r_edit.status_code == 200
        assert r_edit.json() == {"ok": True}

        updated_doc = client.get("/api/doc?key=PROJ-11&doc=refined").json()
        assert updated_doc["comments"][0]["text"] == "Updated comment"

        r_del = client.post(
            "/api/comment",
            headers=write_headers("comment"),
            json={"op": "delete", "key": "PROJ-11", "doc": "refined", "id": cid},
        )
        assert r_del.status_code == 200
        assert client.get("/api/doc?key=PROJ-11&doc=refined").json()["comments"] == []

        assert (
            client.post("/api/comment", headers=write_headers("comment"), json={"op": "nope", "key": "PROJ-11", "doc": "refined"}).status_code
            == 400
        )

        monkeypatch.setattr("slipway.server.app.whoami", lambda: None)
        r_no_user = client.post(
            "/api/comment",
            headers=write_headers("comment"),
            json={"op": "add", "key": "PROJ-11", "doc": "refined", "blockId": block_id, "kind": "question", "text": "hi"},
        )
        assert r_no_user.status_code == 503


def test_post_gate_records_decision_and_triggers_conductor(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
) -> None:
    repo = isolated_home / "repos" / "api"
    repo.mkdir(parents=True)
    write_config(repos=[{"name": "api", "path": str(repo)}])
    tdir = seed_ticket_state(isolated_home, "PROJ-12", stage="refine")
    (tdir / "refined.md").write_text("# PROJ-12\n\nBody\n", encoding="utf-8")
    (tdir / "spec.md").write_text("# Spec\n\nDetails\n", encoding="utf-8")
    (tdir / "pending.json").write_text(
        json.dumps({"type": "gate", "gate": "ticket", "docs": ["refined.md", "spec.md"]}),
        encoding="utf-8",
    )

    cond = Conductor()

    async def _quick(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        yield {"type": "result", "subtype": "success", "total_cost_usd": 0.0, "result": "continued"}

    cond.set_runner(_quick)
    app = make_test_app(tmp_path, port=PORT, conductor_instance=cond)

    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)
        seen = {
            doc_name: client.get(f"/api/doc?key=PROJ-12&doc={doc_name}").json()["latest"]
            for doc_name in ("refined", "spec")
        }

        r_gate = client.post(
            "/api/gate",
            headers=write_headers("gate"),
            json={"key": "PROJ-12", "gate": "ticket", "decision": "approve", "seen": seen, "note": "LGTM"},
        )
        assert r_gate.status_code == 200
        body = r_gate.json()
        assert body["decision"] == "approve"
        assert body["by"] == "octocat"
        assert body["continued"]["status"] in ("running", "done")


def test_post_lock_takeover_and_conflict_when_running(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
) -> None:
    repo = isolated_home / "repos" / "api"
    repo.mkdir(parents=True)
    write_config(repos=[{"name": "api", "path": str(repo)}])
    seed_ticket_state(isolated_home, "PROJ-13", stage="implement")
    run_lock.acquire("PROJ-13", owner="cli:other", what="manual")

    cond = Conductor()
    gate = asyncio.Event()

    async def _hold(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        await gate.wait()
        yield {"type": "result", "subtype": "success", "result": "ok"}

    cond.set_runner(_hold)
    app = make_test_app(tmp_path, port=PORT, conductor_instance=cond)

    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)
        assert client.post("/api/lock-takeover", headers=write_headers("lock-takeover"), json={"key": "bad"}).status_code == 400

        r_take = client.post("/api/lock-takeover", headers=write_headers("lock-takeover"), json={"key": "PROJ-13"})
        assert r_take.status_code == 200
        assert r_take.json() == {"key": "PROJ-13", "was": "cli:other"}
        assert run_lock.read("PROJ-13") is None

        client.post("/api/run", headers=write_headers("run"), json={"key": "PROJ-13", "op": "start"})
        r_conflict = client.post("/api/lock-takeover", headers=write_headers("lock-takeover"), json={"key": "PROJ-13"})
        assert r_conflict.status_code == 409
        client.post("/api/run", headers=write_headers("run"), json={"key": "PROJ-13", "op": "stop"})


def test_post_override_increments_and_validates(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
) -> None:
    write_config()
    seed_ticket_state(isolated_home, "PROJ-13", stage="implement")
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)
        r1 = client.post("/api/override", headers=write_headers("override"), json={"key": "PROJ-13", "kind": "review"})
        assert r1.status_code == 200 and r1.json()["override"]["review"] == 1
        r2 = client.post("/api/override", headers=write_headers("override"), json={"key": "PROJ-13", "kind": "review"})
        assert r2.json()["override"]["review"] == 2
        assert client.post("/api/override", headers=write_headers("override"), json={"key": "PROJ-13", "kind": "bad"}).status_code == 400
        assert client.post("/api/override", headers=write_headers("override"), json={"key": "bad", "kind": "review"}).status_code == 400


def test_post_open_folder_doc_worktree_and_chat(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
) -> None:
    wt_root = isolated_home / "wt"
    wt_dir = wt_root / "api" / "PROJ-14"
    wt_dir.mkdir(parents=True)
    write_config(worktrees=str(wt_root))
    tdir = seed_ticket_state(
        isolated_home,
        "PROJ-14",
        stage="implement",
        work={
            "api": {"worktree": str(wt_dir)},
            "escape": {"worktree": "/tmp"},
        },
    )
    (tdir / "plan-api.md").write_text("# Plan\n", encoding="utf-8")

    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)

        r_folder = client.post("/api/open", headers=write_headers("open"), json={"what": "folder", "key": "PROJ-14"})
        assert r_folder.status_code == 200 and r_folder.json()["test"] is True

        r_doc = client.post("/api/open", headers=write_headers("open"), json={"what": "doc", "key": "PROJ-14", "doc": "plan-api"})
        assert r_doc.status_code == 200

        r_wt = client.post("/api/open", headers=write_headers("open"), json={"what": "worktree", "key": "PROJ-14", "repo": "api"})
        assert r_wt.status_code == 200

        r_esc = client.post("/api/open", headers=write_headers("open"), json={"what": "worktree", "key": "PROJ-14", "repo": "escape"})
        assert r_esc.status_code == 404

        assert client.post("/api/open", headers=write_headers("open"), json={"what": "folder", "key": "bad"}).status_code == 400
        assert client.post("/api/open", headers=write_headers("open"), json={"what": "chat", "source": "claude", "id": "none"}).status_code == 404


def test_post_attach_guards_and_roundtrip(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
) -> None:
    write_config()
    seed_ticket_state(isolated_home, "PROJ-15", stage="refine")
    app = make_test_app(tmp_path, port=PORT)

    with make_client(app, port=PORT) as client:
        assert (
            client.post("/api/attach?key=PROJ-15", headers=write_headers("attach", content_type="text/plain"), content=b"x").status_code
            == 403
        )
        assert (
            client.post("/api/attach?key=PROJ-15", headers=write_headers("attach", content_type="image/png"), content=VALID_PNG).status_code
            == 401
        )

        authenticate_client(client, app.state.token)
        assert (
            client.post(
                "/api/attach?key=PROJ-15",
                headers=write_headers("attach", content_type="image/png"),
                content=b"\x00" * (IMAGE_MAX + 1),
            ).status_code
            == 413
        )

        r_ok = client.post(
            "/api/attach?key=PROJ-15",
            headers=write_headers("attach", content_type="image/png"),
            content=VALID_PNG,
        )
        assert r_ok.status_code == 200
        img_id = r_ok.json()["id"]

        r_get = client.get(f"/api/attachment?key=PROJ-15&id={img_id}")
        assert r_get.status_code == 200
        assert r_get.headers["content-type"] == "image/png"
        assert "immutable" in r_get.headers["cache-control"]
        assert r_get.content == VALID_PNG


def test_post_my_tickets_success_and_502_on_error(tmp_path: Path, write_config: Any) -> None:
    write_config()

    async def _fake_jira(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        yield {"type": "result", "subtype": "success", "result": "PROJ-99\tStory\tTo Do\tShip tests\n"}

    jira.set_runner(_fake_jira)
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)
        r = client.post("/api/my-tickets", headers=write_headers("tickets"), json={"refresh": True})
        assert r.status_code == 200
        body = r.json()
        assert body["tickets"][0]["key"] == "PROJ-99"
        assert "project = PROJ" in body["jql"]

        async def _fail_jira(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
            raise RuntimeError("jira down")
            yield {}  # pragma: no cover

        jira.set_runner(_fail_jira)
        assert client.post("/api/my-tickets", headers=write_headers("tickets"), json={"refresh": True}).status_code == 502


def test_post_runtime_global_auto_approve_and_per_ticket(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
) -> None:
    write_config()
    seed_ticket_state(isolated_home, "PROJ-16", stage="plan")
    app = make_test_app(tmp_path, port=PORT)

    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)

        r_auto = client.post("/api/runtime", headers=write_headers("runtime"), json={"scope": "global", "autoApprove": False})
        assert r_auto.status_code == 200 and r_auto.json()["autoApprove"] is False

        r_glob = client.post("/api/runtime", headers=write_headers("runtime"), json={"scope": "global", "runtime": "cursor"})
        assert r_glob.status_code == 200
        assert json.loads((isolated_home / ".claude" / "slipway.json").read_text())["runtime"] == "cursor"

        assert client.post("/api/runtime", headers=write_headers("runtime"), json={"scope": "global", "runtime": "other"}).status_code == 400
        assert client.post("/api/runtime", headers=write_headers("runtime"), json={"scope": "global", "runtime": None}).status_code == 400

        r_t = client.post("/api/runtime", headers=write_headers("runtime"), json={"key": "PROJ-16", "runtime": "claude"})
        assert r_t.status_code == 200 and read_state("PROJ-16")["runtime"] == "claude"

        r_reset = client.post("/api/runtime", headers=write_headers("runtime"), json={"key": "PROJ-16", "runtime": None})
        assert r_reset.status_code == 200 and "runtime" not in read_state("PROJ-16")

        assert client.post("/api/runtime", headers=write_headers("runtime"), json={"key": "PROJ-404", "runtime": "claude"}).status_code == 404
        assert client.post("/api/runtime", headers=write_headers("runtime"), json={"key": "bad", "runtime": "claude"}).status_code == 400


def test_post_models_global_and_per_ticket_validation(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
) -> None:
    write_config()
    seed_ticket_state(isolated_home, "PROJ-17", stage="plan")
    app = make_test_app(tmp_path, port=PORT)

    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)

        r_set = client.post(
            "/api/models",
            headers=write_headers("models"),
            json={"scope": "global", "models": {"claude": {"reason": "opus[1m]"}, "cursor": {"code": "gpt-5"}}},
        )
        assert r_set.status_code == 200
        assert r_set.json()["configured"]["claude"]["reason"] == "opus[1m]"

        assert (
            client.post("/api/models", headers=write_headers("models"), json={"scope": "global", "models": {"claude": {"code": "gpt-5"}}}).status_code
            == 400
        )
        assert (
            client.post(
                "/api/models",
                headers=write_headers("models"),
                json={"scope": "global", "models": {"cursor": {"fast": "bad model; rm -rf"}}},
            ).status_code
            == 400
        )

        r_reset = client.post("/api/models", headers=write_headers("models"), json={"scope": "global", "reset": True})
        assert r_reset.status_code == 200 and r_reset.json()["configured"] == {}

        r_t = client.post("/api/models", headers=write_headers("models"), json={"key": "PROJ-17", "models": {"claude": {"fast": "haiku"}}})
        assert r_t.status_code == 200 and read_state("PROJ-17")["models"] == {"claude": {"fast": "haiku"}}

        r_t_reset = client.post("/api/models", headers=write_headers("models"), json={"key": "PROJ-17", "reset": True})
        assert r_t_reset.status_code == 200 and "models" not in read_state("PROJ-17")

        assert client.post("/api/models", headers=write_headers("models"), json={"key": "PROJ-404", "reset": True}).status_code == 404
        assert client.post("/api/models", headers=write_headers("models"), json={"key": "bad", "reset": True}).status_code == 400


def test_comment_add_helper_integration_reflected_in_api_doc(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
) -> None:
    write_config()
    tdir = seed_ticket_state(isolated_home, "PROJ-18", stage="refine")
    (tdir / "spec.md").write_text("# Spec\n\nParagraph one.\n", encoding="utf-8")
    add_comment("PROJ-18", "spec", {"kind": "suggestion", "text": "seeded"}, "alice")

    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        data = client.get("/api/doc?key=PROJ-18&doc=spec").json()
        assert any(c["text"] == "seeded" for c in data["comments"])


def test_post_run_rejects_bad_key(tmp_path: Path, write_config: Any) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)
        assert client.post("/api/run", headers=write_headers("run"), json={"key": "bad", "op": "start"}).status_code == 400


def test_post_runtime_and_models_conflict_409_when_running(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
) -> None:
    repo = isolated_home / "repos" / "api"
    repo.mkdir(parents=True)
    write_config(repos=[{"name": "api", "path": str(repo)}])
    seed_ticket_state(isolated_home, "PROJ-19", stage="implement")
    cond = Conductor()
    hold = asyncio.Event()

    async def _hold(prompt: str, options: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        await hold.wait()
        yield {"type": "result", "subtype": "success", "result": "ok"}

    cond.set_runner(_hold)
    app = make_test_app(tmp_path, port=PORT, conductor_instance=cond)
    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)
        client.post("/api/run", headers=write_headers("run"), json={"key": "PROJ-19", "op": "start"})
        assert client.post("/api/runtime", headers=write_headers("runtime"), json={"key": "PROJ-19", "runtime": "cursor"}).status_code == 409
        assert client.post("/api/models", headers=write_headers("models"), json={"key": "PROJ-19", "reset": True}).status_code == 409
        client.post("/api/run", headers=write_headers("run"), json={"key": "PROJ-19", "op": "stop"})


def test_post_gate_validation_stale_version_and_changes_requires_comment(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
) -> None:
    write_config()
    tdir = seed_ticket_state(isolated_home, "PROJ-20", stage="refine")
    (tdir / "refined.md").write_text("# PROJ-20\n\nV1\n", encoding="utf-8")
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)
        assert (
            client.post("/api/gate", headers=write_headers("gate"), json={"key": "PROJ-20", "gate": "bad", "decision": "approve"}).status_code
            == 400
        )
        assert (
            client.post("/api/gate", headers=write_headers("gate"), json={"key": "PROJ-20", "gate": "ticket", "decision": "bad"}).status_code
            == 400
        )
        # Wrong version -> 409
        assert (
            client.post(
                "/api/gate",
                headers=write_headers("gate"),
                json={"key": "PROJ-20", "gate": "ticket", "decision": "approve", "seen": {"refined": 99}},
            ).status_code
            == 409
        )
        # Changes without open comment -> 400
        v = client.get("/api/doc?key=PROJ-20&doc=refined").json()["latest"]
        assert (
            client.post(
                "/api/gate",
                headers=write_headers("gate"),
                json={"key": "PROJ-20", "gate": "ticket", "decision": "changes", "seen": {"refined": v}},
            ).status_code
            == 400
        )


def test_get_doc_compare_versions_returns_diff(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
) -> None:
    write_config()
    tdir = seed_ticket_state(isolated_home, "PROJ-21", stage="refine")
    (tdir / "refined.md").write_text("# PROJ-21\n\nOriginal line.\n", encoding="utf-8")
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        r1 = client.get("/api/doc?key=PROJ-21&doc=refined").json()
        assert r1["latest"] == 1
        (tdir / "refined.md").write_text("# PROJ-21\n\nUpdated line.\n", encoding="utf-8")
        r2 = client.get("/api/doc?key=PROJ-21&doc=refined&compare=1").json()
        assert r2["latest"] == 2
        assert isinstance(r2["diff"], list) and any(op["op"] == "add" for op in r2["diff"])


def test_get_policy_exposes_domains_and_protected_paths(tmp_path: Path, write_config: Any) -> None:
    write_config()
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        data = client.get("/api/policy").json()
        assert isinstance(data["allowedDomains"], list)
        assert isinstance(data["protectedPaths"], list)
        assert data["sandboxEnabled"] is True


def test_post_models_clears_single_tier_with_empty_string(
    isolated_home: Path,
    tmp_path: Path,
    write_config: Any,
) -> None:
    write_config()
    seed_ticket_state(isolated_home, "PROJ-22", stage="plan")
    app = make_test_app(tmp_path, port=PORT)
    with make_client(app, port=PORT) as client:
        authenticate_client(client, app.state.token)
        client.post(
            "/api/models",
            headers=write_headers("models"),
            json={"key": "PROJ-22", "models": {"claude": {"reason": "opus", "fast": "haiku"}}},
        )
        r = client.post(
            "/api/models",
            headers=write_headers("models"),
            json={"key": "PROJ-22", "models": {"claude": {"fast": ""}}},
        )
        assert r.status_code == 200
        assert read_state("PROJ-22")["models"] == {"claude": {"reason": "opus"}}

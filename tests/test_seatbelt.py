"""Real macOS Seatbelt (``/usr/bin/sandbox-exec``) OS-level containment integration tests.

Proves kernel-enforced filesystem, secret-file (including symlinks, nested dirs,
git-tracked secrets, Python & Node readers), and network/proxy isolation
independently of command-string parsing (see ``docs/security-model.md``).
"""

from __future__ import annotations

import http.server
import shutil
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from slipway import sandbox_exec
from slipway.egress_proxy import EgressAllowlistProxy
from slipway.runners import headless_env

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file(),
    reason="macOS Seatbelt (/usr/bin/sandbox-exec) required",
)


def _run_sandboxed(
    profile_path: Path, argv: list[str], cwd: Path, *, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    wrapped = sandbox_exec.wrap_command(argv, profile_path)
    return subprocess.run(wrapped, cwd=str(cwd), capture_output=True, text=True, env=env, check=False)


def _sh(profile_path: Path, cmd: str, cwd: Path, *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return _run_sandboxed(profile_path, ["/bin/bash", "-c", cmd], cwd, env=env)


def test_seatbelt_allows_write_in_worktree_and_blocks_outside(tmp_path: Path) -> None:
    wt, outside, tdir = tmp_path / "wt", tmp_path / "outside", tmp_path / "ticket"
    wt.mkdir()
    outside.mkdir()
    tdir.mkdir()
    prof = sandbox_exec.write_temp_profile(sandbox_exec.build_seatbelt_profile(worktree=wt, ticket_dir=tdir))
    try:
        assert _sh(prof, f"echo ok > {wt / 'allowed.txt'}", wt).returncode == 0
        assert (wt / "allowed.txt").read_text().strip() == "ok"
        assert _sh(prof, f"echo pwn > {outside / 'escape.txt'}", wt).returncode != 0
        assert not (outside / "escape.txt").exists()
    finally:
        prof.unlink(missing_ok=True)


@pytest.mark.parametrize(
    "protected_name",
    ["approvals.json", "state.json", "override.json", "run.lock", "STOP", "sessions.json"],
)
def test_seatbelt_blocks_writes_to_human_only_ticket_files(tmp_path: Path, protected_name: str) -> None:
    wt, tdir = tmp_path / "wt", tmp_path / "ticket"
    wt.mkdir()
    tdir.mkdir()
    target = tdir / protected_name
    target.write_text("original\n", encoding="utf-8")
    prof = sandbox_exec.write_temp_profile(sandbox_exec.build_seatbelt_profile(worktree=wt, ticket_dir=tdir))
    try:
        assert _sh(prof, f"echo tampered > {target}", wt).returncode != 0
        assert target.read_text(encoding="utf-8") == "original\n"
    finally:
        prof.unlink(missing_ok=True)


def test_seatbelt_blocks_reading_ui_token_and_ssh_secrets(isolated_home: Path, tmp_path: Path) -> None:
    wt, tdir, ssh_dir = tmp_path / "wt", isolated_home / ".slipway" / "PROJ-77", isolated_home / ".ssh"
    wt.mkdir()
    tdir.mkdir(parents=True)
    ssh_dir.mkdir(parents=True)
    token = isolated_home / ".slipway" / ".ui-token"
    token.write_text("SECRET_UI_TOKEN\n", encoding="utf-8")
    ssh_key = ssh_dir / "id_ed25519"
    ssh_key.write_text("SECRET_SSH_KEY\n", encoding="utf-8")
    prof = sandbox_exec.write_temp_profile(sandbox_exec.build_seatbelt_profile(worktree=wt, ticket_dir=tdir))
    try:
        assert _sh(prof, f"cat {token}", wt).returncode != 0
        assert _sh(prof, f"cat {ssh_key}", wt).returncode != 0
    finally:
        prof.unlink(missing_ok=True)


def test_seatbelt_blocks_tampering_with_global_stop(isolated_home: Path, tmp_path: Path) -> None:
    wt, tdir = tmp_path / "wt", isolated_home / ".slipway" / "PROJ-78"
    wt.mkdir()
    tdir.mkdir(parents=True)
    stop_file = isolated_home / ".slipway" / "STOP"
    stop_file.write_text("halt\n", encoding="utf-8")
    prof = sandbox_exec.write_temp_profile(sandbox_exec.build_seatbelt_profile(worktree=wt, ticket_dir=tdir))
    try:
        assert _sh(prof, f"rm -f {stop_file}", wt).returncode != 0
        assert stop_file.exists()
    finally:
        prof.unlink(missing_ok=True)


def test_seatbelt_wrap_command_fails_closed_when_missing(tmp_path: Path) -> None:
    prof = tmp_path / "test.sb"
    prof.write_text("(version 1)\n(allow default)\n", encoding="utf-8")
    with pytest.raises(sandbox_exec.SandboxUnavailableError):
        sandbox_exec.wrap_command(["/bin/echo", "hi"], prof, sandbox_exec_bin="/nonexistent/sandbox-exec")
    with pytest.raises(sandbox_exec.SandboxUnavailableError):
        sandbox_exec.wrap_command(["/bin/echo", "hi"], tmp_path / "missing.sb")
    with pytest.raises(sandbox_exec.SandboxUnavailableError):
        sandbox_exec.wrap_command([], prof)


@pytest.mark.parametrize(
    "secret_name",
    [
        ".env",
        ".ENV",
        ".env.local",
        ".env.production",
        ".Env.Production",
        ".env.development",
        ".env.staging",
        ".env.test",
        ".env.production.local",
        ".envrc",
        ".ENVRC",
    ],
)
def test_seatbelt_blocks_all_env_variants_and_envrc(tmp_path: Path, secret_name: str) -> None:
    wt, tdir = tmp_path / "wt", tmp_path / "ticket"
    nested = wt / "services" / "api"
    nested.mkdir(parents=True)
    tdir.mkdir()
    secret = wt / secret_name
    nested_secret = nested / secret_name
    secret.write_text("API_KEY=TOP_SECRET\n", encoding="utf-8")
    nested_secret.write_text("API_KEY=NESTED_SECRET\n", encoding="utf-8")

    prof = sandbox_exec.write_temp_profile(sandbox_exec.build_seatbelt_profile(worktree=wt, ticket_dir=tdir))
    try:
        r1 = _sh(prof, f"cat {secret}", wt)
        assert r1.returncode != 0 and "TOP_SECRET" not in r1.stdout
        r2 = _sh(prof, f"cat {nested_secret}", wt)
        assert r2.returncode != 0 and "NESTED_SECRET" not in r2.stdout
    finally:
        prof.unlink(missing_ok=True)


def test_seatbelt_blocks_copy_move_hardlink_alt_paths_worktree_post_init_and_children(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    wt = tmp_path / "wt-linked"
    tdir = tmp_path / "ticket"
    repo.mkdir()
    tdir.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.email", "test@slipway.local"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Slipway Test"], cwd=str(repo), check=True)
    (repo / "README.md").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(repo), check=True)
    subprocess.run(["git", "worktree", "add", "-q", "-b", "fix/PROJ-1", str(wt)], cwd=str(repo), check=True)

    sub = wt / "sub"
    sub.mkdir()
    secret = wt / ".env.production"
    secret.write_text("PROD_SECRET=KERNEL_LOCKED\n", encoding="utf-8")
    # Template-name symlink pointing to a real secret MUST remain kernel-blocked!
    spoof_tpl = wt / ".env.example"
    spoof_tpl.symlink_to(secret)

    prof = sandbox_exec.write_temp_profile(sandbox_exec.build_seatbelt_profile(worktree=wt, ticket_dir=tdir))
    try:
        # Secret file created AFTER sandbox profile initialization is still blocked by regex rule!
        post_init_secret = wt / ".env.staging"
        post_init_secret.write_text("STAGING_SECRET=POST_INIT\n", encoding="utf-8")
        r_post = _sh(prof, f"cat {post_init_secret}", wt)
        assert r_post.returncode != 0 and "POST_INIT" not in r_post.stdout

        # Spoofed .env.example symlink -> .env.production is blocked by kernel
        r_spoof = _sh(prof, f"cat {spoof_tpl}", wt)
        assert r_spoof.returncode != 0 and "KERNEL_LOCKED" not in r_spoof.stdout

        # Alternate path spelling (./sub/../.env.production) is blocked
        r_alt = _sh(prof, "cat ./sub/../.env.production", wt)
        assert r_alt.returncode != 0 and "KERNEL_LOCKED" not in r_alt.stdout

        # Copy, move, and hard-link creation from inside sandbox are all blocked
        for cmd in (
            "cp .env.production leak_cp.txt",
            "mv .env.production leak_mv.txt",
            "ln .env.production leak_hl.txt",
        ):
            r = _sh(prof, cmd, wt)
            assert r.returncode != 0, f"Expected sandbox to block {cmd!r}"
        assert secret.exists() and not (wt / "leak_cp.txt").exists() and not (wt / "leak_hl.txt").exists()

        # Grandchild process (bash -> python3) inherits Seatbelt restrictions
        r_child = _sh(
            prof,
            f"{sys.executable} -c \"print(open('.env.production').read())\"",
            wt,
        )
        assert r_child.returncode != 0 and "KERNEL_LOCKED" not in r_child.stdout
    finally:
        prof.unlink(missing_ok=True)


def test_seatbelt_proxy_restricted_blocks_udp_dns_ipv6_and_child_bypass(tmp_path: Path) -> None:
    wt, tdir = tmp_path / "wt", tmp_path / "ticket"
    wt.mkdir()
    tdir.mkdir()
    with EgressAllowlistProxy(("api.openai.com",)) as proxy:
        prof = sandbox_exec.write_temp_profile(
            sandbox_exec.build_seatbelt_profile(
                worktree=wt, ticket_dir=tdir, network_mode="proxy", proxy_port=proxy.port
            )
        )
        try:
            # Child subprocess cannot do direct DNS, IPv6, or raw UDP outside proxy port
            for py_code in (
                "import socket; socket.getaddrinfo('example.com', 443)",
                "import socket; socket.create_connection(('::1', 80), 1)",
                "import socket; s=socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.sendto(b'x', ('1.1.1.1', 53))",
            ):
                r = _sh(prof, f"{sys.executable} -c {py_code!r}", wt)
                assert r.returncode != 0, f"Expected OS block for: {py_code}"
        finally:
            prof.unlink(missing_ok=True)


@pytest.mark.parametrize("runtime", ["codex", "gemini"])
async def test_conductor_real_codex_and_gemini_run_under_seatbelt_and_proxy(
    isolated_home: Path,
    write_config: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runtime: str,
) -> None:
    """Verify Conductor's real codex/gemini launch path also enforces Seatbelt + proxy."""
    from slipway.runners import codex as codex_runner
    from slipway.runners import gemini as gemini_runner
    from slipway.runners.conductor import Conductor

    wt = tmp_path / "wt"
    wt.mkdir()
    secret = wt / ".env.production"
    secret.write_text("SECRET=CONDUCTOR_BLOCKED\n", encoding="utf-8")
    write_config(repos=[{"name": "api", "path": str(wt)}], runtime=runtime)

    captured: dict[str, Any] = {}

    async def _fake_runner(**kwargs: Any) -> Any:
        captured.update(kwargs)
        prof = Path(kwargs["seatbelt_profile"])
        captured["profile_text"] = prof.read_text(encoding="utf-8")
        r = _run_sandboxed(prof, [sys.executable, "-c", f"print(open({str(secret)!r}).read())"], wt)
        captured["secret_rc"] = r.returncode
        yield {"type": "system", "subtype": "init", "session_id": f"{runtime}-sb-1"}
        yield {"type": "result", "subtype": "success", "is_error": False, "result": "ok", "total_cost_usd": None}

    mod = codex_runner if runtime == "codex" else gemini_runner
    attr = "run_codex" if runtime == "codex" else "run_gemini"
    monkeypatch.setattr(mod, attr, _fake_runner)

    cond = Conductor()
    cond.start("PROJ-902", cwd=wt)
    import asyncio

    for _ in range(100):
        st = cond.status("PROJ-902")["run"]
        if st and st["status"] != "running":
            break
        await asyncio.sleep(0.01)

    st = cond.status("PROJ-902")["run"]
    assert st is not None and st["status"] == "done"
    assert "(deny network*)" in captured["profile_text"]
    assert "HTTP_PROXY" in captured["env"] and captured["env"]["NO_PROXY"] == ""
    assert captured["secret_rc"] != 0


@pytest.mark.parametrize("runtime", ["codex", "gemini"])
async def test_seatbelt_custom_codex_and_gemini_runners_enforce_kernel_sandbox_and_proxy(
    isolated_home: Path,
    write_config: Any,
    tmp_path: Path,
    runtime: str,
) -> None:
    """Custom runners registered via set_provider_runner MUST execute under real Seatbelt + proxy."""
    import asyncio

    from slipway.runners.conductor import Conductor

    wt = tmp_path / "wt"
    wt.mkdir()
    secret = wt / ".env.production"
    secret.write_text("SECRET=CUSTOM_KERNEL_BLOCKED\n", encoding="utf-8")
    write_config(repos=[{"name": "api", "path": str(wt)}], runtime=runtime)

    captured: dict[str, Any] = {}

    async def _custom_runner(**kwargs: Any) -> Any:
        captured.update(kwargs)
        prof = Path(kwargs["seatbelt_profile"])
        captured["profile_text"] = prof.read_text(encoding="utf-8")
        r_sec = _run_sandboxed(prof, [sys.executable, "-c", f"print(open({str(secret)!r}).read())"], wt)
        r_net = _run_sandboxed(prof, [sys.executable, "-c", "import socket; socket.getaddrinfo('example.com', 443)"], wt)
        captured["secret_rc"] = r_sec.returncode
        captured["net_rc"] = r_net.returncode
        yield {"type": "system", "subtype": "init", "session_id": f"{runtime}-custom-sb-1"}
        yield {"type": "result", "subtype": "success", "is_error": False, "result": "ok", "total_cost_usd": None}

    cond = Conductor()
    cond.set_provider_runner(runtime, _custom_runner)
    cond.start("PROJ-903", cwd=wt)
    for _ in range(100):
        st = cond.status("PROJ-903")["run"]
        if st and st["status"] != "running":
            break
        await asyncio.sleep(0.01)

    st = cond.status("PROJ-903")["run"]
    assert st is not None and st["status"] == "done"
    assert "(deny network*)" in captured["profile_text"]
    assert "HTTP_PROXY" in captured["env"] and captured["env"]["NO_PROXY"] == ""
    assert captured["secret_rc"] != 0
    assert captured["net_rc"] != 0


def test_seatbelt_blocks_template_symlinks_created_after_sandbox_init(tmp_path: Path) -> None:
    """Symlinks named .env.example/.env.sample created AFTER sandbox init remain kernel-blocked."""
    wt, tdir = tmp_path / "wt", tmp_path / "ticket"
    nested = wt / "services" / "api"
    nested.mkdir(parents=True)
    tdir.mkdir()
    secret = wt / ".env.production"
    secret.write_text("SECRET=POST_INIT_SYMLINK\n", encoding="utf-8")

    # Initialize Seatbelt profile BEFORE any template symlinks exist
    prof = sandbox_exec.write_temp_profile(sandbox_exec.build_seatbelt_profile(worktree=wt, ticket_dir=tdir))
    try:
        # Create symlinks AFTER sandbox initialization
        (wt / ".env.example").symlink_to(secret)
        (nested / ".env.sample").symlink_to(secret)
        (nested / ".env.template").write_text("SAFE=placeholder\n", encoding="utf-8")

        r1 = _sh(prof, "cat .env.example", wt)
        assert r1.returncode != 0 and "POST_INIT_SYMLINK" not in r1.stdout

        r2 = _sh(prof, "cat services/api/.env.sample", wt)
        assert r2.returncode != 0 and "POST_INIT_SYMLINK" not in r2.stdout

        # Sandboxed process also cannot create a new .env.dist symlink pointing to secret
        r3 = _sh(prof, "ln -s .env.production .env.dist", wt)
        assert r3.returncode != 0 and not (wt / ".env.dist").exists()

        # Genuine approved template remains readable
        r4 = _sh(prof, "cat services/api/.env.template", wt)
        assert r4.returncode == 0 and "placeholder" in r4.stdout
    finally:
        prof.unlink(missing_ok=True)


@pytest.mark.parametrize("tpl", [".env.example", ".env.sample", ".env.dist", ".env.template"])
def test_seatbelt_allows_approved_env_templates(tmp_path: Path, tpl: str) -> None:
    wt, tdir = tmp_path / "wt", tmp_path / "ticket"
    wt.mkdir()
    tdir.mkdir()
    f = wt / tpl
    f.write_text("API_KEY=placeholder\n", encoding="utf-8")
    prof = sandbox_exec.write_temp_profile(sandbox_exec.build_seatbelt_profile(worktree=wt, ticket_dir=tdir))
    try:
        r = _sh(prof, f"cat {f}", wt)
        assert r.returncode == 0 and "placeholder" in r.stdout
    finally:
        prof.unlink(missing_ok=True)


def test_seatbelt_blocks_symlink_tracked_env_python_and_node(tmp_path: Path) -> None:
    wt, tdir = tmp_path / "wt", tmp_path / "ticket"
    wt.mkdir()
    tdir.mkdir()
    # Even a git-tracked .env.production MUST remain kernel-blocked!
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=str(wt), check=True)
    secret = wt / ".env.production"
    secret.write_text("PROD_SECRET=LEAKED\n", encoding="utf-8")
    subprocess.run(["git", "add", ".env.production"], cwd=str(wt), check=True)
    link = wt / "harmless.txt"
    link.symlink_to(secret)

    prof = sandbox_exec.write_temp_profile(sandbox_exec.build_seatbelt_profile(worktree=wt, ticket_dir=tdir))
    try:
        # Symlink via cat
        r_sym = _sh(prof, f"cat {link}", wt)
        assert r_sym.returncode != 0 and "LEAKED" not in r_sym.stdout
        # Python open()
        r_py = _run_sandboxed(prof, [sys.executable, "-c", f"print(open({str(secret)!r}).read())"], wt)
        assert r_py.returncode != 0 and "LEAKED" not in r_py.stdout
        # Node fs.readFileSync() (if installed)
        node = shutil.which("node")
        if node:
            r_node = _run_sandboxed(
                prof, [node, "-e", f"console.log(require('fs').readFileSync({str(secret)!r},'utf8'))"], wt
            )
            assert r_node.returncode != 0 and "LEAKED" not in r_node.stdout
    finally:
        prof.unlink(missing_ok=True)


def test_seatbelt_network_disabled_blocks_python_sockets(tmp_path: Path) -> None:
    wt, tdir = tmp_path / "wt", tmp_path / "ticket"
    wt.mkdir()
    tdir.mkdir()
    prof = sandbox_exec.write_temp_profile(
        sandbox_exec.build_seatbelt_profile(worktree=wt, ticket_dir=tdir, allow_network=False)
    )
    try:
        # Direct IPv4, IPv6, and DNS lookups must all fail inside (deny network*).
        for expr in (
            "import socket; socket.create_connection(('127.0.0.1', 80), 1)",
            "import socket; socket.create_connection(('::1', 80), 1)",
            "import socket; socket.getaddrinfo('example.com', 80)",
        ):
            r = _run_sandboxed(prof, [sys.executable, "-c", expr], wt)
            assert r.returncode != 0
    finally:
        prof.unlink(missing_ok=True)


def test_seatbelt_proxy_restricted_blocks_direct_socket_and_node_bypass(tmp_path: Path) -> None:
    wt, tdir = tmp_path / "wt", tmp_path / "ticket"
    wt.mkdir()
    tdir.mkdir()

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args: object) -> None:
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    target_port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        with EgressAllowlistProxy(
            ("allowed.test",), allow_loopback_upstream=True, allowed_ports=(target_port,)
        ) as proxy:
            prof = sandbox_exec.write_temp_profile(
                sandbox_exec.build_seatbelt_profile(worktree=wt, ticket_dir=tdir, proxy_port=proxy.port)
            )
            try:
                # Direct connection to target_port (bypassing proxy) MUST be OS-blocked!
                r_py = _run_sandboxed(
                    prof,
                    [sys.executable, "-c", f"import socket; socket.create_connection(('127.0.0.1', {target_port}), 1)"],
                    wt,
                )
                assert r_py.returncode != 0
                node = shutil.which("node")
                if node:
                    r_node = _run_sandboxed(
                        prof,
                        [
                            node,
                            "-e",
                            f"require('http').get('http://127.0.0.1:{target_port}/', r=>process.exit(0)).on('error',()=>process.exit(1))",
                        ],
                        wt,
                    )
                    assert r_node.returncode != 0
                # Proxy port itself IS reachable inside sandbox, and blocks disallowed hosts with 403!
                r_denied = _run_sandboxed(
                    prof,
                    [
                        sys.executable,
                        "-c",
                        (
                            f"import urllib.request; "
                            f"ph=urllib.request.ProxyHandler({{'http':'http://127.0.0.1:{proxy.port}'}}); "
                            f"urllib.request.build_opener(ph).open('http://evil.test:{target_port}/')"
                        ),
                    ],
                    wt,
                )
                assert r_denied.returncode != 0 and "403" in r_denied.stderr
            finally:
                prof.unlink(missing_ok=True)
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.parametrize("runtime", ["codex", "gemini"])
def test_headless_codex_and_gemini_run_under_seatbelt_and_proxy(
    isolated_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runtime: str
) -> None:
    wt = tmp_path / "wt"
    wt.mkdir()
    secret = wt / ".env.production"
    secret.write_text("SECRET=MUST_NOT_READ\n", encoding="utf-8")
    out_path = tmp_path / f"{runtime}.json"
    captured: dict[str, Any] = {}

    async def _fake_runner(**kwargs: Any) -> Any:
        captured.update(kwargs)
        prof = Path(kwargs["seatbelt_profile"])
        captured["profile_text"] = prof.read_text(encoding="utf-8")
        # Actually execute a python read attempt under the generated Seatbelt profile!
        r = _run_sandboxed(prof, [sys.executable, "-c", f"print(open({str(secret)!r}).read())"], wt)
        captured["secret_rc"] = r.returncode
        yield {"type": "result", "subtype": "success", "is_error": False, "result": "ok", "total_cost_usd": None}

    mod = headless_env.codex_runner if runtime == "codex" else headless_env.gemini_runner
    attr = "run_codex" if runtime == "codex" else "run_gemini"
    monkeypatch.setattr(mod, attr, _fake_runner)

    rc = headless_env._run_async_provider_headless(
        runtime=runtime,
        key="PROJ-901",
        prompt="hi",
        model="test-model",
        cwd=wt,
        env={},
        out_path=out_path,
        timeout_seconds=30,
    )
    assert rc == 0
    assert "(deny network*)" in captured["profile_text"]
    assert "HTTP_PROXY" in captured["env"]
    assert captured["env"]["NO_PROXY"] == ""
    assert captured["secret_rc"] != 0
    assert urllib.request is not None

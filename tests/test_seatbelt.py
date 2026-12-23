"""Real macOS Seatbelt (``/usr/bin/sandbox-exec``) OS-level containment integration tests.

These tests prove kernel-enforced filesystem and network isolation independently of
command-string parsing (see ``docs/security-model.md``).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from slipway import sandbox_exec

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file(),
    reason="macOS Seatbelt (/usr/bin/sandbox-exec) required",
)


def _run_sandboxed(profile_path: Path, cmd: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    argv = sandbox_exec.wrap_command(["/bin/bash", "-c", cmd], profile_path)
    return subprocess.run(argv, cwd=str(cwd), capture_output=True, text=True, check=False)


def test_seatbelt_allows_write_in_worktree_and_blocks_outside(tmp_path: Path) -> None:
    wt = tmp_path / "worktree"
    outside = tmp_path / "outside"
    tdir = tmp_path / "ticket"
    wt.mkdir()
    outside.mkdir()
    tdir.mkdir()

    profile = sandbox_exec.build_seatbelt_profile(
        worktree=wt,
        ticket_dir=tdir,
        allow_network=False,
    )
    prof_file = sandbox_exec.write_temp_profile(profile)
    try:
        ok = _run_sandboxed(prof_file, f"echo ok > {wt / 'allowed.txt'}", wt)
        assert ok.returncode == 0
        assert (wt / "allowed.txt").read_text().strip() == "ok"

        blocked = _run_sandboxed(prof_file, f"echo pwn > {outside / 'escape.txt'}", wt)
        assert blocked.returncode != 0
        assert not (outside / "escape.txt").exists()
    finally:
        prof_file.unlink(missing_ok=True)


@pytest.mark.parametrize(
    "protected_name",
    ["approvals.json", "state.json", "override.json", "run.lock", "STOP", "sessions.json"],
)
def test_seatbelt_blocks_writes_to_human_only_ticket_files(
    tmp_path: Path, protected_name: str
) -> None:
    wt = tmp_path / "worktree"
    tdir = tmp_path / "ticket"
    wt.mkdir()
    tdir.mkdir()
    target = tdir / protected_name
    target.write_text("original\n", encoding="utf-8")

    profile = sandbox_exec.build_seatbelt_profile(worktree=wt, ticket_dir=tdir)
    prof_file = sandbox_exec.write_temp_profile(profile)
    try:
        res = _run_sandboxed(prof_file, f"echo tampered > {target}", wt)
        assert res.returncode != 0
        assert target.read_text(encoding="utf-8") == "original\n"
    finally:
        prof_file.unlink(missing_ok=True)


def test_seatbelt_blocks_reading_ui_token_and_ssh_secrets(
    isolated_home: Path, tmp_path: Path
) -> None:
    wt = tmp_path / "worktree"
    tdir = isolated_home / ".slipway" / "PROJ-77"
    ssh_dir = isolated_home / ".ssh"
    wt.mkdir()
    tdir.mkdir(parents=True)
    ssh_dir.mkdir(parents=True)

    token = isolated_home / ".slipway" / ".ui-token"
    token.write_text("SECRET_UI_TOKEN\n", encoding="utf-8")
    ssh_key = ssh_dir / "id_ed25519"
    ssh_key.write_text("SECRET_SSH_KEY\n", encoding="utf-8")

    profile = sandbox_exec.build_seatbelt_profile(worktree=wt, ticket_dir=tdir)
    prof_file = sandbox_exec.write_temp_profile(profile)
    try:
        r_tok = _run_sandboxed(prof_file, f"cat {token}", wt)
        assert r_tok.returncode != 0
        assert "SECRET_UI_TOKEN" not in r_tok.stdout

        r_ssh = _run_sandboxed(prof_file, f"cat {ssh_key}", wt)
        assert r_ssh.returncode != 0
        assert "SECRET_SSH_KEY" not in r_ssh.stdout
    finally:
        prof_file.unlink(missing_ok=True)


def test_seatbelt_blocks_tampering_with_global_stop(
    isolated_home: Path, tmp_path: Path
) -> None:
    wt = tmp_path / "worktree"
    tdir = isolated_home / ".slipway" / "PROJ-78"
    wt.mkdir()
    tdir.mkdir(parents=True)
    stop_file = isolated_home / ".slipway" / "STOP"
    stop_file.write_text("halt\n", encoding="utf-8")

    profile = sandbox_exec.build_seatbelt_profile(worktree=wt, ticket_dir=tdir)
    prof_file = sandbox_exec.write_temp_profile(profile)
    try:
        res = _run_sandboxed(prof_file, f"rm -f {stop_file}", wt)
        assert res.returncode != 0
        assert stop_file.exists()
    finally:
        prof_file.unlink(missing_ok=True)


def test_seatbelt_wrap_command_fails_closed_when_missing(tmp_path: Path) -> None:
    prof = tmp_path / "test.sb"
    prof.write_text("(version 1)\n(allow default)\n", encoding="utf-8")
    with pytest.raises(sandbox_exec.SandboxUnavailableError):
        sandbox_exec.wrap_command(
            ["/bin/echo", "hi"], prof, sandbox_exec_bin="/nonexistent/sandbox-exec"
        )
    with pytest.raises(sandbox_exec.SandboxUnavailableError):
        sandbox_exec.wrap_command(["/bin/echo", "hi"], tmp_path / "missing.sb")
    with pytest.raises(sandbox_exec.SandboxUnavailableError):
        sandbox_exec.wrap_command([], prof)


@pytest.mark.parametrize("secret_name", [".env", ".env.local", ".env.production.local"])
def test_seatbelt_blocks_reading_dotenv_secrets_but_allows_dist(
    tmp_path: Path, secret_name: str
) -> None:
    wt = tmp_path / "worktree"
    tdir = tmp_path / "ticket"
    wt.mkdir()
    tdir.mkdir()
    secret = wt / secret_name
    secret.write_text("API_KEY=TOP_SECRET\n", encoding="utf-8")
    dist = wt / ".env.dist"
    dist.write_text("API_KEY=placeholder\n", encoding="utf-8")

    profile = sandbox_exec.build_seatbelt_profile(worktree=wt, ticket_dir=tdir)
    prof_file = sandbox_exec.write_temp_profile(profile)
    try:
        r_secret = _run_sandboxed(prof_file, f"cat {secret}", wt)
        assert r_secret.returncode != 0
        assert "TOP_SECRET" not in r_secret.stdout

        r_dist = _run_sandboxed(prof_file, f"cat {dist}", wt)
        assert r_dist.returncode == 0
        assert "placeholder" in r_dist.stdout
    finally:
        prof_file.unlink(missing_ok=True)

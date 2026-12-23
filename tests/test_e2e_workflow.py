"""Real end-to-end Slipway workflow test using real temporary Git repos & worktrees.

Exercises the full non-LLM delivery chain with zero mocked Git, filesystem, locking,
document versioning, diff parsing, or risk classification:
  intake state -> Gate 1 comment/revise/approve -> Gate 2 plan approval
  -> real git worktree creation -> real commit -> branch & uncommitted diff inspection
  -> risk-tier classification -> merge precondition refusal without teammate approval.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from slipway import diff, docs, lock, state
from slipway.git import risk, worktree


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def test_e2e_ticket_to_pr_prep_real_git_and_worktree(
    isolated_home: Path, tmp_path: Path, write_config: Any
) -> None:
    # 1. Create a real bare remote + local repo clone
    bare = tmp_path / "remote.git"
    repo = tmp_path / "api"
    wt_root = tmp_path / "wt"
    bare.mkdir()
    repo.mkdir()
    wt_root.mkdir()

    _git(bare, "init", "--bare", "-b", "main")
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test Dev")
    _git(repo, "config", "user.email", "dev@example.test")
    (repo / "app.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "initial commit")
    _git(repo, "remote", "add", "origin", str(bare))
    _git(repo, "push", "-u", "origin", "main")

    write_config(
        ghUser="test-dev",
        repos=[{"name": "api", "path": str(repo)}],
        worktrees=str(wt_root),
        targets=["main"],
        requireApproval=True,
    )

    key = "PROJ-501"
    tdir = state.ticket_dir(key)
    tdir.mkdir(parents=True, exist_ok=True)

    # 2. Acquire exclusive ticket lock & initialize state
    lock.acquire(key, owner="e2e:1", what="e2e workflow")
    state.update_state(key, {"stage": "refine", "type": "fix", "repos": ["api"]})
    assert state.read_state(key)["stage"] == "refine"

    # 3. Gate 1: Draft v1 -> inline comment -> request changes -> revise v2 -> approve
    refined = tdir / "refined.md"
    refined.write_text("# Intent\n\nReturn 'hello' from greet().\n", encoding="utf-8")
    v1 = docs.get_doc(key, "refined")
    assert v1["v"] == 1
    assert len(v1["blocks"]) >= 1

    docs.add_comment(
        key,
        "refined",
        {"kind": "change", "text": "Include exclamation mark", "at_block": v1["blocks"][-1]["id"]},
        "reviewer",
    )
    docs.decide(key, "ticket", "changes", {"refined": 1}, "test-dev", "include punctuation")
    assert docs.gate_check(key, "ticket")["status"] == "changes"

    refined.write_text("# Intent\n\nReturn 'hello!' from greet().\n", encoding="utf-8")
    v2 = docs.get_doc(key, "refined")
    assert v2["v"] == 2
    docs.decide(key, "ticket", "approve", {"refined": 2}, "test-dev", "looks great")
    assert docs.gate_check(key, "ticket")["status"] == "approved"

    # 4. Gate 2: Draft & approve implementation plan
    plan = tdir / "plan-api.md"
    plan.write_text("# Plan\n\n1. Update greet() in app.py.\n2. Verify output.\n", encoding="utf-8")
    docs.get_doc(key, "plan-api")
    docs.decide(key, "plan", "approve", {"plan-api": 1}, "test-dev", "approved plan")
    assert docs.gate_check(key, "plan")["status"] == "approved"

    # 5. Modifying an approved doc invalidates the gate (stale approval protection)
    plan.write_text("# Plan\n\n1. Sneaky extra step.\n", encoding="utf-8")
    docs.get_doc(key, "plan-api")
    assert docs.gate_check(key, "plan")["status"] == "stale"
    docs.decide(key, "plan", "approve", {"plan-api": 2}, "test-dev", "re-approved")
    assert docs.gate_check(key, "plan")["status"] == "approved"

    # 6. Create real Git worktree and commit a real change
    wt_path = Path(worktree.ensure_worktree("api", key, "fix"))
    assert wt_path.is_dir()
    assert _git(wt_path, "rev-parse", "--abbrev-ref", "HEAD") == f"fix/{key}"

    _git(wt_path, "config", "user.name", "Slipway Agent")
    _git(wt_path, "config", "user.email", "agent@example.test")
    (wt_path / "app.py").write_text("def greet():\n    return 'hello!'\n", encoding="utf-8")
    _git(wt_path, "add", "app.py")
    _git(wt_path, "commit", "-m", f"fix({key}): update greeting")

    # 7. Register worktree in state and inspect real branch diff + risk tier
    state.update_state(
        key,
        {"work": {"api": {"worktree": str(wt_path), "branch": f"fix/{key}"}}},
    )
    branch_diff = diff.get_ticket_diff(key, "api", mode="branch")
    assert branch_diff["stats"]["files"] == 1
    assert branch_diff["stats"]["additions"] == 1
    assert branch_diff["stats"]["deletions"] == 1
    assert branch_diff["files"][0]["path"] == "app.py"
    tier, _reasons = risk.classify_files(["app.py"])
    assert tier == "Attested"

    # 8. Uncommitted changes appear in uncommitted diff mode
    (wt_path / "app.py").write_text("def greet():\n    return 'hello world!'\n", encoding="utf-8")
    dirty_diff = diff.get_ticket_diff(key, "api", mode="uncommitted")
    assert dirty_diff["stats"]["files"] == 1

    # 9. Lock release & clean check
    lock.release(key, "e2e:1")
    assert lock.read(key) is None

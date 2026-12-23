"""Tests for slipway.diff: unified diff parsing, language detection, git worktree diffs, and confinement."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from slipway import SlipwayError
from slipway import diff as diff_mod
from slipway import state as state_mod

# =============================================================================
# detect_language
# =============================================================================

@pytest.mark.parametrize(
    ("file_path", "expected"),
    [
        ("src/app.py", "python"),
        ("web/index.tsx", "typescript"),
        ("web/util.mjs", "javascript"),
        ("ui/App.vue", "vue"),
        ("config/settings.json", "json"),
        ("README.md", "markdown"),
        ("scripts/deploy.sh", "bash"),
        (".github/workflows/ci.yml", "yaml"),
        ("pyproject.toml", "toml"),
        ("db/001.sql", "sql"),
        ("cmd/main.go", "go"),
        ("src/lib.rs", "rust"),
        ("docker/Dockerfile", "dockerfile"),
        ("Makefile", "makefile"),
        ("notes/file.unknownext", "text"),
    ],
)
def test_detect_language(file_path: str, expected: str) -> None:
    assert diff_mod.detect_language(file_path) == expected


# =============================================================================
# parse_unified_diff
# =============================================================================

def test_parse_unified_diff_empty() -> None:
    res = diff_mod.parse_unified_diff("")
    assert res == {"files": [], "stats": {"files": 0, "additions": 0, "deletions": 0}, "truncated": False}


def test_parse_unified_diff_modified_added_deleted_renamed_copied_binary() -> None:
    sample = """diff --git a/src/app.py b/src/app.py
index 1111111..2222222 100644
--- a/src/app.py
+++ b/src/app.py
@@ -1,3 +1,4 @@ def main():
 import os
-old = 1
+new = 2
+extra = 3
 return True
\\ No newline at end of file
diff --git a/new.ts b/new.ts
new file mode 100644
--- /dev/null
+++ b/new.ts
@@ -0,0 +1,2 @@
+export const x = 1;
+export const y = 2;
diff --git a/old.md b/old.md
deleted file mode 100644
--- a/old.md
+++ /dev/null
@@ -1,1 +0,0 @@
-gone
diff --git a/a.py b/b.py
similarity index 100%
rename from a.py
rename to b.py
diff --git a/c.py b/d.py
similarity index 100%
copy from "old dir/c.py"
copy to "new dir/d.py"
diff --git a/assets/logo.png b/assets/logo.png
new file mode 100644
Binary files /dev/null and b/assets/logo.png differ
diff --git a/dir with space/f.txt b/dir with space/f.txt
index 111..222 100644
--- a/dir with space/f.txt
+++ b/dir with space/f.txt
@@ -1 +1 @@
-a
+b
"""
    parsed = diff_mod.parse_unified_diff(sample)
    assert parsed["truncated"] is False
    assert parsed["stats"] == {"files": 7, "additions": 5, "deletions": 3}

    by_path = {f["path"]: f for f in parsed["files"]}
    app = by_path["src/app.py"]
    assert app["status"] == "modified" and app["language"] == "python"
    assert app["additions"] == 2 and app["deletions"] == 1
    lines = app["hunks"][0]["lines"]
    assert lines[0] == {"type": "context", "oldLine": 1, "newLine": 1, "text": "import os"}
    assert lines[1] == {"type": "del", "oldLine": 2, "newLine": None, "text": "old = 1"}
    assert lines[2] == {"type": "add", "oldLine": None, "newLine": 2, "text": "new = 2"}
    assert lines[3] == {"type": "add", "oldLine": None, "newLine": 3, "text": "extra = 3"}
    assert lines[4] == {"type": "context", "oldLine": 3, "newLine": 4, "text": "return True"}
    assert lines[5]["type"] == "meta"

    assert by_path["new.ts"]["status"] == "added" and by_path["new.ts"]["language"] == "typescript"
    assert by_path["old.md"]["status"] == "deleted" and by_path["old.md"]["deletions"] == 1
    assert by_path["b.py"]["status"] == "renamed" and by_path["b.py"]["oldPath"] == "a.py"
    assert by_path["new dir/d.py"]["status"] == "copied" and by_path["new dir/d.py"]["oldPath"] == "old dir/c.py"
    assert by_path["assets/logo.png"]["binary"] is True
    assert by_path["dir with space/f.txt"]["additions"] == 1


def test_parse_unified_diff_truncation_limits() -> None:
    blocks = []
    for i in range(5):
        blocks.append(
            f"diff --git a/f{i}.py b/f{i}.py\n--- a/f{i}.py\n+++ b/f{i}.py\n@@ -1 +1 @@\n-old{i}\n+new{i}\n"
        )
    text = "".join(blocks)

    by_files = diff_mod.parse_unified_diff(text, max_files=2)
    assert by_files["truncated"] is True
    assert len(by_files["files"]) == 2

    by_bytes = diff_mod.parse_unified_diff(text, max_bytes=120)
    assert by_bytes["truncated"] is True
    assert len(by_bytes["files"]) < 5


# =============================================================================
# get_ticket_diff with real temporary git repos & path confinement
# =============================================================================

def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)


def test_get_ticket_diff_branch_and_uncommitted(
    isolated_home: Path, write_config: Any, make_git_repo: Any
) -> None:
    repo = make_git_repo(isolated_home / "repos" / "api", files={"src/core.py": "x = 1\n", "README.md": "hi\n"})
    wt_root = isolated_home / "wt"
    wt = wt_root / "api" / "PROJ-50"
    wt.parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "worktree", "add", "-q", "-b", "feat/PROJ-50", str(wt))

    write_config(
        repos=[{"name": "api", "path": str(repo)}],
        worktrees=str(wt_root),
        branches={"targets": ["main"]},
    )

    # Commit a docs-only change -> Automated tier
    (wt / "README.md").write_text("hi\nmore docs\n", encoding="utf-8")
    _git(wt, "add", "README.md")
    _git(wt, "commit", "-q", "-m", "docs update")

    d_docs = diff_mod.get_ticket_diff("PROJ-50", "api", mode="branch")
    assert d_docs["branch"] == "feat/PROJ-50"
    assert d_docs["riskTier"] == "Automated"
    assert d_docs["riskSummary"] is None
    assert d_docs["stats"] == {"files": 1, "additions": 1, "deletions": 0}

    # Commit a security/auth file -> Reviewed tier
    (wt / "src" / "auth_guard.py").write_text("def check():\n    return True\n", encoding="utf-8")
    _git(wt, "add", "src/auth_guard.py")
    _git(wt, "commit", "-q", "-m", "add auth guard")

    d_branch = diff_mod.get_ticket_diff("PROJ-50", "api", mode="branch")
    assert d_branch["riskTier"] == "Reviewed"
    assert d_branch["stats"]["files"] == 2

    # Uncommitted mode: modified tracked + untracked text + untracked binary
    (wt / "src" / "core.py").write_text("x = 2\n", encoding="utf-8")
    (wt / "src" / "new_helper.py").write_text("def helper():\n    pass\n", encoding="utf-8")
    (wt / "blob.bin").write_bytes(b"\x00\x01\x02\x03binary")

    d_unc = diff_mod.get_ticket_diff("PROJ-50", "api", mode="uncommitted")
    assert d_unc["mode"] == "uncommitted"
    by_p = {f["path"]: f for f in d_unc["files"]}
    assert by_p["src/core.py"]["status"] == "modified"
    assert by_p["src/new_helper.py"]["status"] == "added" and by_p["src/new_helper.py"]["additions"] == 2
    assert by_p["blob.bin"]["binary"] is True
    assert d_unc["riskTier"] == "Attested"


def test_get_ticket_diff_path_confinement_and_errors(
    isolated_home: Path, write_config: Any, make_git_repo: Any
) -> None:
    outside = make_git_repo(isolated_home / "outside_repo")
    wt_root = isolated_home / "wt"
    wt_root.mkdir(parents=True, exist_ok=True)
    write_config(worktrees=str(wt_root), branches={"targets": ["main"]})

    # State tries to point worktree outside wt_root -> 403
    state_mod.update_state("PROJ-51", {"work": {"api": {"worktree": str(outside)}}})
    with pytest.raises(SlipwayError) as e403:
        diff_mod.get_ticket_diff("PROJ-51", "api")
    assert e403.value.code == 403

    # Symlink inside wt_root escaping to outside -> 403
    escape_link = wt_root / "api" / "PROJ-52"
    escape_link.parent.mkdir(parents=True, exist_ok=True)
    escape_link.symlink_to(outside)
    with pytest.raises(SlipwayError) as e403_sym:
        diff_mod.get_ticket_diff("PROJ-52", "api")
    assert e403_sym.value.code == 403

    # Missing worktree -> 404; bad key / repo / mode -> 400
    with pytest.raises(SlipwayError) as e404:
        diff_mod.get_ticket_diff("PROJ-53", "api")
    assert e404.value.code == 404
    with pytest.raises(SlipwayError) as e_mode:
        diff_mod.get_ticket_diff("PROJ-53", "api", mode="invalid")
    assert e_mode.value.code == 400
    with pytest.raises(SlipwayError) as e_key:
        diff_mod.get_ticket_diff("NOT_A_KEY", "api")
    assert e_key.value.code == 400


@pytest.mark.parametrize(
    ("header", "exp_old", "exp_new"),
    [
        ("@@ -10,5 +12,7 @@ def foo():", (10, 5), (12, 7)),
        ("@@ -1 +1 @@", (1, 1), (1, 1)),
        ("@@ -0,0 +1,3 @@", (0, 0), (1, 3)),
        ("@@ -5,2 +0,0 @@", (5, 2), (0, 0)),
    ],
)
def test_parse_unified_diff_hunk_headers(header: str, exp_old: tuple[int, int], exp_new: tuple[int, int]) -> None:
    text = f"diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n{header}\n+line\n"
    parsed = diff_mod.parse_unified_diff(text)
    hunk = parsed["files"][0]["hunks"][0]
    assert (hunk["oldStart"], hunk["oldLines"]) == exp_old
    assert (hunk["newStart"], hunk["newLines"]) == exp_new


@pytest.mark.parametrize(
    ("marker", "expected_status", "expected_binary"),
    [
        ("new file mode 100644", "added", False),
        ("deleted file mode 100644", "deleted", False),
        ("GIT binary patch", "modified", True),
        ("Binary files a/x.bin and b/x.bin differ", "modified", True),
    ],
)
def test_parse_unified_diff_file_markers(
    marker: str, expected_status: str, expected_binary: bool
) -> None:
    text = f"diff --git a/x.bin b/x.bin\n{marker}\n"
    parsed = diff_mod.parse_unified_diff(text)
    f = parsed["files"][0]
    assert f["status"] == expected_status
    assert f["binary"] is expected_binary


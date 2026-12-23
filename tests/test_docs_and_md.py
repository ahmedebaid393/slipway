"""Tests for slipway.md (safe Markdown parser) and slipway.docs (versioning, comments, images, gates)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import pytest

from slipway import SlipwayError
from slipway import docs as docs_mod
from slipway import md as md_mod

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 32
WEBP_BYTES = b"RIFF\x24\x00\x00\x00WEBP" + b"\x00" * 16
GIF89_BYTES = b"GIF89a" + b"\x01\x00\x01\x00" + b"\x00" * 16
GIF87_BYTES = b"GIF87a" + b"\x01\x00\x01\x00" + b"\x00" * 16


# =============================================================================
# md.py: FNV-1a IDs, block parsing, inline tokens, link allowlist, no HTML
# =============================================================================

@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Hello `World`!", "hello world !"),
        ("**Bold** [link](url) > quote", "bold link url quote"),
        ("  Multiple\t\nSpaces  ", "multiple spaces"),
        (None, ""),
    ],
)
def test_md_normalize(raw: Any, expected: str) -> None:
    assert md_mod.normalize(raw) == expected


def test_md_parse_blocks_structure_paths_and_deterministic_ids() -> None:
    doc = """<!-- hidden HTML comment -->
# Top Heading

Intro paragraph
second line of intro.

## Section A

- item one
  continued line
  - nested item
1. ordered item

> quote line 1
> quote line 2

---

| Col A | Col B |
| :--- | ---: |
| a\\|1 | b2 |

```python
print("<script>alert(1)</script>")
```

Duplicate line

Duplicate line
"""
    blocks = md_mod.parse_blocks(doc)
    types = [b["type"] for b in blocks]
    assert types == [
        "heading",
        "para",
        "heading",
        "item",
        "item",
        "item",
        "quote",
        "rule",
        "table",
        "code",
        "para",
        "para",
    ]
    # HTML comment stripped, raw script tag kept literal inside code block
    assert all("hidden HTML comment" not in b["text"] for b in blocks)
    assert blocks[0]["level"] == 1 and blocks[0]["path"] == []
    assert blocks[1]["path"] == ["Top Heading"]
    assert blocks[1]["text"] == "Intro paragraph\nsecond line of intro."
    assert blocks[2]["level"] == 2 and blocks[2]["path"] == ["Top Heading"]
    assert blocks[3]["ordered"] is False and blocks[3]["depth"] == 0 and "continued line" in blocks[3]["text"]
    assert blocks[4]["depth"] == 1
    assert blocks[5]["ordered"] is True
    assert blocks[6]["text"] == "quote line 1\nquote line 2"
    assert blocks[8]["rows"] == [["Col A", "Col B"], ["a|1", "b2"]]
    assert blocks[9]["lang"] == "python" and "<script>" in blocks[9]["text"]

    # Deterministic FNV-1a IDs + duplicate suffixing
    blocks_again = md_mod.parse_blocks(doc)
    assert [b["id"] for b in blocks] == [b["id"] for b in blocks_again]
    assert blocks[-1]["id"] == f"{blocks[-2]['id']}-2"
    assert blocks[0]["id"].startswith("b")


@pytest.mark.parametrize(
    ("src", "expected_types", "expected_plain"),
    [
        ("plain text", ["text"], "plain text"),
        ("see `code` here", ["text", "code", "text"], "see code here"),
        ("**bold** and __also__", ["strong", "text", "strong"], "bold and also"),
        ("*em* and _it_ and foo_bar_baz", ["em", "text", "em", "text"], "em and it and foo_bar_baz"),
        ("<b>raw html</b> stays literal", ["text"], "<b>raw html</b> stays literal"),
        ("[PR](https://github.com/org/repo/pull/1)", ["link"], "PR"),
        ("[Jira](https://acme.atlassian.net/browse/PROJ-1)", ["link"], "Jira"),
        ("[evil](javascript:alert)", ["text"], "evil"),
        ("[evil](javascript:alert(1))", ["text", "text"], "evil)"),
        ("[http](http://github.com/org/repo)", ["text"], "http"),
        ("[other](https://evil.example.com/phish)", ["text"], "other"),
        ("[data](data:text/html,hi)", ["text"], "data"),
        ("``a`b``", ["code"], "a`b"),
        ("**bold _and em_**", ["strong"], "bold and em"),
    ],
)
def test_md_inline_and_link_allowlist(
    src: str, expected_types: list[str], expected_plain: str
) -> None:
    tokens = md_mod.inline(src)
    assert [t["t"] for t in tokens] == expected_types
    assert md_mod.plain_text(src) == expected_plain


@pytest.mark.parametrize(
    ("md_src", "expected_type"),
    [
        ("# H1", "heading"),
        ("###### H6", "heading"),
        ("just a paragraph", "para"),
        ("  indented paragraph", "para"),
        ("```\ncode\n```", "code"),
        ("~~~bash\necho hi\n~~~", "code"),
        ("***", "rule"),
        ("___", "rule"),
        ("> quoted", "quote"),
        ("* bullet", "item"),
        ("+ plus", "item"),
        ("2) numbered", "item"),
        ("| a | b |\n| - | - |\n| 1 | 2 |", "table"),
    ],
)
def test_md_block_types_parametrized(md_src: str, expected_type: str) -> None:
    blocks = md_mod.parse_blocks(md_src)
    assert len(blocks) == 1
    assert blocks[0]["type"] == expected_type
    assert blocks[0]["id"].startswith("b")


# =============================================================================
# docs.py: versioning, SHA-256, LCS diff, comments, fuzzy anchoring
# =============================================================================

def _seed_doc(home: Path, key: str, doc: str, content: str) -> Path:
    d = home / ".slipway" / key
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{doc}.md"
    f.write_text(content, encoding="utf-8")
    return f


def test_docs_list_versioning_and_compare_diff(isolated_home: Path, write_config: Any) -> None:
    write_config()
    _seed_doc(isolated_home, "PROJ-1", "refined", "# Intent\n\nOriginal goal sentence.\n")
    _seed_doc(isolated_home, "PROJ-1", "spec", "# Spec\n\nDetails.\n")
    _seed_doc(isolated_home, "PROJ-1", "plan-web", "# Plan Web\n")
    _seed_doc(isolated_home, "PROJ-1", "plan-api", "# Plan API\n")

    listed = docs_mod.doc_list("PROJ-1")
    assert [d["doc"] for d in listed] == ["refined", "spec", "plan-api", "plan-web"]
    assert [d["gate"] for d in listed] == ["ticket", "ticket", "plan", "plan"]

    v1 = docs_mod.versions("PROJ-1", "refined")
    assert len(v1) == 1 and v1[0]["v"] == 1 and len(v1[0]["hash"]) == 64

    # Calling versions again with unchanged content does not create v2
    assert len(docs_mod.versions("PROJ-1", "refined")) == 1

    # Editing content bumps to v2
    _seed_doc(isolated_home, "PROJ-1", "refined", "# Intent\n\nUpdated goal sentence.\n")
    v2 = docs_mod.versions("PROJ-1", "refined")
    assert len(v2) == 2 and v2[1]["v"] == 2 and v2[1]["hash"] != v1[0]["hash"]

    # get_doc with compare=True produces LCS diff with word highlights
    view = docs_mod.get_doc("PROJ-1", "refined", v=2, compare=True)
    assert view["v"] == 2 and view["latest"] == 2
    assert view["diff"] is not None
    del_ops = [op for op in view["diff"] if op["op"] == "del"]
    add_ops = [op for op in view["diff"] if op["op"] == "add"]
    assert del_ops and add_ops
    assert "words" in del_ops[0] and "words" in add_ops[0]

    # Version clamping & 404/400 errors
    assert docs_mod.get_doc("PROJ-1", "refined", v=999)["v"] == 2
    assert docs_mod.get_doc("PROJ-1", "refined", v=1)["text"] == "# Intent\n\nOriginal goal sentence.\n"
    with pytest.raises(SlipwayError) as exc404:
        docs_mod.get_doc("PROJ-1", "plan-missing")
    assert exc404.value.code == 404
    with pytest.raises(SlipwayError) as exc400:
        docs_mod.versions("PROJ-1", "../escape")
    assert exc400.value.code == 400


def test_diff_text_lcs_and_html_comment_stripping() -> None:
    ops = docs_mod.diff_text("<!-- c1 -->hello world\nkeep", "hello slipway\nkeep")
    assert [o["op"] for o in ops] == ["del", "add", "eq"]
    assert any(changed and tok == "world" for changed, tok in ops[0]["words"])
    assert any(changed and tok == "slipway" for changed, tok in ops[1]["words"])


def test_comments_crud_and_fuzzy_anchoring(isolated_home: Path, write_config: Any) -> None:
    write_config()
    _seed_doc(
        isolated_home,
        "PROJ-2",
        "refined",
        "# Goals\n\nImplement secure OAuth token refresh for mobile clients.\n\nRemove legacy XML parser.\n",
    )
    d1 = docs_mod.get_doc("PROJ-2", "refined")
    para_oauth = d1["blocks"][1]
    para_xml = d1["blocks"][2]

    # Add anchored & general comments
    c_oauth = docs_mod.add_comment(
        "PROJ-2", "refined", {"blockId": para_oauth["id"], "kind": "change", "text": "Use PKCE flow"}, by="alice"
    )
    c_xml = docs_mod.add_comment(
        "PROJ-2", "refined", {"blockId": para_xml["id"], "kind": "question", "text": "Still needed?"}, by="alice"
    )
    c_gen = docs_mod.add_comment(
        "PROJ-2", "refined", {"blockId": None, "kind": "suggestion", "text": "Looks clean"}, by="alice"
    )

    # Stale blockId -> 409, bad kind -> 400, empty text -> 400
    with pytest.raises(SlipwayError) as e_stale:
        docs_mod.add_comment("PROJ-2", "refined", {"blockId": "bnonexistent", "kind": "change", "text": "x"}, by="alice")
    assert e_stale.value.code == 409
    with pytest.raises(SlipwayError):
        docs_mod.add_comment("PROJ-2", "refined", {"kind": "bogus", "text": "x"}, by="alice")
    with pytest.raises(SlipwayError):
        docs_mod.add_comment("PROJ-2", "refined", {"kind": "change", "text": "   "}, by="alice")

    # Edit own open comment; cannot edit someone else's (403)
    docs_mod.edit_comment("PROJ-2", "refined", c_gen["id"], {"text": "Looks very clean"}, by="alice")
    with pytest.raises(SlipwayError) as e_forb:
        docs_mod.edit_comment("PROJ-2", "refined", c_gen["id"], {"text": "hack"}, by="bob")
    assert e_forb.value.code == 403

    # Update doc: slightly reword oauth paragraph (moved), completely delete xml paragraph (outdated)
    _seed_doc(
        isolated_home,
        "PROJ-2",
        "refined",
        "# Goals\n\nImplement secure OAuth token refresh for mobile clients with PKCE.\n\nBrand new unrelated paragraph.\n",
    )
    d2 = docs_mod.get_doc("PROJ-2", "refined")
    by_cid = {c["id"]: c for c in d2["comments"]}
    assert by_cid[c_oauth["id"]]["anchor"] == "moved"
    assert by_cid[c_oauth["id"]]["at_block"] == d2["blocks"][1]["id"]
    assert by_cid[c_xml["id"]]["anchor"] == "outdated"
    assert by_cid[c_xml["id"]]["at_block"] is None
    assert by_cid[c_gen["id"]]["anchor"] == "general"

    # Once agent replies in .replies.json, editing comment raises 409
    replies_path = isolated_home / ".slipway" / "PROJ-2" / "review" / "refined.replies.json"
    replies_path.write_text(
        json.dumps({c_oauth["id"]: {"status": "addressed", "reply": "Added PKCE", "v": 2}}),
        encoding="utf-8",
    )
    with pytest.raises(SlipwayError) as e_answered:
        docs_mod.edit_comment("PROJ-2", "refined", c_oauth["id"], {"text": "change again"}, by="alice")
    assert e_answered.value.code == 409

    # Delete open comment
    docs_mod.edit_comment("PROJ-2", "refined", c_gen["id"], {}, by="alice", remove=True)
    d3 = docs_mod.get_doc("PROJ-2", "refined")
    assert all(c["id"] != c_gen["id"] for c in d3["comments"])


# =============================================================================
# docs.py: image magic-byte validation & attachments
# =============================================================================

@pytest.mark.parametrize(
    ("buf", "expected"),
    [
        (PNG_BYTES, "png"),
        (JPEG_BYTES, "jpg"),
        (WEBP_BYTES, "webp"),
        (GIF89_BYTES, "gif"),
        (GIF87_BYTES, "gif"),
        (b"<svg xmlns='http://www.w3.org/2000/svg'></svg>", None),
        (b"not an image", None),
        (b"\x89PNG", None),  # truncated
    ],
)
def test_image_magic_bytes(buf: bytes, expected: str | None) -> None:
    assert docs_mod.image_kind(buf) == expected


def test_save_and_attach_images(isolated_home: Path, write_config: Any) -> None:
    write_config()
    _seed_doc(isolated_home, "PROJ-3", "refined", "# Intent\n\nBody.\n")

    saved = docs_mod.save_image("PROJ-3", PNG_BYTES)
    assert saved["id"].endswith(".png") and len(saved["id"]) == 28
    # Content-addressed dedup returns same id
    assert docs_mod.save_image("PROJ-3", PNG_BYTES)["id"] == saved["id"]

    info = docs_mod.image_file("PROJ-3", saved["id"])
    assert info is not None and info["type"] == "image/png"
    assert docs_mod.image_file("PROJ-3", "../evil.png") is None
    assert docs_mod.image_file("PROJ-3", "a" * 24 + ".png") is None

    # Oversize -> 413, SVG -> 415
    with pytest.raises(SlipwayError) as e413:
        docs_mod.save_image("PROJ-3", b"\x89PNG\r\n\x1a\n" + b"0" * (docs_mod.IMAGE_MAX + 1))
    assert e413.value.code == 413
    with pytest.raises(SlipwayError) as e415:
        docs_mod.save_image("PROJ-3", b"<svg></svg>")
    assert e415.value.code == 415

    # Comment with image only (empty text allowed!)
    c = docs_mod.add_comment("PROJ-3", "refined", {"kind": "change", "text": "", "attachments": [saved["id"]]}, by="alice")
    assert c["attachments"] == [saved["id"]]

    # >6 images rejected
    extra_ids = [docs_mod.save_image("PROJ-3", PNG_BYTES + bytes([i]))["id"] for i in range(7)]
    with pytest.raises(SlipwayError, match="at most 6"):
        docs_mod.add_comment("PROJ-3", "refined", {"kind": "change", "text": "too many", "attachments": extra_ids}, by="alice")


# =============================================================================
# docs.py: version-bound approvals, stale 409, gate_check, pending clamping, whoami
# =============================================================================

def test_gates_decide_stale_409_and_gate_check(
    isolated_home: Path, write_config: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_config()
    monkeypatch.setenv("SLIPWAY_UI_TEST_LOGIN", "octocat")
    assert docs_mod.whoami() == "octocat"

    # No docs yet -> 409; no reviewer login -> 503
    with pytest.raises(SlipwayError) as e_nouser:
        docs_mod.decide("PROJ-4", "ticket", "approve", {}, by=None)
    assert e_nouser.value.code == 503
    with pytest.raises(SlipwayError) as e_nodoc:
        docs_mod.decide("PROJ-4", "ticket", "approve", {}, by="octocat")
    assert e_nodoc.value.code == 409

    assert docs_mod.gate_check("PROJ-4", "ticket") == {"status": "none"}

    # Create refined.md and pending.json with future timestamp (clamped to mtime!)
    _seed_doc(isolated_home, "PROJ-4", "refined", "# Intent v1\n")
    pend_file = isolated_home / ".slipway" / "PROJ-4" / "pending.json"
    pend_file.write_text(json.dumps({"type": "gate", "gate": "ticket", "at": "2099-01-01T00:00:00Z"}), encoding="utf-8")
    clamped = docs_mod.read_pending("PROJ-4")
    assert clamped is not None and not clamped["at"].startswith("2099")
    assert docs_mod.gate_check("PROJ-4", "ticket") == {"status": "waiting"}

    # Stale seen version -> 409
    with pytest.raises(SlipwayError) as e_ver:
        docs_mod.decide("PROJ-4", "ticket", "approve", {"refined": 99}, by="octocat")
    assert e_ver.value.code == 409

    # Requesting changes without comments -> 400
    with pytest.raises(SlipwayError) as e_nocomment:
        docs_mod.decide("PROJ-4", "ticket", "changes", {"refined": 1}, by="octocat")
    assert e_nocomment.value.code == 400

    # Add comment + attachment, then request changes
    img = docs_mod.save_image("PROJ-4", PNG_BYTES)
    docs_mod.add_comment("PROJ-4", "refined", {"kind": "change", "text": "Clarify scope", "attachments": [img["id"]]}, by="octocat")
    dec_changes = docs_mod.decide("PROJ-4", "ticket", "changes", {"refined": 1}, by="octocat")
    assert dec_changes["decision"] == "changes"
    chk_changes = docs_mod.gate_check("PROJ-4", "ticket")
    assert chk_changes["status"] == "changes"
    assert len(chk_changes["comments"]) == 1
    assert chk_changes["comments"][0]["images"][0].endswith(img["id"])

    # Approve v1 -> gate_check returns approved
    dec_ok = docs_mod.decide("PROJ-4", "ticket", "approve", {"refined": 1}, by="octocat")
    assert dec_ok["decision"] == "approve"
    chk_ok = docs_mod.gate_check("PROJ-4", "ticket")
    assert chk_ok["status"] == "approved" and chk_ok["by"] == "octocat"

    # Tampering with refined.md after approval -> gate_check returns stale!
    _seed_doc(isolated_home, "PROJ-4", "refined", "# Intent v1 tampered!\n")
    chk_stale = docs_mod.gate_check("PROJ-4", "ticket")
    assert chk_stale["status"] == "stale"

    # Reload v2, stop at gate -> stopped
    docs_mod.versions("PROJ-4", "refined")
    docs_mod.decide("PROJ-4", "ticket", "stop", {"refined": 2}, by="octocat")
    assert docs_mod.gate_check("PROJ-4", "ticket")["status"] == "stopped"

    # A newer pending.json supersedes older decision -> waiting again
    future_mtime = time.time() + 5
    pend_file.write_text(json.dumps({"type": "gate", "gate": "ticket", "at": "2099-01-01T00:00:00Z"}), encoding="utf-8")
    os.utime(pend_file, (future_mtime, future_mtime))
    assert docs_mod.gate_check("PROJ-4", "ticket") == {"status": "waiting"}

    summary = docs_mod.review_summary("PROJ-4")
    assert summary["open"]["refined"] == 1
    assert summary["gates"]["ticket"]["waiting"] is True
    assert docs_mod.gate_check("BAD-KEY", "ticket")["status"] == "error"
    assert docs_mod.gate_check("PROJ-4", "invalid")["status"] == "error"


@pytest.mark.parametrize(
    ("doc_name", "should_fail"),
    [
        ("refined", False),
        ("spec", False),
        ("plan-api", False),
        ("plan-my-service-2", False),
        ("plan-", True),
        ("plan-UPPER", True),
        ("../secret", True),
        ("notes", True),
    ],
)
def test_docs_name_validation(isolated_home: Path, write_config: Any, doc_name: str, should_fail: bool) -> None:
    write_config()
    if should_fail:
        with pytest.raises(SlipwayError) as exc:
            docs_mod.versions("PROJ-5", doc_name)
        assert exc.value.code == 400
    else:
        assert docs_mod.versions("PROJ-5", doc_name) == []


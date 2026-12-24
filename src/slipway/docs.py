"""Document versioning, anchored review comments, image attachments, and human gate approvals.

Manages files under ~/.slipway/<KEY>/:
- versions/<doc>.v<N>.md + versions/<doc>.json  immutable snapshots on content change
- review/<doc>.json                             reviewer comments (human-only)
- review/<doc>.replies.json                     agent replies per comment
- review/attachments/<sha256[:24]>.<ext>        validated PNG/JPEG/WebP/GIF attachments
- pending.json                                  pending gate request written by skills
- approvals.json                                gate decisions (human-only)
"""

from __future__ import annotations

import datetime
import os
import re
import subprocess
import tempfile
import time
from typing import Any

from slipway.config import home_dir
from slipway.docs_comments import (
    KINDS,
    _anchor,
    _comments_file,
    _iso_now,
    _read_comments,
    _read_json,
    _replies_file,
    _similarity,
    _with_replies,
    _words,
    _write_json,
    add_comment,
    edit_comment,
)
from slipway.docs_diff import _HTML_COMMENT_RE, _lcs, diff_text
from slipway.docs_gates import (
    GATES,
    _approvals_file,
    _parse_iso_ts,
    decide,
    gate_check,
    gate_state,
    read_approvals,
    read_pending,
)
from slipway.docs_images import (
    _GIF_MAGIC_RE,
    ATTACH_RE,
    IMAGE_MAX,
    IMAGE_TYPES,
    IMAGES_PER_COMMENT,
    _attach_dir,
    _check_attachments,
    _dir_of,
    _sha256_hex,
    http_error,
    image_file,
    image_kind,
    save_image,
)
from slipway.md import parse_blocks
from slipway.state_atomic import update_json

__all__ = [
    "ATTACH_RE",
    "DOC_RE",
    "GATES",
    "IMAGES_PER_COMMENT",
    "IMAGE_MAX",
    "IMAGE_TYPES",
    "KINDS",
    "PLAN_FILE_RE",
    "_GIF_MAGIC_RE",
    "_HTML_COMMENT_RE",
    "_anchor",
    "_approvals_file",
    "_attach_dir",
    "_check_attachments",
    "_comments_file",
    "_dir_of",
    "_iso_now",
    "_lcs",
    "_parse_iso_ts",
    "_read_comments",
    "_read_json",
    "_replies_file",
    "_sha256_hex",
    "_similarity",
    "_version_text",
    "_who_cache",
    "_with_replies",
    "_words",
    "_write_json",
    "addComment",
    "add_comment",
    "clear_whoami_cache",
    "decide",
    "diff",
    "diff_text",
    "docList",
    "doc_list",
    "editComment",
    "edit_comment",
    "gateState",
    "gate_check",
    "gate_state",
    "getDoc",
    "get_doc",
    "http_error",
    "imageFile",
    "imageKind",
    "image_file",
    "image_kind",
    "is_test_home",
    "readApprovals",
    "readPending",
    "read_approvals",
    "read_pending",
    "reviewSummary",
    "review_summary",
    "saveImage",
    "save_image",
    "versions",
    "whoami",
]

DOC_RE = re.compile(r"^(refined|spec|plan-[a-z0-9-]+)$")
PLAN_FILE_RE = re.compile(r"^plan-[a-z0-9-]+\.md$")

_who_cache: dict[str, Any] = {"at": 0.0, "login": None}


def is_test_home() -> bool:
    """Return True only when HOME points inside the system temp directory."""
    try:
        real_home = os.path.realpath(str(home_dir()))
        real_tmp = os.path.realpath(tempfile.gettempdir())
        return real_home == real_tmp or real_home.startswith(real_tmp + os.sep)
    except OSError:
        return False


def whoami(*, force_refresh: bool = False) -> str | None:
    """Return the active GitHub login (cached 10 minutes), honoring test login in temp HOME."""
    if is_test_home() and os.environ.get("SLIPWAY_UI_TEST_LOGIN"):
        return os.environ["SLIPWAY_UI_TEST_LOGIN"]
    now = time.time()
    if not force_refresh and _who_cache["login"] and (now - _who_cache["at"] < 600.0):
        return str(_who_cache["login"])
    try:
        res = subprocess.run(
            ["gh", "api", "user", "--jq", ".login"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
            shell=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            _who_cache["at"] = now
            _who_cache["login"] = res.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return _who_cache["login"]


def clear_whoami_cache() -> None:
    _who_cache["at"] = 0.0
    _who_cache["login"] = None


def doc_list(key: str) -> list[dict[str, str]]:
    """List reviewable documents (refined, spec, plan-<repo>) for a ticket."""
    d = _dir_of(key)
    try:
        files = os.listdir(d)
    except OSError:
        return []
    out: list[dict[str, str]] = []
    if "refined.md" in files:
        out.append({"doc": "refined", "label": "Intent", "gate": "ticket"})
    if "spec.md" in files:
        out.append({"doc": "spec", "label": "Spec", "gate": "ticket"})
    for fname in sorted(f for f in files if PLAN_FILE_RE.fullmatch(f)):
        repo = fname[5:-3]
        out.append({"doc": f"plan-{repo}", "label": f"Plan · {repo}", "gate": "plan"})
    return out


def versions(key: str, doc: str) -> list[dict[str, Any]]:
    """Snapshot <doc>.md if its content changed since the last recorded version."""
    if not DOC_RE.fullmatch(doc):
        raise http_error(400, "bad document")
    d = _dir_of(key)
    doc_file = d / f"{doc}.md"
    meta_file = d / "versions" / f"{doc}.json"

    try:
        if doc_file.is_symlink() or not doc_file.resolve().is_relative_to(d.resolve()):
            raise http_error(400, "bad document")
        raw_bytes = doc_file.read_bytes()
        text = raw_bytes.decode("utf-8", errors="replace")
    except OSError:
        existing = _read_json(meta_file, [])
        return existing if isinstance(existing, list) else []

    content_hash = _sha256_hex(raw_bytes)
    try:
        mtime = doc_file.stat().st_mtime
        at = (
            datetime.datetime.fromtimestamp(mtime, tz=datetime.UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )
    except OSError:
        at = _iso_now()

    def _update_versions(cur: Any) -> list[dict[str, Any]]:
        ver_list = list(cur) if isinstance(cur, list) else []
        if not ver_list or ver_list[-1].get("hash") != content_hash:
            v_num = (int(ver_list[-1].get("v", 0)) if ver_list else 0) + 1
            meta_file.parent.mkdir(parents=True, exist_ok=True)
            (d / "versions" / f"{doc}.v{v_num}.md").write_text(text, encoding="utf-8")
            ver_list.append({"v": v_num, "hash": content_hash, "at": at})
        return ver_list

    return update_json(meta_file, _update_versions)


def _version_text(key: str, doc: str, v: int) -> str | None:
    try:
        return (_dir_of(key) / "versions" / f"{doc}.v{v}.md").read_text(encoding="utf-8")
    except OSError:
        return None


def get_doc(
    key: str,
    doc: str,
    v: int | str | None = None,
    compare: bool = False,
) -> dict[str, Any]:
    """Return full document view including versions, parsed blocks, anchored comments, and optional diff."""
    meta = next((d for d in doc_list(key) if d["doc"] == doc), None)
    if not meta:
        raise http_error(404, "no such document")
    ver_list = versions(key, doc)
    latest = int(ver_list[-1]["v"]) if ver_list else 0
    try:
        req_v = int(v) if v not in (None, "") else latest
    except (TypeError, ValueError):
        req_v = latest
    want = min(max(1, req_v or latest), latest) if latest > 0 else 0
    text = (_version_text(key, doc, want) if want > 0 else "") or ""
    blocks = parse_blocks(text)
    comments = _anchor(_with_replies(key, doc, _read_comments(key, doc)), blocks)
    diff_ops = diff_text(_version_text(key, doc, want - 1) or "", text) if compare and want > 1 else None
    return {
        **meta,
        "key": key,
        "versions": [{"v": item["v"], "at": item["at"]} for item in ver_list],
        "v": want,
        "latest": latest,
        "text": text,
        "blocks": blocks,
        "comments": comments,
        "diff": diff_ops,
        "gateState": gate_state(key, meta["gate"]),
    }


def review_summary(key: str) -> dict[str, Any]:
    """Summarize open review comments and gate statuses for a ticket."""
    docs = doc_list(key)
    open_counts = {
        d["doc"]: sum(1 for c in _with_replies(key, d["doc"], _read_comments(key, d["doc"])) if c["status"] == "open")
        for d in docs
    }
    return {"docs": docs, "open": open_counts, "gates": {"ticket": gate_state(key, "ticket"), "plan": gate_state(key, "plan")}}


# Aliases matching legacy JS exports
imageKind, saveImage, imageFile = image_kind, save_image, image_file
docList, getDoc, addComment, editComment = doc_list, get_doc, add_comment, edit_comment
readApprovals, readPending, gateState, diff, reviewSummary = read_approvals, read_pending, gate_state, diff_text, review_summary

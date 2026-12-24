"""Anchored review comments, replies, fuzzy re-anchoring, and JSON helpers."""

from __future__ import annotations

import datetime
import json
import os
import re
import secrets
from pathlib import Path
from typing import Any

from slipway.docs_images import _check_attachments, _dir_of, http_error
from slipway.md import normalize, plain_text
from slipway.state_atomic import update_json

KINDS: tuple[str, ...] = ("change", "question", "suggestion")
_SAFE_DOC_RE = re.compile(r"^(?:refined|spec|plan(?:-[A-Za-z0-9._-]+)?)$")


def _iso_now() -> str:
    return (
        datetime.datetime.now(datetime.UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f"{path.name}.{os.getpid()}.{secrets.token_hex(3)}.tmp"
    tmp.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _validate_review_doc(key: str, doc: str, suffix: str) -> Path:
    if not isinstance(doc, str) or not _SAFE_DOC_RE.fullmatch(doc) or ".." in doc:
        raise http_error(400, "bad document")
    review_dir = (_dir_of(key) / "review").resolve()
    target = (review_dir / f"{doc}{suffix}").resolve()
    if not target.is_relative_to(review_dir):
        raise http_error(400, "bad document")
    return _dir_of(key) / "review" / f"{doc}{suffix}"


def _comments_file(key: str, doc: str) -> Path:
    return _validate_review_doc(key, doc, ".json")


def _replies_file(key: str, doc: str) -> Path:
    return _validate_review_doc(key, doc, ".replies.json")


def _read_comments(key: str, doc: str) -> list[dict[str, Any]]:
    data = _read_json(_comments_file(key, doc), {"comments": []})
    if isinstance(data, dict) and isinstance(data.get("comments"), list):
        return data["comments"]
    return []


def _words(s: Any) -> set[str]:
    return {w for w in normalize(s).split(" ") if len(w) > 2}


def _similarity(quote: Any, block_text: Any) -> float:
    q_str = str(quote or "")
    a = _words(q_str)
    b = _words(str(block_text)[: len(q_str) + 120])
    if not a or not b:
        return 0.0
    shared = len(a & b)
    return (shared / len(a)) * min(1.0, (len(b) / len(a)) + 0.5)


def _anchor(comments: list[dict[str, Any]], blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id = {b["id"]: b for b in blocks}
    out: list[dict[str, Any]] = []
    for c in comments:
        block_id = c.get("blockId")
        if not block_id:
            out.append({**c, "anchor": "general", "at_block": None})
            continue
        if block_id in by_id:
            out.append({**c, "anchor": "exact", "at_block": block_id})
            continue
        best: dict[str, Any] | None = None
        score = 0.0
        c_path = c.get("path") or []
        c_last = c_path[-1] if c_path else None
        for b in blocks:
            b_path = b.get("path") or []
            b_last = b_path[-1] if b_path else None
            bonus = 0.1 if (b_last == c_last) else 0.0
            s = _similarity(c.get("quote"), plain_text(b["text"])) + bonus
            if s > score:
                score = s
                best = b
        if score >= 0.7 and best is not None:
            out.append({**c, "anchor": "moved", "at_block": best["id"]})
        else:
            out.append({**c, "anchor": "outdated", "at_block": None})
    return out


def _with_replies(key: str, doc: str, comments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    replies = _read_json(_replies_file(key, doc), {})
    if not isinstance(replies, dict):
        replies = {}
    out: list[dict[str, Any]] = []
    for c in comments:
        r = replies.get(c.get("id"))
        if isinstance(r, dict) and r.get("status") in ("addressed", "declined"):
            status = r["status"]
        else:
            status = "open"
        reply_obj = (
            {
                "text": str(r.get("reply") or "")[:4000],
                "at": r.get("at"),
                "v": r.get("v"),
            }
            if isinstance(r, dict)
            else None
        )
        out.append({**c, "status": status, "reply": reply_obj})
    return out


def add_comment(
    key: str,
    doc: str,
    payload: dict[str, Any],
    by: str,
) -> dict[str, Any]:
    """Add a review comment anchored to a block (or general) on the latest document version."""
    from slipway.docs import get_doc

    d = get_doc(key, doc)
    kind = payload.get("kind")
    if kind not in KINDS:
        raise http_error(400, "kind must be change, question or suggestion")
    body = str(payload.get("text") or "").strip()
    images = _check_attachments(key, payload.get("attachments"))
    if (not body and not images) or len(body) > 4000:
        raise http_error(400, "comment must be 1–4000 characters, or an image")

    block_id = payload.get("blockId")
    block = None
    if block_id is not None:
        block = next((b for b in d["blocks"] if b["id"] == block_id), None)
        if block is None:
            raise http_error(409, "that paragraph changed; reload the document")

    comment: dict[str, Any] = {
        "id": f"c{secrets.token_hex(5)}",
        "blockId": block["id"] if block else None,
        "quote": plain_text(block["text"])[:240] if block else None,
        "path": block["path"] if block else [],
        "kind": kind,
        "text": body,
        "by": by,
        "at": _iso_now(),
        "v": d["latest"],
    }
    if images:
        comment["attachments"] = images

    def _append(cur: Any) -> dict[str, Any]:
        items = list(cur.get("comments", [])) if isinstance(cur, dict) and isinstance(cur.get("comments"), list) else []
        items.append(comment)
        return {"comments": items}

    update_json(_comments_file(key, doc), _append)
    return comment


def edit_comment(
    key: str,
    doc: str,
    comment_id: str,
    payload: dict[str, Any],
    by: str,
    remove: bool = False,
) -> dict[str, bool]:
    """Edit or delete a reviewer's own open comment."""
    def _mutate(cur: Any) -> dict[str, Any]:
        all_comments = (
            list(cur.get("comments", []))
            if isinstance(cur, dict) and isinstance(cur.get("comments"), list)
            else []
        )
        idx = next((i for i, c in enumerate(all_comments) if c.get("id") == comment_id), -1)
        if idx < 0:
            raise http_error(404, "no such comment")
        existing = all_comments[idx]
        if existing.get("by") != by:
            raise http_error(403, "you can only change your own comments")
        if _with_replies(key, doc, [existing])[0]["status"] != "open":
            raise http_error(409, "the agent already answered it; add a new comment instead")

        if remove:
            all_comments.pop(idx)
        else:
            raw_text = payload.get("text")
            body = str(existing.get("text", "") if raw_text is None else raw_text).strip()
            if "attachments" in payload:
                images = _check_attachments(key, payload.get("attachments"))
            else:
                images = existing.get("attachments") or []
            if (not body and not images) or len(body) > 4000:
                raise http_error(400, "comment must be 1–4000 characters, or an image")
            kind = payload.get("kind")
            if kind and kind not in KINDS:
                raise http_error(400, "bad kind")
            updated = {
                **existing,
                "text": body,
                "kind": kind or existing.get("kind"),
                "editedAt": _iso_now(),
            }
            if images:
                updated["attachments"] = images
            else:
                updated.pop("attachments", None)
            all_comments[idx] = updated
        return {"comments": all_comments}

    update_json(_comments_file(key, doc), _mutate)
    return {"ok": True}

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
import hashlib
import json
import os
import re
import secrets
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from slipway import APP_NAME, SlipwayError
from slipway.config import home_dir, slipway_dir
from slipway.keys import is_valid_key
from slipway.md import normalize, parse_blocks, plain_text

DOC_RE = re.compile(r"^(refined|spec|plan-[a-z0-9-]+)$")
PLAN_FILE_RE = re.compile(r"^plan-[a-z0-9-]+\.md$")
KINDS: tuple[str, ...] = ("change", "question", "suggestion")

IMAGE_MAX = 5 * 1024 * 1024
IMAGES_PER_COMMENT = 6
IMAGE_TYPES: dict[str, str] = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "webp": "image/webp",
    "gif": "image/gif",
}
ATTACH_RE = re.compile(r"^[a-f0-9]{24}\.(png|jpg|webp|gif)$")
_GIF_MAGIC_RE = re.compile(rb"^GIF8[79]a")
_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")

GATES: dict[str, dict[str, str]] = {
    "ticket": {"label": "Gate 1", "name": "intent"},
    "plan": {"label": "Gate 2", "name": "plan"},
}

_who_cache: dict[str, Any] = {"at": 0.0, "login": None}


def http_error(code: int, message: str) -> SlipwayError:
    return SlipwayError(message, code=code)


def _iso_now() -> str:
    return (
        datetime.datetime.now(datetime.UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _sha256_hex(data: str | bytes) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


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


def _dir_of(key: str) -> Path:
    if not is_valid_key(key):
        raise http_error(400, "bad ticket key")
    return slipway_dir() / key


def _parse_iso_ts(ts: Any) -> float | None:
    if not isinstance(ts, str) or not ts:
        return None
    try:
        return datetime.datetime.fromisoformat(ts).timestamp()
    except ValueError:
        return None


# ---- Images ----


def image_kind(buf: bytes) -> str | None:
    """Detect image format strictly from magic bytes (PNG, JPEG, WebP, GIF; SVG refused)."""
    if len(buf) > 8 and buf[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if len(buf) > 3 and buf[0] == 0xFF and buf[1] == 0xD8 and buf[2] == 0xFF:
        return "jpg"
    if len(buf) > 12 and buf[:4] == b"RIFF" and buf[8:12] == b"WEBP":
        return "webp"
    if len(buf) > 6 and _GIF_MAGIC_RE.match(buf[:6]):
        return "gif"
    return None


def _attach_dir(key: str) -> Path:
    return _dir_of(key) / "review" / "attachments"


def save_image(key: str, buf: bytes) -> dict[str, Any]:
    """Validate and content-address store an uploaded review attachment image."""
    if not buf or len(buf) > IMAGE_MAX:
        raise http_error(413, f"an image must be at most {IMAGE_MAX // (1024 * 1024)} MB")
    ext = image_kind(buf)
    if not ext:
        raise http_error(415, "only PNG, JPEG, WebP or GIF images")
    img_id = f"{_sha256_hex(buf)[:24]}.{ext}"
    target_dir = _attach_dir(key)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / img_id
    if not target.exists():
        target.write_bytes(buf)
    return {"id": img_id, "bytes": len(buf)}


def image_file(key: str, img_id: str) -> dict[str, Any] | None:
    """Resolve an attachment ID to its file path and MIME type, or None if invalid/missing."""
    sid = str(img_id)
    if not ATTACH_RE.fullmatch(sid):
        return None
    target = _attach_dir(key) / sid
    if not target.is_file():
        return None
    ext = sid.rsplit(".", 1)[-1]
    return {"file": str(target), "path": target, "type": IMAGE_TYPES[ext]}


def _check_attachments(key: str, attachments: Any) -> list[str]:
    if not attachments:
        return []
    raw_list = attachments if isinstance(attachments, list) else [attachments]
    ids = list(dict.fromkeys(str(x) for x in raw_list))
    if len(ids) > IMAGES_PER_COMMENT:
        raise http_error(400, f"at most {IMAGES_PER_COMMENT} images per comment")
    for img_id in ids:
        if not image_file(key, img_id):
            raise http_error(400, "an image is missing; attach it again")
    return ids


# ---- Reviewer identity ----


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


# ---- Documents & versions ----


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
    ver_list: list[dict[str, Any]] = _read_json(meta_file, [])
    if not isinstance(ver_list, list):
        ver_list = []

    try:
        text = doc_file.read_text(encoding="utf-8")
    except OSError:
        return ver_list

    content_hash = _sha256_hex(text)
    if not ver_list or ver_list[-1].get("hash") != content_hash:
        v_num = (int(ver_list[-1].get("v", 0)) if ver_list else 0) + 1
        try:
            mtime = doc_file.stat().st_mtime
            at = (
                datetime.datetime.fromtimestamp(mtime, tz=datetime.UTC)
                .isoformat(timespec="milliseconds")
                .replace("+00:00", "Z")
            )
        except OSError:
            at = _iso_now()
        meta_file.parent.mkdir(parents=True, exist_ok=True)
        (d / "versions" / f"{doc}.v{v_num}.md").write_text(text, encoding="utf-8")
        ver_list.append({"v": v_num, "hash": content_hash, "at": at})
        _write_json(meta_file, ver_list)
    return ver_list


def _version_text(key: str, doc: str, v: int) -> str | None:
    try:
        return (_dir_of(key) / "versions" / f"{doc}.v{v}.md").read_text(encoding="utf-8")
    except OSError:
        return None


# ---- Comments & fuzzy anchoring ----


def _comments_file(key: str, doc: str) -> Path:
    return _dir_of(key) / "review" / f"{doc}.json"


def _replies_file(key: str, doc: str) -> Path:
    return _dir_of(key) / "review" / f"{doc}.replies.json"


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
    diff_ops = None
    if compare and want > 1:
        diff_ops = diff_text(_version_text(key, doc, want - 1) or "", text)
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


def add_comment(
    key: str,
    doc: str,
    payload: dict[str, Any],
    by: str,
) -> dict[str, Any]:
    """Add a review comment anchored to a block (or general) on the latest document version."""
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

    all_comments = _read_comments(key, doc)
    all_comments.append(comment)
    _write_json(_comments_file(key, doc), {"comments": all_comments})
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
    all_comments = _read_comments(key, doc)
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

    _write_json(_comments_file(key, doc), {"comments": all_comments})
    return {"ok": True}


# ---- Gates ----


def _approvals_file(key: str) -> Path:
    return _dir_of(key) / "approvals.json"


def read_approvals(key: str) -> dict[str, Any]:
    data = _read_json(_approvals_file(key), {"gates": {}, "history": []})
    if not isinstance(data, dict):
        return {"gates": {}, "history": []}
    return data


def read_pending(key: str) -> dict[str, Any] | None:
    """Read pending.json, clamping agent-supplied timestamps to file mtime."""
    f = _dir_of(key) / "pending.json"
    p = _read_json(f, None)
    if not isinstance(p, dict):
        return None
    try:
        mtime = f.stat().st_mtime
    except OSError:
        mtime = None
    at_ts = _parse_iso_ts(p.get("at"))
    if mtime is not None and (at_ts is None or at_ts > mtime):
        p = {
            **p,
            "at": datetime.datetime.fromtimestamp(mtime, tz=datetime.UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
        }
    return p


def gate_state(key: str, gate: str) -> dict[str, Any]:
    pending = read_pending(key)
    approvals = read_approvals(key)
    gates_map = approvals.get("gates") if isinstance(approvals.get("gates"), dict) else {}
    last = gates_map.get(gate)
    waiting = bool(pending and pending.get("type") == "gate" and pending.get("gate") == gate)
    last_ts = _parse_iso_ts(last.get("at")) if isinstance(last, dict) else None
    pend_ts = _parse_iso_ts(pending.get("at")) if isinstance(pending, dict) else 0.0
    decided_since = bool(
        waiting and last_ts is not None and pend_ts is not None and last_ts >= pend_ts
    )
    return {
        "gate": gate,
        "label": GATES.get(gate, {}).get("label"),
        "waiting": waiting and not decided_since,
        "pendingAt": pending.get("at") if waiting and pending else None,
        "decision": last,
        "decidedSinceWaiting": decided_since,
    }


def decide(
    key: str,
    gate: str,
    decision: str,
    seen: dict[str, Any] | None,
    by: str | None,
    note: str | None = None,
) -> dict[str, Any]:
    """Record a human gate decision (approve | changes | stop) after optimistic version checks."""
    if gate not in GATES:
        raise http_error(400, "gate must be ticket or plan")
    if decision not in ("approve", "changes", "stop"):
        raise http_error(400, "decision must be approve, changes or stop")
    if not by:
        raise http_error(503, "cannot read your GitHub login (gh api user); is gh logged in?")

    docs = [d for d in doc_list(key) if d["gate"] == gate]
    if not docs:
        raise http_error(409, "there is nothing to review for this gate yet")

    seen_map = seen if isinstance(seen, dict) else {}
    vers: dict[str, int] = {}
    hashes: dict[str, str] = {}
    open_comments: list[dict[str, str]] = []

    for d in docs:
        ver_list = versions(key, d["doc"])
        latest = ver_list[-1]
        try:
            seen_v = int(seen_map.get(d["doc"], -1))
        except (TypeError, ValueError):
            seen_v = -1
        if seen_v != latest["v"]:
            raise http_error(
                409,
                f"{d['label']} changed to v{latest['v']} while you were reviewing; reload before deciding",
            )
        vers[d["doc"]] = latest["v"]
        hashes[d["doc"]] = latest["hash"]
        for c in _with_replies(key, d["doc"], _read_comments(key, d["doc"])):
            if c["status"] == "open":
                open_comments.append({"doc": d["doc"], "id": c["id"]})

    if decision == "changes" and not open_comments:
        raise http_error(400, "add at least one comment before requesting changes")

    entry: dict[str, Any] = {
        "gate": gate,
        "decision": decision,
        "at": _iso_now(),
        "by": by,
        "versions": vers,
        "hashes": hashes,
        "comments": open_comments if decision == "changes" else [],
        "openComments": len(open_comments),
        "note": (str(note or "")[:2000]) or None,
    }

    approvals = read_approvals(key)
    gates_map = dict(approvals.get("gates") or {})
    gates_map[gate] = entry
    history = list(approvals.get("history") or [])
    history.append(entry)
    approvals["gates"] = gates_map
    approvals["history"] = history[-200:]
    _write_json(_approvals_file(key), approvals)

    what = {
        "approve": "approved",
        "changes": f"changes requested ({len(open_comments)} comment{'' if len(open_comments) == 1 else 's'})",
        "stop": "stopped",
    }[decision]
    ts_short = re.sub(r"\.\d+Z$", "Z", entry["at"])
    ver_summary = ", ".join(f"{doc_name} v{ver}" for doc_name, ver in vers.items())
    line = (
        f"{ts_short} {APP_NAME}: {GATES[gate]['label']} ({GATES[gate]['name']}) "
        f"{what} by {by}; {ver_summary}\n"
    )
    with (_dir_of(key) / "log.md").open("a", encoding="utf-8") as f:
        f.write(line)
    return entry


def gate_check(key: str, gate: str) -> dict[str, Any]:
    """Read-only gate status check matching skills/slipway/scripts/gate-check.sh."""
    if not is_valid_key(key):
        return {"status": "error", "reason": "bad key"}
    if gate not in GATES:
        return {"status": "error", "reason": "gate must be ticket or plan"}

    d = _dir_of(key)
    pending_raw = read_pending(key)
    pending = (
        pending_raw
        if pending_raw and pending_raw.get("type") == "gate" and pending_raw.get("gate") == gate
        else None
    )
    approvals = read_approvals(key)
    decision = (approvals.get("gates") or {}).get(gate)

    if pending and isinstance(decision, dict):
        d_ts = _parse_iso_ts(decision.get("at"))
        p_ts = _parse_iso_ts(pending.get("at")) or 0.0
        if d_ts is None or d_ts < p_ts:
            decision = None

    if not isinstance(decision, dict):
        return {"status": "waiting" if pending else "none"}

    kind = decision.get("decision")
    if kind == "approve":
        hashes = decision.get("hashes") or {}
        for doc_name, expected in hashes.items():
            doc_path = d / f"{doc_name}.md"
            try:
                actual = _sha256_hex(doc_path.read_bytes())
            except OSError:
                actual = ""
            if actual != expected:
                return {"status": "stale", "reason": f"{doc_name}.md changed after it was approved"}
        return {
            "status": "approved",
            "by": decision.get("by"),
            "at": decision.get("at"),
            "versions": decision.get("versions") or {},
        }

    if kind == "changes":
        comments_out: list[dict[str, Any]] = []
        refs = decision.get("comments") or []
        docs_seen = list(dict.fromkeys(r["doc"] for r in refs if isinstance(r, dict) and "doc" in r))
        for doc_name in docs_seen:
            wanted_ids = {r["id"] for r in refs if isinstance(r, dict) and r.get("doc") == doc_name}
            for c in _read_comments(key, doc_name):
                if c.get("id") in wanted_ids:
                    images = [
                        str(d / "review" / "attachments" / att)
                        for att in (c.get("attachments") or [])
                    ]
                    comments_out.append(
                        {
                            "doc": doc_name,
                            "id": c.get("id"),
                            "kind": c.get("kind"),
                            "quote": c.get("quote"),
                            "text": c.get("text"),
                            "images": images,
                        }
                    )
        return {
            "status": "changes",
            "by": decision.get("by"),
            "at": decision.get("at"),
            "comments": comments_out,
        }

    if kind == "stop":
        return {"status": "stopped", "by": decision.get("by"), "at": decision.get("at")}

    return {"status": "error", "reason": "unknown decision"}


# ---- Line & word LCS diff for document versions ----


def _lcs(a: list[str], b: list[str]) -> list[tuple[str, str]]:
    n, m = len(a), len(b)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        row = dp[i]
        next_row = dp[i + 1]
        ai = a[i]
        for j in range(m - 1, -1, -1):
            if ai == b[j]:
                row[j] = next_row[j + 1] + 1
            else:
                row[j] = max(next_row[j], row[j + 1])

    ops: list[tuple[str, str]] = []
    i = j = 0
    while i < n and j < m:
        if a[i] == b[j]:
            ops.append(("eq", a[i]))
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            ops.append(("del", a[i]))
            i += 1
        else:
            ops.append(("add", b[j]))
            j += 1
    while i < n:
        ops.append(("del", a[i]))
        i += 1
    while j < m:
        ops.append(("add", b[j]))
        j += 1
    return ops


def diff_text(a_text: str, b_text: str) -> list[dict[str, Any]]:
    """Compute line-by-line LCS diff with intra-line word highlights."""
    a = _HTML_COMMENT_RE.sub("", a_text).split("\n")
    b = _HTML_COMMENT_RE.sub("", b_text).split("\n")
    if len(a) * len(b) > 4_000_000:
        return [{"op": "del", "text": a_text}, {"op": "add", "text": b_text}]
    ops: list[dict[str, Any]] = [{"op": op, "text": txt} for op, txt in _lcs(a, b)]
    k = 0
    while k < len(ops) - 1:
        cur, nxt = ops[k], ops[k + 1]
        if (
            cur["op"] == "del"
            and nxt["op"] == "add"
            and cur["text"].strip()
            and nxt["text"].strip()
        ):
            wa = re.split(r"(\s+)", cur["text"])
            wb = re.split(r"(\s+)", nxt["text"])
            if len(wa) * len(wb) < 250_000:
                w_ops = _lcs(wa, wb)
                cur["words"] = [[o == "del", t] for o, t in w_ops if o != "add"]
                nxt["words"] = [[o == "add", t] for o, t in w_ops if o != "del"]
            k += 2
            continue
        k += 1
    return ops


def review_summary(key: str) -> dict[str, Any]:
    """Summarize open review comments and gate statuses for a ticket."""
    docs = doc_list(key)
    open_counts: dict[str, int] = {}
    for d in docs:
        open_counts[d["doc"]] = sum(
            1 for c in _with_replies(key, d["doc"], _read_comments(key, d["doc"])) if c["status"] == "open"
        )
    return {
        "docs": docs,
        "open": open_counts,
        "gates": {
            "ticket": gate_state(key, "ticket"),
            "plan": gate_state(key, "plan"),
        },
    }


# Aliases matching legacy JS exports
imageKind = image_kind
saveImage = save_image
imageFile = image_file
docList = doc_list
getDoc = get_doc
addComment = add_comment
editComment = edit_comment
readApprovals = read_approvals
readPending = read_pending
gateState = gate_state
diff = diff_text
reviewSummary = review_summary

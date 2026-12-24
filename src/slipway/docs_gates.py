"""Human gate approval state, decision recording, and read-only gate checks."""

from __future__ import annotations

import datetime
import re
from pathlib import Path
from typing import Any

from slipway import APP_NAME
from slipway.docs_comments import (
    _iso_now,
    _read_comments,
    _read_json,
    _with_replies,
)
from slipway.docs_images import _dir_of, _sha256_hex, http_error
from slipway.keys import is_valid_key
from slipway.state_atomic import update_json

GATES: dict[str, dict[str, str]] = {
    "ticket": {"label": "Gate 1", "name": "intent"},
    "plan": {"label": "Gate 2", "name": "plan"},
}


def _parse_iso_ts(ts: Any) -> float | None:
    if not isinstance(ts, str) or not ts:
        return None
    try:
        return datetime.datetime.fromisoformat(ts).timestamp()
    except ValueError:
        return None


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
    from slipway.docs import doc_list, versions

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

    def _save_approval(cur: Any) -> dict[str, Any]:
        base = dict(cur) if isinstance(cur, dict) else {"gates": {}, "history": []}
        gates_map = dict(base.get("gates") or {})
        gates_map[gate] = entry
        history = list(base.get("history") or [])
        history.append(entry)
        base["gates"] = gates_map
        base["history"] = history[-200:]
        return base

    update_json(_approvals_file(key), _save_approval)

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
        from slipway.docs import DOC_RE, doc_list

        hashes = decision.get("hashes") or {}
        if not isinstance(hashes, dict) or not hashes:
            return {"status": "stale", "reason": "approval has no document hashes"}
        current_docs = {item["doc"] for item in doc_list(key) if item["gate"] == gate}
        if set(hashes.keys()) != current_docs:
            return {"status": "stale", "reason": "gate documents changed after approval"}
        d_real = d.resolve()
        for doc_name, expected in hashes.items():
            if not isinstance(doc_name, str) or not DOC_RE.fullmatch(doc_name):
                return {"status": "stale", "reason": f"invalid document name: {doc_name}"}
            doc_path = d / f"{doc_name}.md"
            try:
                if doc_path.is_symlink() or not doc_path.resolve().is_relative_to(d_real):
                    actual = ""
                else:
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

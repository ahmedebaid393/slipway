"""State initialization and record ingestion for Claude Code JSONL transcripts."""

from __future__ import annotations

import datetime
import re
from typing import Any

from slipway.keys import extract_keys
from slipway.transcript_describe import _trunc, describe

_SLASH_SKILL_RE = re.compile(r"^/(slipway|intent|spec|plan-intent|review-intent)")
_SKILL_NAME_RE = re.compile(r"^(slipway|intent|spec|plan-intent|review-intent)")
_CMD_TAG_RE = re.compile(
    r"<command-name>/?([\w:-]+)</command-name>(?:[\s\S]*?<command-args>([^<]*)</command-args>)?"
)
_META_TAG_RE = re.compile(r"^<(local-command|command-|system-reminder)")
_INTERRUPTED_RE = re.compile(r"^\[Request interrupted")


def _parse_ts_ms(ts: Any) -> int:
    if not isinstance(ts, str) or not ts:
        return 0
    try:
        dt = datetime.datetime.fromisoformat(ts)
        return int(dt.timestamp() * 1000)
    except ValueError:
        return 0


def _new_state(path_str: str) -> dict[str, Any]:
    return {
        "path": path_str,
        "firstTs": None,
        "lastTs": None,
        "mtimeMs": 0.0,
        "cwd": None,
        "sessionId": None,
        "model": None,
        "title": None,
        "prompt": None,
        "events": [],
        "toolIndex": {},
        "seenMsg": set(),
        "todos": None,
        "keys": set(),
        "mentions": set(),
        "busy": False,
        "counts": {"tools": 0, "errors": 0, "turns": 0},
        "tokens": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
        "lastSay": None,
        "activity": [],
        "usage": [],
    }


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if item.get("text") is not None:
                    parts.append(str(item["text"]))
                elif item.get("type") == "image":
                    parts.append("[image]")
        return "\n".join(parts)
    return ""


def _push(t: dict[str, Any], ev: dict[str, Any]) -> dict[str, Any]:
    t["events"].append(ev)
    return ev


def _ingest(t: dict[str, Any], e: dict[str, Any]) -> None:
    ts = e.get("timestamp") or None
    if ts:
        if t["firstTs"] is None:
            t["firstTs"] = ts
        t["lastTs"] = ts
        ms = _parse_ts_ms(ts)
        sec = (ms // 1000) * 1000 if ms > 0 else 0
        if sec and (not t["activity"] or t["activity"][-1] != sec):
            t["activity"].append(sec)

    if e.get("cwd") and not t["cwd"]:
        t["cwd"] = e["cwd"]
    if e.get("sessionId") and not t["sessionId"]:
        t["sessionId"] = e["sessionId"]

    rec_type = e.get("type")
    if rec_type == "ai-title":
        if e.get("aiTitle"):
            t["title"] = e["aiTitle"]
        return

    if rec_type == "queue-operation":
        content = e.get("content")
        if e.get("operation") == "enqueue" and isinstance(content, str) and t["prompt"] is None:
            t["prompt"] = _trunc(content, 20000)
            if _SLASH_SKILL_RE.match(content.strip()):
                for k in extract_keys(content[:300]):
                    t["keys"].add(k)
            _push(t, {"kind": "prompt", "ts": ts, "text": _trunc(content, 6000)})
        return

    if rec_type == "user":
        if not e.get("isMeta"):
            t["busy"] = True
        _ingest_user(t, e, ts)
        return

    if rec_type == "assistant":
        _ingest_assistant(t, e, ts)
        return

    if rec_type == "system":
        content = e.get("content")
        if isinstance(content, str) and content.strip():
            _push(t, {"kind": "system", "ts": ts, "text": _trunc(content, 2000)})


def _ingest_user(t: dict[str, Any], e: dict[str, Any], ts: str | None) -> None:
    msg = e.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    is_meta = bool(e.get("isMeta"))
    if isinstance(content, str):
        _user_text(t, content, ts, is_meta)
        return
    if not isinstance(content, list):
        return
    for item in content:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "tool_result":
            ev = t["toolIndex"].get(item.get("tool_use_id"))
            result = {
                "isError": bool(item.get("is_error")),
                "text": _trunc(_text_of(item.get("content")), 4000),
            }
            if result["isError"]:
                t["counts"]["errors"] += 1
            if ev is not None:
                ev["result"] = result
        elif item.get("type") == "text":
            _user_text(t, item.get("text"), ts, is_meta)


def _user_text(t: dict[str, Any], text: Any, ts: str | None, is_meta: bool) -> None:
    if not text or not isinstance(text, str) or is_meta:
        return

    cmd_match = _CMD_TAG_RE.search(text)
    if cmd_match:
        cmd_name = cmd_match.group(1)
        cmd_args = cmd_match.group(2) or ""
        line = f"/{cmd_name} {cmd_args}".strip()
        if _SKILL_NAME_RE.match(cmd_name):
            target_set = t["keys"] if t["prompt"] is None else t["mentions"]
            for k in extract_keys(cmd_args):
                target_set.add(k)
        if t["prompt"] is None or t["prompt"] == line:
            t["prompt"] = line
            if t["events"] and t["events"][-1].get("text") == line:
                return
        _push(t, {"kind": "prompt", "ts": ts, "text": line})
        return

    stripped = text.strip()
    if stripped.startswith("<task-notification>"):
        status_m = re.search(r"<status>([\s\S]*?)</status>", text)
        summary_m = re.search(r"<summary>([\s\S]*?)</summary>", text)
        status = status_m.group(1).strip() if status_m else "update"
        summary = summary_m.group(1).strip() if summary_m else ""
        suffix = f": {summary}" if summary else ""
        _push(t, {"kind": "system", "ts": ts, "text": f"Background task {status}{suffix}"})
        return

    if _META_TAG_RE.match(stripped):
        return

    if _INTERRUPTED_RE.match(stripped):
        t["busy"] = False

    if t["prompt"] is None:
        t["prompt"] = _trunc(text, 20000)
        target_set = t["keys"] if _SLASH_SKILL_RE.match(stripped) else t["mentions"]
        for k in extract_keys(text[:2000]):
            target_set.add(k)

    _push(t, {"kind": "prompt", "ts": ts, "text": _trunc(text, 6000)})


def _ingest_assistant(t: dict[str, Any], e: dict[str, Any], ts: str | None) -> None:
    m = e.get("message")
    if not isinstance(m, dict):
        return
    model = m.get("model")
    if model and model != "<synthetic>":
        t["model"] = model

    msg_id = m.get("id")
    if msg_id and msg_id not in t["seenMsg"]:
        t["seenMsg"].add(msg_id)
        t["counts"]["turns"] += 1
        u = m.get("usage") if isinstance(m.get("usage"), dict) else {}
        inp = int(u.get("input_tokens") or 0)
        out = int(u.get("output_tokens") or 0)
        cache_r = int(u.get("cache_read_input_tokens") or 0)
        cache_w = int(u.get("cache_creation_input_tokens") or 0)
        t["tokens"]["input"] += inp
        t["tokens"]["output"] += out
        t["tokens"]["cacheRead"] += cache_r
        t["tokens"]["cacheWrite"] += cache_w
        if model and model != "<synthetic>":
            t["usage"].append(
                {
                    "ms": _parse_ts_ms(ts),
                    "model": model,
                    "input": inp,
                    "output": out,
                    "cacheRead": cache_r,
                    "cacheWrite": cache_w,
                }
            )

    content = m.get("content")
    if not isinstance(content, list):
        return
    if content:
        t["busy"] = any(isinstance(c, dict) and c.get("type") == "tool_use" for c in content)

    for c in content:
        if not isinstance(c, dict):
            continue
        ctype = c.get("type")
        if ctype == "text":
            txt = c.get("text")
            if isinstance(txt, str) and txt.strip():
                t["lastSay"] = _trunc(txt, 400)
                _push(t, {"kind": "say", "ts": ts, "text": _trunc(txt, 8000)})
        elif ctype == "tool_use":
            t["counts"]["tools"] += 1
            name = str(c.get("name") or "")
            tool_input = c.get("input") if isinstance(c.get("input"), dict) else {}
            desc = describe(name, tool_input, t["cwd"])
            if name == "TodoWrite" and isinstance(tool_input.get("todos"), list):
                t["todos"] = [
                    {"text": x.get("content"), "status": x.get("status")}
                    for x in tool_input["todos"]
                    if isinstance(x, dict)
                ]
            if name == "Skill" and _SKILL_NAME_RE.match(str(tool_input.get("skill") or "")):
                for k in extract_keys(str(tool_input.get("args") or "")):
                    t["mentions"].add(k)
            ev = _push(
                t,
                {
                    "kind": "tool",
                    "ts": ts,
                    "id": c.get("id"),
                    "name": name,
                    "verb": desc["verb"],
                    "summary": desc["summary"],
                    "detail": desc["detail"],
                    "result": None,
                },
            )
            if c.get("id"):
                t["toolIndex"][c["id"]] = ev

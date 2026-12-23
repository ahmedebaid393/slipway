"""Incremental, read-only reader for Claude Code (.jsonl) and Cursor (.ndjson) transcripts.

Each call reads only bytes appended since the previous call and translates raw records into
plain-language timeline events, token usage rows, and active timestamps.
"""

from __future__ import annotations

import codecs
import datetime
import json
import re
from pathlib import Path
from typing import Any

from slipway.config import home_dir
from slipway.keys import extract_keys

MAX_EVENTS = 3000
_cache: dict[str, dict[str, Any]] = {}

_SLASH_SKILL_RE = re.compile(r"^/(slipway|intent|spec|plan-intent|review-intent)")
_SKILL_NAME_RE = re.compile(r"^(slipway|intent|spec|plan-intent|review-intent)")
_CMD_TAG_RE = re.compile(
    r"<command-name>/?([\w:-]+)</command-name>(?:[\s\S]*?<command-args>([^<]*)</command-args>)?"
)
_META_TAG_RE = re.compile(r"^<(local-command|command-|system-reminder)")
_INTERRUPTED_RE = re.compile(r"^\[Request interrupted")

CURSOR_TOOLS: dict[str, str] = {
    "shellToolCall": "Bash",
    "readToolCall": "Read",
    "editToolCall": "Edit",
    "writeToolCall": "Write",
    "deleteToolCall": "Write",
    "grepToolCall": "Grep",
    "globToolCall": "Glob",
    "askQuestionToolCall": "AskUserQuestion",
    "taskToolCall": "Task",
}


def clear_cache() -> None:
    """Reset the in-memory incremental transcript cache (primarily for tests)."""
    _cache.clear()


def _trunc(value: Any, limit: int) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        if len(value) > limit:
            return f"{value[:limit]}\n… ({len(value) - limit} more characters)"
        return value
    s = str(value)
    return s[:limit]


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


def read_transcript(file_path: str | Path) -> dict[str, Any] | None:
    """Incrementally read and parse a Claude JSONL or Cursor NDJSON transcript file."""
    p = Path(file_path)
    path_str = str(p)
    try:
        st = p.stat()
    except OSError:
        return None

    entry = _cache.get(path_str)
    if entry is None or st.st_size < entry["offset"]:
        entry = {
            "offset": 0,
            "decoder": codecs.getincrementaldecoder("utf-8")(errors="replace"),
            "rest": "",
            "t": _new_state(path_str),
        }
        _cache[path_str] = entry

    if st.st_size > entry["offset"]:
        to_read = st.st_size - entry["offset"]
        with p.open("rb") as f:
            f.seek(entry["offset"])
            chunk = f.read(to_read)
        entry["offset"] += len(chunk)
        text = entry["rest"] + entry["decoder"].decode(chunk, final=False)
        lines = text.split("\n")
        entry["rest"] = lines.pop()
        is_cursor = path_str.endswith(".ndjson")
        t = entry["t"]
        for line in lines:
            if not line:
                continue
            try:
                raw = json.loads(line)
            except ValueError:
                continue
            if not isinstance(raw, dict):
                continue
            try:
                records = _from_cursor(t, raw) if is_cursor else [raw]
                for rec in records:
                    _ingest(t, rec)
            except (KeyError, TypeError, ValueError, AttributeError):
                # One malformed record never breaks the transcript view
                continue
        if len(t["events"]) > MAX_EVENTS:
            del t["events"][: len(t["events"]) - MAX_EVENTS]

    entry["t"]["mtimeMs"] = st.st_mtime * 1000.0
    return entry["t"]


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


def _cursor_tool(kind: str, args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    name = CURSOR_TOOLS.get(kind)
    if name == "Bash":
        return name, {"command": args.get("command")}
    if name == "Read":
        return name, {"file_path": args.get("path")}
    if name in ("Edit", "Write"):
        return "Write", {
            "file_path": args.get("path"),
            "content": args.get("fileText") if args.get("fileText") is not None else args.get("content", ""),
        }
    if name == "Grep":
        return name, {
            "pattern": args.get("pattern"),
            "path": args.get("path"),
            "glob": args.get("glob"),
        }
    if name == "Glob":
        return name, {
            "pattern": args.get("globPattern") or args.get("pattern"),
            "path": args.get("targetDirectory") or args.get("path"),
        }
    if name == "AskUserQuestion":
        qs = args.get("questions") if isinstance(args.get("questions"), list) else []
        return name, {"questions": [{"question": q.get("prompt")} for q in qs if isinstance(q, dict)]}
    if name == "Task":
        return name, {
            "description": args.get("description"),
            "prompt": args.get("prompt"),
            "subagent_type": args.get("subagentType"),
        }
    if kind == "mcpToolCall" and args.get("name"):
        parts = str(args["name"]).split("-")
        server = parts[0]
        tool = "-".join(parts[1:])
        return f"mcp__{server}__{tool}", args.get("args") if isinstance(args.get("args"), dict) else {}
    return re.sub(r"ToolCall$", "", kind), args


def _cursor_result(res: dict[str, Any]) -> dict[str, Any]:
    rejected = res.get("rejected")
    if isinstance(rejected, dict):
        reason = rejected.get("reason")
        return {"isError": True, "text": f"refused{f': {reason}' if reason else ' (not allowed)'}"}
    success = res.get("success")
    if isinstance(success, dict):
        exit_code = success.get("exitCode")
        is_err = isinstance(exit_code, (int, float)) and exit_code > 0
        out = "\n".join(x for x in (success.get("stdout"), success.get("stderr")) if x)
        if not out and success.get("content") is not None:
            out = json.dumps(success["content"])
        return {"isError": is_err, "text": out}
    return {"isError": True, "text": json.dumps(res)}


def _from_cursor(t: dict[str, Any], m: dict[str, Any]) -> list[dict[str, Any]]:
    ts = m.get("timestamp")
    if not ts and m.get("timestamp_ms"):
        try:
            ts = (
                datetime.datetime.fromtimestamp(float(m["timestamp_ms"]) / 1000.0, tz=datetime.UTC)
                .isoformat(timespec="milliseconds")
                .replace("+00:00", "Z")
            )
        except (TypeError, ValueError, OSError):
            ts = None

    base = {"timestamp": ts, "sessionId": m.get("session_id")}
    mtype = m.get("type")
    if mtype == "system" and m.get("subtype") == "init":
        if m.get("model"):
            t["model"] = m["model"]
        return [{**base, "cwd": m.get("cwd")}]
    if mtype in ("user", "assistant"):
        return [{**base, "type": mtype, "message": m.get("message")}]
    if mtype == "result":
        t["busy"] = False
        return [base]
    if mtype != "tool_call":
        return [base] if ts else []

    tool_call = m.get("tool_call")
    if not isinstance(tool_call, dict) or not tool_call:
        return []
    kind, body = next(iter(tool_call.items()))
    if not isinstance(body, dict):
        return []

    if m.get("subtype") == "started":
        args = body.get("args") if isinstance(body.get("args"), dict) else {}
        name, inp = _cursor_tool(kind, args)
        return [
            {
                **base,
                "type": "assistant",
                "message": {"content": [{"type": "tool_use", "id": m.get("call_id"), "name": name, "input": inp}]},
            }
        ]
    r = _cursor_result(body.get("result") if isinstance(body.get("result"), dict) else {})
    return [
        {
            **base,
            "type": "user",
            "isMeta": True,
            "message": {
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": m.get("call_id"),
                        "is_error": r["isError"],
                        "content": r["text"],
                    }
                ]
            },
        }
    ]


def _rel(p: Any, cwd: str | None) -> str:
    if not p:
        return ""
    s = str(p)
    if cwd and s.startswith(f"{cwd}/"):
        return s[len(cwd) + 1 :]
    home_str = str(home_dir())
    if home_str and s.startswith(home_str):
        return f"~{s[len(home_str):]}"
    return s


def _edit_diff(old_s: Any, new_s: Any) -> str:
    minus = [f"- {line}" for line in str(old_s or "").split("\n")]
    plus = [f"+ {line}" for line in str(new_s or "").split("\n")]
    return _trunc("\n".join(minus + plus), 4000)


def describe(name: str, tool_input: dict[str, Any] | None, cwd: str | None = None) -> dict[str, str]:
    """Turn a raw tool invocation into a plain-language verb, one-line summary, and detail block."""
    i = tool_input or {}

    def one(val: Any) -> str:
        return str(val if val is not None else "").split("\n", 1)[0][:200]

    if name == "Bash":
        return {"verb": "Ran", "summary": str(i.get("description") or one(i.get("command"))), "detail": _trunc(i.get("command"), 4000)}
    if name == "Read":
        return {"verb": "Read", "summary": _rel(i.get("file_path"), cwd), "detail": ""}
    if name == "Edit":
        return {"verb": "Edited", "summary": _rel(i.get("file_path"), cwd), "detail": _edit_diff(i.get("old_string"), i.get("new_string"))}
    if name == "MultiEdit":
        edits = i.get("edits") if isinstance(i.get("edits"), list) else []
        detail = "\n\n".join(
            _edit_diff(x.get("old_string"), x.get("new_string")) for x in edits if isinstance(x, dict)
        )
        return {"verb": "Edited", "summary": f"{_rel(i.get('file_path'), cwd)} ({len(edits)} changes)", "detail": detail}
    if name == "Write":
        content = str(i.get("content") or "")
        line_count = len(content.split("\n"))
        return {"verb": "Wrote", "summary": f"{_rel(i.get('file_path'), cwd)} ({line_count} lines)", "detail": _trunc(content, 4000)}
    if name == "NotebookEdit":
        return {"verb": "Edited", "summary": _rel(i.get("notebook_path"), cwd), "detail": _trunc(i.get("new_source"), 2000)}
    if name == "Grep":
        in_part = f" in {_rel(i.get('path'), cwd)}" if i.get("path") else ""
        glob_part = f" ({i.get('glob')})" if i.get("glob") else ""
        return {"verb": "Searched", "summary": f'for "{i.get("pattern")}"{in_part}{glob_part}', "detail": ""}
    if name == "Glob":
        in_part = f" in {_rel(i.get('path'), cwd)}" if i.get("path") else ""
        return {"verb": "Listed", "summary": f"files matching {i.get('pattern')}{in_part}", "detail": ""}
    if name == "TodoWrite":
        todos = [x for x in (i.get("todos") or []) if isinstance(x, dict)]
        done = sum(1 for x in todos if x.get("status") == "completed")
        now_item = next((x for x in todos if x.get("status") == "in_progress"), None)
        now_suffix = f" · now: {now_item.get('activeForm') or now_item.get('content')}" if now_item else ""
        detail = "\n".join(
            f"{'✓' if x.get('status') == 'completed' else '▸' if x.get('status') == 'in_progress' else '·'} {x.get('content')}"
            for x in todos
        )
        return {"verb": "Planned", "summary": f"checklist {done}/{len(todos)} done{now_suffix}", "detail": detail}
    if name in ("Agent", "Task"):
        return {
            "verb": "Delegated",
            "summary": f"{i.get('subagent_type') or 'subagent'}: {i.get('description') or ''}",
            "detail": _trunc(i.get("prompt"), 3000),
        }
    if name == "Skill":
        args = f" {i['args']}" if i.get("args") else ""
        return {"verb": "Skill", "summary": f"/{i.get('skill')}{args}", "detail": ""}
    if name == "WebFetch":
        return {"verb": "Fetched", "summary": str(i.get("url") or ""), "detail": str(i.get("prompt") or "")}
    if name == "WebSearch":
        return {"verb": "Searched", "summary": f'the web for "{i.get("query")}"', "detail": ""}
    if name == "AskUserQuestion":
        qs = [q for q in (i.get("questions") or []) if isinstance(q, dict)]
        return {
            "verb": "Asked",
            "summary": " · ".join(str(q.get("question") or "") for q in qs),
            "detail": json.dumps(qs, indent=2),
        }
    if name.startswith("mcp__atlassian__"):
        target = i.get("issueIdOrKey") or i.get("name") or i.get("jql") or ""
        return {"verb": "Jira", "summary": f"{name[16:]} {target}".strip(), "detail": _trunc(json.dumps(i, indent=2), 3000)}
    if name.startswith("mcp__"):
        return {"verb": "Tool", "summary": name[5:].replace("__", " · "), "detail": _trunc(json.dumps(i, indent=2), 3000)}
    return {"verb": "Tool", "summary": name, "detail": _trunc(json.dumps(i, indent=2), 3000)}


# Alias matching legacy JS export
readTranscript = read_transcript

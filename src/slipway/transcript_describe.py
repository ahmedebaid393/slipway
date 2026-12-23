"""Plain-language tool descriptions and Cursor NDJSON record translation."""

from __future__ import annotations

import datetime
import json
import re
from typing import Any

from slipway.config import home_dir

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


def _trunc(value: Any, limit: int) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        if len(value) > limit:
            return f"{value[:limit]}\n… ({len(value) - limit} more characters)"
        return value
    return str(value)[:limit]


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
        return name, {"pattern": args.get("pattern"), "path": args.get("path"), "glob": args.get("glob")}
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
        return f"mcp__{parts[0]}__{'-'.join(parts[1:])}", args.get("args") if isinstance(args.get("args"), dict) else {}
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

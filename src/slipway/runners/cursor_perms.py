"""Permission rule translation and event normalization for Cursor CLI runs."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from slipway.config import home_dir, repo_root, slipway_dir

_ALLOWED_TOOLS_RE = re.compile(r"^allowed-tools:\s*(.+)$", re.MULTILINE)
_BASH_TOOL_RE = re.compile(r"^Bash\((.+)\)$")


def workspace() -> Path:
    """Return the isolated coordinator workspace for Cursor runs (`~/.slipway/coordinator`)."""
    return slipway_dir() / "coordinator"


def always_file() -> Path:
    """Return path to `~/.slipway/coordinator/allow-always.json`."""
    return workspace() / "allow-always.json"


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def skill_permissions(skills_dir: Path | None = None) -> list[str]:
    """Translate `allowed-tools:` lines in `skills/*/SKILL.md` into Cursor permission entries.

    Read, Grep, and Glob require no explicit Cursor permission; Write is scoped to `~/.slipway/**`.
    """
    base_dir = skills_dir or (repo_root() / "skills")
    home_str = str(home_dir())
    out: set[str] = {f"Write({slipway_dir()}/**)"}
    default_slipway = f"{home_str}/.slipway"
    if str(slipway_dir()) != default_slipway:
        out.add(f"Write({default_slipway}/**)")

    if not base_dir.is_dir():
        return sorted(out)

    for entry in sorted(base_dir.iterdir()):
        if not entry.is_dir():
            continue
        skill_md = entry / "SKILL.md"
        try:
            text = skill_md.read_text(encoding="utf-8")
        except OSError:
            continue
        match = _ALLOWED_TOOLS_RE.search(text)
        if not match:
            continue
        for raw_tool in re.split(r",\s*", match.group(1).strip()):
            tool = raw_tool.strip()
            if not tool:
                continue
            bash_match = _BASH_TOOL_RE.fullmatch(tool)
            if bash_match:
                parts = bash_match.group(1).split(" ")
                cmd_base = parts[0]
                args = " ".join(parts[1:]).strip()
                bases = (
                    [cmd_base, str(Path(home_str) / cmd_base[2:])]
                    if cmd_base.startswith("~/")
                    else [cmd_base]
                )
                for b in bases:
                    if not args or args == "*":
                        out.add(f"Shell({b})")
                    else:
                        out.add(f"Shell({b}:{args})")
            elif tool.startswith("mcp__"):
                segments = tool.split("__")
                if len(segments) >= 3:
                    _, server, name = segments[0], segments[1], "__".join(segments[2:])
                    out.add(f"Mcp({server}:{name})")

    return sorted(out)


def always_allowed() -> list[str]:
    """Return persisted Cursor allow-always permission rules."""
    data = _read_json(always_file(), [])
    return [str(x) for x in data] if isinstance(data, list) else []


def allow_always(entries: Iterable[str]) -> list[str]:
    """Persist additional Cursor permission rules in `~/.slipway/coordinator/allow-always.json`."""
    ws = workspace()
    ws.mkdir(parents=True, exist_ok=True)
    merged = list(dict.fromkeys([*always_allowed(), *(str(e) for e in entries if e)]))
    always_file().write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
    return merged


def has_active_cursor_guard_hook(hooks_path: Path | None = None) -> bool:
    """Return True iff the global Cursor ``hooks.json`` has an active ``slipway-guard.py`` hook."""
    target = hooks_path or (home_dir() / ".cursor" / "hooks.json")
    data = _read_json(target, None)
    if not isinstance(data, dict):
        return False
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return False
    entries = hooks.get("preToolUse")
    if not isinstance(entries, list):
        return False
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        cmd = str(entry.get("command") or "")
        if "slipway-guard.py" in cmd and entry.get("failClosed") is not False:
            return True
    return False


def write_permissions(
    once: Iterable[str] = (),
    *,
    skills_dir: Path | None = None,
    ticket_key: str | None = None,
) -> Path:
    """Write ``~/.slipway/coordinator/.cursor/cli.json`` combining skill, always, one-shot, and deny rules."""
    from slipway.config_sandbox import render_sandbox_settings

    cursor_dir = workspace() / ".cursor"
    cursor_dir.mkdir(parents=True, exist_ok=True)
    allow = list(
        dict.fromkeys(
            [
                *skill_permissions(skills_dir=skills_dir),
                *always_allowed(),
                *(str(e) for e in once if e),
            ]
        )
    )
    rendered = render_sandbox_settings(key=ticket_key or "_none")
    perm_deny = list(rendered.get("permissions", {}).get("deny", []))
    cli_json = cursor_dir / "cli.json"
    cli_json.write_text(
        json.dumps({"permissions": {"allow": allow, "deny": perm_deny}}, indent=2) + "\n",
        encoding="utf-8",
    )
    return cli_json


def refused(call: dict[str, Any] | None) -> dict[str, Any] | None:
    """Extract a human-approvable permission request from an unreasoned Cursor tool rejection.

    Rejections carrying an explicit `reason` (such as a `slipway-guard` deny or deny rule)
    are final and return `None`.
    """
    if not isinstance(call, dict) or not call:
        return None
    name, body = next(iter(call.items()))
    if not isinstance(body, dict):
        return None
    result = body.get("result")
    rej = result.get("rejected") if isinstance(result, dict) else None
    if not isinstance(rej, dict) or str(rej.get("reason") or "").strip():
        return None

    args = body.get("args") if isinstance(body.get("args"), dict) else {}
    if name == "shellToolCall":
        parsing = args.get("parsingResult") if isinstance(args.get("parsingResult"), dict) else {}
        cmds = parsing.get("executableCommands")
        permissions: list[str] = []
        if isinstance(cmds, list):
            for c in cmds:
                if not isinstance(c, dict) or not c.get("name"):
                    continue
                cmd_args = " ".join(
                    str(a.get("value", ""))
                    for a in (c.get("args") or [])
                    if isinstance(a, dict)
                ).strip()
                permissions.append(
                    f"Shell({c['name']}:{cmd_args})" if cmd_args else f"Shell({c['name']})"
                )
        what = str(args.get("command") or rej.get("command") or "")
        return {"verb": "Run", "what": what, "permissions": permissions}

    target_file = args.get("path") or args.get("filePath") or args.get("file_path")
    if target_file:
        return {"verb": "Write", "what": str(target_file), "permissions": [f"Write({target_file})"]}
    return None


def translate(msg: dict[str, Any]) -> dict[str, Any] | None:
    """Translate a Cursor `stream-json` event into a conductor-compatible SDK event dict."""
    mtype = msg.get("type")
    if mtype == "system" and msg.get("subtype") == "init":
        return {"type": "system", "subtype": "init", "session_id": msg.get("session_id")}
    if mtype == "result":
        return {
            "type": "result",
            "subtype": msg.get("subtype"),
            "is_error": bool(msg.get("is_error")),
            "result": msg.get("result"),
            "total_cost_usd": None,
        }
    if mtype != "tool_call":
        return None

    tc = msg.get("tool_call") if isinstance(msg.get("tool_call"), dict) else {}
    ask_call = tc.get("askQuestionToolCall")
    ask = ask_call.get("args") if isinstance(ask_call, dict) else None
    if msg.get("subtype") == "started" and isinstance(ask, dict):
        questions = []
        for q in ask.get("questions") or []:
            if not isinstance(q, dict):
                continue
            options = [
                {"label": str(o.get("label") or o.get("id") or ""), "description": ""}
                for o in (q.get("options") or [])
                if isinstance(o, dict)
            ]
            questions.append(
                {
                    "question": str(q.get("prompt") or ""),
                    "header": str(ask.get("title") or ""),
                    "multiSelect": bool(q.get("allowMultiple")),
                    "options": options,
                }
            )
        return {"type": "ask", "questions": questions}

    if msg.get("subtype") == "completed":
        r = refused(tc)
        if r is not None:
            return {"type": "blocked", **r}

    return None

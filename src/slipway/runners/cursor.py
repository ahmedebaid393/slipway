"""Async Cursor CLI subprocess adapter (`agent -p --output-format stream-json`).

Translates `skills/*/SKILL.md` `allowed-tools` into `~/.slipway/coordinator/.cursor/cli.json`,
stamps NDJSON transcripts into `~/.slipway/<KEY>/transcripts/cursor-<session>.ndjson`,
emits `ask` / `blocked` cards, and supports `--resume`.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import json
import os
import re
from collections.abc import AsyncIterator, Iterable
from pathlib import Path
from typing import Any

from slipway.config import get_config, home_dir, raw_config, repo_root, slipway_dir

_ALLOWED_TOOLS_RE = re.compile(r"^allowed-tools:\s*(.+)$", re.MULTILINE)
_BASH_TOOL_RE = re.compile(r"^Bash\((.+)\)$")
_SESSION_SAFE_RE = re.compile(r"[^\w-]")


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


def _utc_iso() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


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


def write_permissions(
    once: Iterable[str] = (),
    *,
    skills_dir: Path | None = None,
) -> Path:
    """Write `~/.slipway/coordinator/.cursor/cli.json` combining skill, always, and one-shot rules."""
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
    cli_json = cursor_dir / "cli.json"
    cli_json.write_text(
        json.dumps({"permissions": {"allow": allow, "deny": []}}, indent=2) + "\n",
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
                permissions.append(f"Shell({c['name']}:{cmd_args})" if cmd_args else f"Shell({c['name']})")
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


async def run_cursor(
    *,
    key: str,
    prompt: str,
    model: str,
    env: dict[str, str] | None = None,
    cancel_event: asyncio.Event | None = None,
    resume: str | None = None,
    once: Iterable[str] = (),
    auto_approve: bool = False,
    bin_path: str = "agent",
    timeout_seconds: float | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Run `agent -p` in `~/.slipway/coordinator`, streaming translated SDK-shaped events.

    Stamps every raw NDJSON event with `timestamp` into `~/.slipway/<KEY>/transcripts/cursor-<session>.ndjson`.
    Stops the subprocess immediately upon emitting `ask` or `blocked` so the conductor can resume later.
    """
    ws = workspace()
    ws.mkdir(parents=True, exist_ok=True)
    write_permissions(once)

    raw_cfg = raw_config()
    sc = get_config()
    dirs = [
        str(slipway_dir()),
        *(str(r["path"]) for r in sc.get("repos", []) if r.get("path")),
        str(sc.get("worktrees") or ""),
    ]
    existing_dirs = [d for d in dirs if d and Path(d).exists()]

    argv = [
        bin_path,
        "-p",
        prompt,
        "--model",
        model,
        "--output-format",
        "stream-json",
        "--trust",
        "--approve-mcps",
    ]
    if auto_approve:
        argv.append("--force")
    argv.extend(["--sandbox", "disabled", "--workspace", str(ws)])
    for d in existing_dirs:
        argv.extend(["--add-dir", d])
    if resume:
        argv.extend(["--resume", resume])

    limits = raw_cfg.get("limits") if isinstance(raw_cfg.get("limits"), dict) else {}
    default_minutes = float(limits.get("cursorRunMinutes") or 60)
    limit_s = timeout_seconds if timeout_seconds is not None else default_minutes * 60.0

    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(ws),
        env=env if env is not None else dict(os.environ),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    def _terminate() -> None:
        with contextlib.suppress(ProcessLookupError, OSError):
            proc.terminate()

    timed_out = False
    stderr_chunks: list[str] = []

    async def _drain_stderr() -> None:
        if proc.stderr is None:
            return
        while True:
            chunk = await proc.stderr.read(4096)
            if not chunk:
                break
            stderr_chunks.append(chunk.decode("utf-8", errors="replace"))
            # Keep tail bounded to 4000 chars
            joined = "".join(stderr_chunks)
            if len(joined) > 4000:
                stderr_chunks[:] = [joined[-4000:]]

    async def _watch_cancel() -> None:
        if cancel_event is None:
            return
        await cancel_event.wait()
        _terminate()

    async def _watch_timeout() -> None:
        nonlocal timed_out
        await asyncio.sleep(limit_s)
        timed_out = True
        _terminate()

    stderr_task = asyncio.create_task(_drain_stderr())
    cancel_task = asyncio.create_task(_watch_cancel()) if cancel_event is not None else None
    timeout_task = asyncio.create_task(_watch_timeout())

    tdir = slipway_dir() / key / "transcripts"
    tdir.mkdir(parents=True, exist_ok=True)
    tfile: Path | None = None
    done = False

    try:
        assert proc.stdout is not None
        while True:
            raw_line = await proc.stdout.readline()
            if not raw_line:
                break
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue

            if tfile is None and msg.get("session_id"):
                safe_sid = _SESSION_SAFE_RE.sub("", str(msg["session_id"]))
                if safe_sid:
                    tfile = tdir / f"cursor-{safe_sid}.ndjson"
            if tfile is not None:
                stamped = {**msg, "timestamp": _utc_iso()}
                with tfile.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(stamped) + "\n")

            out = translate(msg)
            if out is None:
                continue
            yield out
            if out["type"] == "result":
                done = True
            elif out["type"] in ("ask", "blocked"):
                done = True
                _terminate()
                break
    finally:
        timeout_task.cancel()
        if cancel_task is not None:
            cancel_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await timeout_task
        if cancel_task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await cancel_task

    code = await proc.wait()
    await stderr_task

    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeError("aborted")

    if not done:
        stderr_text = "".join(stderr_chunks).strip()
        if timed_out:
            reason = f"the Cursor run hit its time limit ({round(limit_s / 60.0)} min); press Continue to go on"
        else:
            reason = stderr_text or f"agent exited with code {code}"
        yield {
            "type": "result",
            "subtype": "error",
            "is_error": True,
            "result": reason,
            "total_cost_usd": None,
        }

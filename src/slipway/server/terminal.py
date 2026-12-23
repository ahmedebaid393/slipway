"""Pure-Python POSIX PTY terminal manager over WebSockets (slipway-term subprotocol).

Security & behavior:
- Only accessible on the authenticated launch-link WebSocket (/api/term with slipway-term subprotocol).
- Spawns the user's login shell in a directory strictly confined under $HOME (safe_cwd).
- Strips Claude Code / Anthropic session variables from the child environment.
- At most MAX (6) concurrent terminals; each keeps a 256 KB scrollback ring buffer so page reloads
  re-attach with history. Nothing typed or printed is written to disk.

Wire protocol (JSON text frames):
- Client -> Server:
    {"t": "open", "id"?: str, "cwd"?: str, "cmd"?: str, "cols"?: int, "rows"?: int}
    {"t": "in", "d": str}
    {"t": "resize", "cols": int, "rows": int}
    {"t": "close"}
- Server -> Client:
    {"t": "ready", "id": str, "title": str, "cwd": str}
    {"t": "out", "d": str}
    {"t": "exit", "code": int}
    {"t": "error", "msg": str}
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import pty
import secrets
import subprocess
import termios
from pathlib import Path
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from slipway.server.terminal_pty import (
    MAX,
    SCROLLBACK,
    TerminalSession,
    _clamp,
    _clean_env,
    _display_cwd,
    _set_winsize,
    _ws_send,
    safe_cwd,
)

__all__ = [
    "MAX",
    "SCROLLBACK",
    "TerminalManager",
    "TerminalSession",
    "_clean_env",
    "attach",
    "count",
    "kill_all",
    "list_terms",
    "safe_cwd",
]


class TerminalManager:
    """Manages up to MAX POSIX PTY terminal sessions."""

    def __init__(self, max_terms: int = MAX) -> None:
        self.max_terms = max_terms
        self._terms: dict[str, TerminalSession] = {}

    def count(self) -> int:
        return len(self._terms)

    def list(self) -> list[dict[str, Any]]:
        return [
            {
                "id": t.id,
                "title": t.title,
                "cwd": _display_cwd(t.cwd),
                "createdAt": t.created_at,
                "attached": len(t.sockets),
            }
            for t in self._terms.values()
        ]

    def _remove(self, term_id: str) -> None:
        self._terms.pop(term_id, None)

    def create(
        self,
        *,
        cwd: str | None = None,
        cmd: str | None = None,
        cols: int = 100,
        rows: int = 30,
    ) -> TerminalSession:
        if len(self._terms) >= self.max_terms:
            raise RuntimeError(f"at most {self.max_terms} terminals; close one first")

        work_dir = safe_cwd(cwd)
        env_shell = os.environ.get("SHELL", "")
        shell = env_shell if env_shell and Path(env_shell).is_file() else "/bin/zsh"
        env = {
            **_clean_env(),
            "TERM": "xterm-256color",
            "COLORTERM": "truecolor",
            "SLIPWAY_UI_TERMINAL": "1",
        }
        argv = [shell, "-l", "-i", "-c", f"{cmd}; exec {shell} -l -i"] if cmd else [shell, "-l", "-i"]
        c_cols = _clamp(cols, 20, 500)
        c_rows = _clamp(rows, 5, 200)

        master_fd, slave_fd = pty.openpty()
        _set_winsize(slave_fd, c_cols, c_rows)

        def _preexec() -> None:
            os.setsid()
            try:
                fcntl.ioctl(slave_fd, termios.TIOCSCTTY, 0)
            except OSError:
                pass

        try:
            proc = subprocess.Popen(
                argv,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                cwd=work_dir,
                env=env,
                close_fds=True,
                preexec_fn=_preexec,  # noqa: PLW1509
            )
        except Exception:
            os.close(master_fd)
            os.close(slave_fd)
            raise
        finally:
            try:
                os.close(slave_fd)
            except OSError:
                pass

        term_id = f"t{secrets.token_hex(4)}"
        title = str(cmd)[:60] if cmd else (Path(work_dir).name or "~")
        loop = asyncio.get_running_loop()
        session = TerminalSession(
            term_id=term_id,
            master_fd=master_fd,
            proc=proc,
            cwd=work_dir,
            title=title,
            manager=self,
            loop=loop,
        )
        self._terms[term_id] = session
        return session

    async def attach(self, ws: WebSocket) -> None:
        """Serve the slipway-term JSON protocol on an already-accepted WebSocket."""
        session: TerminalSession | None = None
        try:
            while True:
                raw = await ws.receive_text()
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                kind = msg.get("t")
                try:
                    if session is None:
                        if kind != "open":
                            continue
                        req_id = msg.get("id")
                        if req_id:
                            session = self._terms.get(str(req_id))
                            if session is None:
                                await _ws_send(ws, {"t": "error", "msg": "that terminal has ended"})
                                await ws.close(code=1000)
                                return
                        else:
                            session = self.create(
                                cwd=msg.get("cwd"),
                                cmd=msg.get("cmd"),
                                cols=msg.get("cols", 100),
                                rows=msg.get("rows", 30),
                            )
                        session.sockets.add(ws)
                        if req_id and msg.get("cols"):
                            session.resize(msg.get("cols", 100), msg.get("rows", 30))
                        await _ws_send(
                            ws,
                            {
                                "t": "ready",
                                "id": session.id,
                                "title": session.title,
                                "cwd": _display_cwd(session.cwd),
                            },
                        )
                        if session.buf:
                            await _ws_send(ws, {"t": "out", "d": session.buf})
                        continue

                    if kind == "in" and isinstance(msg.get("d"), str):
                        session.write(msg["d"])
                    elif kind == "resize":
                        session.resize(msg.get("cols", 100), msg.get("rows", 30))
                    elif kind == "close":
                        session.kill()
                        return
                except Exception as exc:  # noqa: BLE001
                    await _ws_send(ws, {"t": "error", "msg": str(exc)})
                    if session is None:
                        await ws.close(code=1000)
                        return
        except WebSocketDisconnect:
            pass
        finally:
            if session is not None:
                session.sockets.discard(ws)

    def kill_all(self) -> None:
        for term in list(self._terms.values()):
            try:
                term.kill()
            except OSError:
                pass
        self._terms.clear()


_default_manager = TerminalManager()


def count() -> int:
    return _default_manager.count()


def list_terms() -> list[dict[str, Any]]:
    return _default_manager.list()


async def attach(ws: WebSocket) -> None:
    await _default_manager.attach(ws)


def kill_all() -> None:
    _default_manager.kill_all()

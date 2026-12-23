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
import codecs
import errno
import fcntl
import json
import os
import pty
import re
import secrets
import signal
import struct
import subprocess
import termios
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

MAX = 6
SCROLLBACK = 256 * 1024
_ENV_STRIP_RE = re.compile(r"^(CLAUDE|CLAUDECODE|ANTHROPIC_)")


def _clean_env(src: dict[str, str] | None = None) -> dict[str, str]:
    """Strip Claude Code / Anthropic session identity from child environment."""
    try:
        from slipway.runners.conductor import clean_env

        return clean_env(src)
    except ImportError:
        env = dict(os.environ if src is None else src)
        return {k: v for k, v in env.items() if not _ENV_STRIP_RE.match(k)}


def _home_dir() -> Path:
    return Path(os.environ.get("HOME", str(Path.home()))).resolve()


def _display_cwd(cwd: str) -> str:
    home = str(_home_dir())
    if cwd == home:
        return "~"
    if cwd.startswith(home + os.sep):
        return "~" + cwd[len(home) :]
    return cwd


def safe_cwd(cwd: str | None) -> str:
    """Resolve cwd confined strictly inside $HOME; fall back to $HOME otherwise."""
    home = _home_dir()
    if not cwd:
        return str(home)
    raw = str(cwd)
    if raw == "~":
        candidate = home
    elif raw.startswith("~/"):
        candidate = (home / raw[2:]).resolve()
    else:
        candidate = Path(raw).resolve()
    try:
        candidate.relative_to(home)
    except ValueError:
        return str(home)
    if candidate.is_dir():
        return str(candidate)
    return str(home)


def _clamp(value: Any, low: int, high: int) -> int:
    try:
        num = round(float(value))
    except (TypeError, ValueError):
        return low
    return max(low, min(high, num))


def _set_winsize(fd: int, cols: int, rows: int) -> None:
    packed = struct.pack("HHHH", rows, cols, 0, 0)
    try:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, packed)
    except OSError:
        pass


async def _ws_send(ws: WebSocket, payload: dict[str, Any]) -> bool:
    try:
        await ws.send_text(json.dumps(payload))
        return True
    except Exception:  # noqa: BLE001
        return False


class TerminalSession:
    """One live POSIX PTY shell session and its attached WebSocket viewers."""

    def __init__(
        self,
        term_id: str,
        master_fd: int,
        proc: subprocess.Popen[bytes],
        cwd: str,
        title: str,
        manager: TerminalManager,
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        self.id = term_id
        self.master_fd = master_fd
        self.proc = proc
        self.cwd = cwd
        self.title = title
        self.manager = manager
        self.loop = loop
        self.buf = ""
        self.sockets: set[WebSocket] = set()
        self.created_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._closed = False
        self._exiting = False

        os.set_blocking(self.master_fd, False)
        self.loop.add_reader(self.master_fd, self._on_readable)

    def resize(self, cols: int, rows: int) -> None:
        if self._closed:
            return
        _set_winsize(self.master_fd, _clamp(cols, 20, 500), _clamp(rows, 5, 200))

    def write(self, data: str) -> None:
        if self._closed or not data:
            return
        raw = data[: 64 * 1024].encode("utf-8", errors="replace")
        try:
            os.write(self.master_fd, raw)
        except OSError:
            pass

    def _on_readable(self) -> None:
        if self._closed:
            return
        chunks: list[bytes] = []
        eof = False
        while True:
            try:
                data = os.read(self.master_fd, 16384)
                if not data:
                    eof = True
                    break
                chunks.append(data)
            except BlockingIOError:
                break
            except OSError as exc:
                if exc.errno in (errno.EIO, errno.EBADF):
                    eof = True
                break

        if chunks:
            text = self._decoder.decode(b"".join(chunks), final=False)
            if text:
                self.buf = (self.buf + text)[-SCROLLBACK:]
                self.loop.create_task(self._broadcast({"t": "out", "d": text}))

        if eof and not self._exiting:
            self._exiting = True
            tail = self._decoder.decode(b"", final=True)
            if tail:
                self.buf = (self.buf + tail)[-SCROLLBACK:]
                self.loop.create_task(self._broadcast({"t": "out", "d": tail}))
            self.loop.create_task(self._finish())

    async def _broadcast(self, payload: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for ws in list(self.sockets):
            ok = await _ws_send(ws, payload)
            if not ok:
                dead.append(ws)
        for ws in dead:
            self.sockets.discard(ws)

    async def _finish(self) -> None:
        self._close_fd()
        code = self.proc.poll()
        if code is None:
            try:
                code = await asyncio.wait_for(asyncio.to_thread(self.proc.wait), timeout=2.0)
            except TimeoutError:
                self.kill()
                code = self.proc.poll()
        exit_code = 0 if code is None else int(code)
        sockets = list(self.sockets)
        self.sockets.clear()
        self.manager._remove(self.id)
        for ws in sockets:
            await _ws_send(ws, {"t": "exit", "code": exit_code})
            try:
                await ws.close(code=1000, reason="shell exited")
            except Exception:  # noqa: BLE001, S110
                pass

    def _close_fd(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.loop.remove_reader(self.master_fd)
        except (ValueError, RuntimeError, OSError):
            pass
        try:
            os.close(self.master_fd)
        except OSError:
            pass

    def kill(self) -> None:
        """Terminate the PTY shell process group and close the master fd."""
        self._close_fd()
        if self.proc.poll() is None:
            for sig in (signal.SIGHUP, signal.SIGTERM):
                try:
                    os.killpg(self.proc.pid, sig)
                except ProcessLookupError:
                    break
                except OSError:
                    try:
                        self.proc.terminate()
                    except OSError:
                        pass
            try:
                self.proc.wait(timeout=0.3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except OSError:
                    try:
                        self.proc.kill()
                    except OSError:
                        pass
        self.manager._remove(self.id)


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

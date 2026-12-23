"""Low-level POSIX PTY session wrapper and environment/cwd helpers."""

from __future__ import annotations

import asyncio
import codecs
import errno
import fcntl
import json
import os
import re
import signal
import struct
import subprocess
import termios
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import WebSocket

if TYPE_CHECKING:
    from slipway.server.terminal import TerminalManager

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

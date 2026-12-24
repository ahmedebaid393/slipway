"""Process-group lifecycle helpers for dedicated-session CLI cancellation and hard timeouts.

Every provider CLI subprocess is started with ``start_new_session=True`` so the CLI
and all of its descendants share a dedicated process group (``pgid == proc.pid``).
On cancel, timeout, or early stream termination, the entire process group is sent
``SIGTERM``, given a bounded grace period to exit, escalated to ``SIGKILL`` if any
member remains alive (even if the leader already exited), and reaped.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import subprocess
import time

DEFAULT_GRACE_SECONDS = 1.5
_POLL_INTERVAL = 0.05


def is_pgroup_alive(pgid: int) -> bool:
    """Return True if any process in process group ``pgid`` is still alive."""
    if pgid <= 1:
        return False
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _signal_pgroup(pgid: int, sig: int) -> None:
    if pgid <= 1:
        return
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(pgid, sig)


def terminate_process_group(
    proc: subprocess.Popen[bytes] | subprocess.Popen[str],
    *,
    pgid: int | None = None,
    grace_seconds: float = DEFAULT_GRACE_SECONDS,
) -> None:
    """Synchronously terminate a subprocess's entire process group and reap ``proc``."""
    target_pgid = pgid if pgid is not None else proc.pid
    _signal_pgroup(target_pgid, signal.SIGTERM)
    with contextlib.suppress(ProcessLookupError, OSError):
        if proc.poll() is None:
            proc.terminate()

    deadline = time.monotonic() + max(0.0, grace_seconds)
    while time.monotonic() < deadline:
        if proc.poll() is not None and not is_pgroup_alive(target_pgid):
            return
        time.sleep(_POLL_INTERVAL)

    if is_pgroup_alive(target_pgid) or proc.poll() is None:
        _signal_pgroup(target_pgid, signal.SIGKILL)
        with contextlib.suppress(ProcessLookupError, OSError):
            if proc.poll() is None:
                proc.kill()
        kill_deadline = time.monotonic() + 1.0
        while time.monotonic() < kill_deadline and is_pgroup_alive(target_pgid):
            time.sleep(0.02)

    with contextlib.suppress(subprocess.TimeoutExpired, OSError):
        proc.wait(timeout=2.0)


async def async_terminate_process_group(
    proc: asyncio.subprocess.Process,
    *,
    pgid: int | None = None,
    grace_seconds: float = DEFAULT_GRACE_SECONDS,
) -> None:
    """Asynchronously terminate an asyncio subprocess's entire process group and reap ``proc``."""
    target_pgid = pgid if pgid is not None else proc.pid
    _signal_pgroup(target_pgid, signal.SIGTERM)
    with contextlib.suppress(ProcessLookupError, OSError):
        if proc.returncode is None:
            proc.terminate()

    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(0.0, grace_seconds)
    while loop.time() < deadline:
        if proc.returncode is not None and not is_pgroup_alive(target_pgid):
            return
        await asyncio.sleep(_POLL_INTERVAL)

    if is_pgroup_alive(target_pgid) or proc.returncode is None:
        _signal_pgroup(target_pgid, signal.SIGKILL)
        with contextlib.suppress(ProcessLookupError, OSError):
            if proc.returncode is None:
                proc.kill()
        kill_deadline = loop.time() + 1.0
        while loop.time() < kill_deadline and is_pgroup_alive(target_pgid):
            await asyncio.sleep(0.02)

    with contextlib.suppress(TimeoutError, OSError):
        await asyncio.wait_for(proc.wait(), timeout=2.0)

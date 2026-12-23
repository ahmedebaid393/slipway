"""Development reloader for `slipway-dashboard --dev` using watchfiles.

- Runs `vite build --watch` in dashboard/ if vite is installed so UI edits land in dashboard/dist/.
- Watches the repository (ignoring .git, node_modules, .venv, tests, docs, dashboard/ui, dotfiles).
- Gracefully restarts the server child via SIGUSR2 (waits for running conductor runs up to 20 min,
  then escalates to SIGTERM/SIGKILL) while preserving the ~/.slipway/.ui-token launch link.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from watchfiles import watch

IDLE_WAIT_SECONDS = 20 * 60
_IGNORE_RE = re.compile(
    r"(^|/)(\.git|node_modules|\.venv|__pycache__|\.pytest_cache|\.ruff_cache|test|tests|docs)(/|$)"
    r"|^dashboard/ui(/|$)"
    r"|\.test\.mjs$"
    r"|(^|/)\."
    r"|~$"
)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _should_watch(path_str: str, root: Path) -> bool:
    try:
        rel = Path(path_str).resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return False
    return not bool(_IGNORE_RE.search(rel))


def run_dev(extra_args: list[str] | None = None) -> int:
    """Run the Slipway dashboard in auto-reloading development mode."""
    root = _repo_root()
    dash_dir = root / "dashboard"
    pass_args = [a for a in (extra_args or []) if a != "--dev"]

    child: subprocess.Popen[bytes] | None = None
    builder: subprocess.Popen[bytes] | None = None
    restarts = 0
    stop_event = threading.Event()
    lock = threading.Lock()

    def start_server() -> None:
        nonlocal child
        env = dict(os.environ)
        if restarts > 0:
            env["SLIPWAY_UI_RESTARTED"] = "1"
        cmd = [sys.executable, "-m", "slipway.cli.dashboard", "serve", *pass_args]
        child = subprocess.Popen(cmd, cwd=str(root), env=env)

    def stop_child(proc: subprocess.Popen[bytes] | None, *, graceful_sig: int) -> None:
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.send_signal(graceful_sig)
        except OSError:
            return
        deadline = time.monotonic() + (IDLE_WAIT_SECONDS if graceful_sig == signal.SIGUSR2 else 5)
        while proc.poll() is None and time.monotonic() < deadline and not stop_event.is_set():
            time.sleep(0.2)
        if proc.poll() is None:
            if graceful_sig == signal.SIGUSR2:
                print(
                    f"slipway-dashboard --dev: a run has been active for {IDLE_WAIT_SECONDS // 60}m; "
                    "stopping the server anyway",
                    flush=True,
                )
            try:
                proc.terminate()
                proc.wait(timeout=8)
            except (OSError, subprocess.SubprocessError):
                try:
                    proc.kill()
                except OSError:
                    pass

    def restart_server() -> None:
        nonlocal child, restarts
        with lock:
            restarts += 1
            old = child
            child = None
            stop_child(old, graceful_sig=signal.SIGUSR2)
            if not stop_event.is_set():
                start_server()

    def handle_exit(_signum: int, _frame: object) -> None:
        stop_event.set()
        stop_child(child, graceful_sig=signal.SIGTERM)
        if builder is not None and builder.poll() is None:
            try:
                builder.terminate()
            except OSError:
                pass
        sys.exit(0)

    signal.signal(signal.SIGINT, handle_exit)
    signal.signal(signal.SIGTERM, handle_exit)

    vite_bin = dash_dir / "node_modules" / ".bin" / "vite"
    if vite_bin.is_file():
        builder = subprocess.Popen(
            [str(vite_bin), "build", "--watch", "--logLevel", "warn"],
            cwd=str(dash_dir),
        )
    else:
        print(
            "slipway-dashboard --dev: vite is not installed (run `npm ci` in dashboard/); "
            "serving the last build",
            flush=True,
        )

    print("slipway-dashboard --dev: restarts automatically when Slipway code changes", flush=True)
    start_server()

    try:
        for changes in watch(
            root,
            watch_filter=lambda _change, p: _should_watch(p, root),
            debounce=400,
            stop_event=stop_event,
        ):
            if stop_event.is_set():
                break
            if changes:
                restart_server()
    finally:
        stop_event.set()
        stop_child(child, graceful_sig=signal.SIGTERM)
        if builder is not None and builder.poll() is None:
            try:
                builder.terminate()
            except OSError:
                pass
    return 0

"""Shared fail-closed Seatbelt + EgressAllowlistProxy launcher for Codex and Gemini.

Used by BOTH `conductor_procs.py` (console/conductor runs) and `headless_env.py`
(headless implementer & review runs) so no Codex or Gemini execution path can ever
bypass OS Seatbelt confinement or destination-allowlisted egress proxying.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

from slipway.config import slipway_dir
from slipway.egress_policy import PROVIDER_ALLOWED_HOSTS, EgressProxyError
from slipway.egress_proxy import EgressAllowlistProxy
from slipway.sandbox_exec import (
    SandboxUnavailableError,
    build_seatbelt_profile,
    write_temp_profile,
)


async def run_proxied_sandboxed_provider(
    *,
    runtime: str,
    key: str,
    prompt: str,
    model: str,
    cwd: str | Path,
    env: dict[str, str],
    runner_fn: Callable[..., AsyncIterator[dict[str, Any]]],
    abort_event: Any = None,
    timeout_seconds: float | None = None,
    read_only: bool = False,
    proxy_cls: type[EgressAllowlistProxy] = EgressAllowlistProxy,
) -> AsyncIterator[dict[str, Any]]:
    """Launch a Codex/Gemini runner with a Seatbelt profile and ``EgressAllowlistProxy`` (fail-closed).

    IMPORTANT: This launcher starts the proxy, writes the SBPL profile, and passes
    ``seatbelt_profile`` + proxy env vars into ``runner_fn``. Only built-in CLI runners
    (``codex.run_codex``, ``gemini.run_gemini``) are guaranteed to enforce ``wrap_command()``;
    arbitrary Python callbacks passed via ``Conductor.set_provider_runner()`` are trusted
    test-only adapters and must not be used in production.
    """
    allowed = PROVIDER_ALLOWED_HOSTS.get(runtime, ())
    if not allowed:
        yield {
            "type": "result",
            "subtype": "error",
            "is_error": True,
            "result": f"egress proxy failed closed: no allowlisted hosts configured for {runtime}",
            "total_cost_usd": None,
        }
        return

    proxy: EgressAllowlistProxy | None = None
    sb_profile: Path | None = None
    try:
        try:
            proxy = proxy_cls(allowed)
            proxy.start()
        except Exception as exc:
            raise EgressProxyError(f"failed to start egress proxy for {runtime}: {exc}") from exc

        sb_text = build_seatbelt_profile(
            worktree=cwd,
            ticket_dir=slipway_dir() / key,
            read_only=read_only,
            network_mode="proxy",
            proxy_port=proxy.port,
        )
        sb_profile = write_temp_profile(sb_text)
        child_env = {**env, **proxy.proxy_env()}

        kwargs: dict[str, Any] = {
            "key": key,
            "prompt": prompt,
            "model": model,
            "cwd": cwd,
            "env": child_env,
            "seatbelt_profile": sb_profile,
        }
        if abort_event is not None:
            kwargs["abort_event"] = abort_event
        if timeout_seconds is not None:
            kwargs["timeout_seconds"] = timeout_seconds

        async for msg in runner_fn(**kwargs):
            yield msg
    except (SandboxUnavailableError, EgressProxyError) as exc:
        yield {
            "type": "result",
            "subtype": "error",
            "is_error": True,
            "result": f"sandbox/proxy unavailable (fail-closed): {exc}",
            "total_cost_usd": None,
        }
    finally:
        if sb_profile is not None:
            sb_profile.unlink(missing_ok=True)
        if proxy is not None:
            proxy.stop()

"""Ollama server URL resolution, reachability probing, and cached model tag discovery."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Any

import httpx

DEFAULT_OLLAMA_BASE_URL = "http://127.0.0.1:11434"

_ollama_tags_cache: dict[str, Any] = {"at": 0.0, "url": "", "models": [], "reachable": False}
_OLLAMA_CACHE_TTL = 30.0


def reset_ollama_cache() -> None:
    """Clear cached Ollama reachability and model tags (useful in tests)."""
    _ollama_tags_cache.update({"at": 0.0, "url": "", "models": [], "reachable": False})


def _normalize_base_url(url: str) -> str:
    u = url.strip().rstrip("/")
    if u and not u.startswith(("http://", "https://")):
        u = f"http://{u}"
    return u or DEFAULT_OLLAMA_BASE_URL


def ollama_base_url(raw_cfg: dict[str, Any] | None = None) -> str:
    """Resolve Ollama server base URL from slipway.json, OLLAMA_HOST, or localhost default."""
    if raw_cfg is None:
        from slipway.config import raw_config

        raw_cfg = raw_config()

    providers_cfg = raw_cfg.get("providers") if isinstance(raw_cfg, dict) else None
    if isinstance(providers_cfg, dict):
        ollama_cfg = providers_cfg.get("ollama")
        if isinstance(ollama_cfg, dict):
            url = ollama_cfg.get("baseUrl")
            if isinstance(url, str) and url.strip():
                return _normalize_base_url(url)

    env_host = os.environ.get("OLLAMA_HOST", "").strip()
    if env_host:
        return _normalize_base_url(env_host)

    return DEFAULT_OLLAMA_BASE_URL


def _probe_ollama_sync(base_url: str, timeout: float = 0.4) -> tuple[bool, list[str]]:
    """Synchronously query Ollama GET /api/tags with a short timeout."""
    now = time.time()
    if (
        _ollama_tags_cache["url"] == base_url
        and (now - _ollama_tags_cache["at"]) < _OLLAMA_CACHE_TTL
    ):
        return bool(_ollama_tags_cache["reachable"]), list(_ollama_tags_cache["models"])

    req = urllib.request.Request(f"{base_url}/api/tags", method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                _ollama_tags_cache.update(
                    {"at": now, "url": base_url, "models": [], "reachable": False}
                )
                return False, []
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
            raw_models = payload.get("models") if isinstance(payload, dict) else []
            names = [
                str(m.get("name"))
                for m in (raw_models or [])
                if isinstance(m, dict) and isinstance(m.get("name"), str) and m.get("name")
            ]
            _ollama_tags_cache.update(
                {"at": now, "url": base_url, "models": names, "reachable": True}
            )
            return True, names
    except (OSError, ValueError, urllib.error.URLError):
        _ollama_tags_cache.update({"at": now, "url": base_url, "models": [], "reachable": False})
        return False, []


def is_ollama_reachable(base_url: str | None = None, timeout: float = 0.4) -> bool:
    """Return True if an Ollama server responds to GET /api/tags."""
    url = _normalize_base_url(base_url) if base_url else ollama_base_url()
    reachable, _ = _probe_ollama_sync(url, timeout=timeout)
    return reachable


def ollama_installed_models(base_url: str | None = None, timeout: float = 0.4) -> list[str]:
    """Return cached list of locally pulled Ollama model names (empty if unreachable)."""
    url = _normalize_base_url(base_url) if base_url else ollama_base_url()
    reachable, models = _probe_ollama_sync(url, timeout=timeout)
    return models if reachable else []


async def list_ollama_models(base_url: str | None = None, timeout: float = 1.5) -> list[str]:
    """Asynchronously fetch pulled model names from Ollama GET /api/tags."""
    url = _normalize_base_url(base_url) if base_url else ollama_base_url()
    now = time.time()
    if (
        _ollama_tags_cache["url"] == url
        and (now - _ollama_tags_cache["at"]) < _OLLAMA_CACHE_TTL
    ):
        return list(_ollama_tags_cache["models"])

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(f"{url}/api/tags")
            if resp.status_code != 200:
                _ollama_tags_cache.update(
                    {"at": now, "url": url, "models": [], "reachable": False}
                )
                return []
            payload = resp.json()
            raw_models = payload.get("models") if isinstance(payload, dict) else []
            names = [
                str(m.get("name"))
                for m in (raw_models or [])
                if isinstance(m, dict) and isinstance(m.get("name"), str) and m.get("name")
            ]
            _ollama_tags_cache.update({"at": now, "url": url, "models": names, "reachable": True})
            return names
    except (OSError, ValueError, httpx.HTTPError):
        _ollama_tags_cache.update({"at": now, "url": url, "models": [], "reachable": False})
        return []

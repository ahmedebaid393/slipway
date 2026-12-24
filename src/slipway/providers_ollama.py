"""Ollama server URL resolution, reachability probing, and cached model tag discovery."""

from __future__ import annotations

import ipaddress
import json
import os
import time
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlparse

import httpx

DEFAULT_OLLAMA_BASE_URL = "http://127.0.0.1:11434"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

_ollama_tags_cache: dict[str, Any] = {"at": 0.0, "url": "", "models": [], "reachable": False}
_OLLAMA_CACHE_TTL = 30.0


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        raise urllib.error.HTTPError(req.full_url, code, "redirects disabled", headers, fp)


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler())


def validate_ollama_base_url(url: str) -> str:
    """Validate Ollama server URL (prevents SSRF, path/fragment smuggling, and metadata access)."""
    raw = url.strip()
    if not raw or len(raw) > 200 or any(ch.isspace() for ch in raw):
        raise ValueError("ollamaBaseUrl must be a valid http(s) URL")
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("ollamaBaseUrl must use http or https")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("ollamaBaseUrl must not contain credentials, query, or fragment")
    if parsed.path not in ("", "/"):
        raise ValueError("ollamaBaseUrl must not contain a URL path")
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        raise ValueError("ollamaBaseUrl must include a hostname")
    try:
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("ollamaBaseUrl has an invalid port") from exc

    allow_remote = os.environ.get("SLIPWAY_ALLOW_REMOTE_OLLAMA", "").strip().lower() in ("1", "true", "yes")
    if host not in _LOOPBACK_HOSTS:
        if not allow_remote:
            raise ValueError("ollamaBaseUrl must point to localhost/127.0.0.1/::1 (set SLIPWAY_ALLOW_REMOTE_OLLAMA=1 for remote hosts)")
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
                raise ValueError("ollamaBaseUrl cannot target link-local or unspecified IP addresses")
        except ValueError as exc:
            if "ollamaBaseUrl" in str(exc):
                raise
    return raw.rstrip("/")


def reset_ollama_cache() -> None:
    """Clear cached Ollama reachability and model tags (useful in tests)."""
    _ollama_tags_cache.update({"at": 0.0, "url": "", "models": [], "reachable": False})


def _normalize_base_url(url: str) -> str:
    u = url.strip().rstrip("/")
    if not u:
        return DEFAULT_OLLAMA_BASE_URL
    if not u.startswith(("http://", "https://")):
        u = f"http://{u}"
    try:
        return validate_ollama_base_url(u)
    except ValueError:
        return DEFAULT_OLLAMA_BASE_URL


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
        with _NO_REDIRECT_OPENER.open(req, timeout=timeout) as resp:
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
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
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

"""Extensible multi-provider runtime registry, auto-detection, and Ollama model discovery.

Single source of truth for all supported Slipway coding agent providers:
- ``ollama``: free local models via built-in PydanticAI guarded tool loop (default fallback)
- ``claude``: Claude Code via Python ``claude-agent-sdk`` / ``claude`` CLI
- ``cursor``: Cursor CLI via ``agent``
- ``codex``: OpenAI Codex CLI via ``codex``
- ``gemini``: Google Gemini CLI via ``gemini``
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from typing import Any

from slipway.providers_ollama import (
    _OLLAMA_CACHE_TTL,
    DEFAULT_OLLAMA_BASE_URL,
    _normalize_base_url,
    _ollama_tags_cache,
    _probe_ollama_sync,
    is_ollama_reachable,
    list_ollama_models,
    ollama_base_url,
    ollama_installed_models,
    reset_ollama_cache,
)

__all__ = [
    "CLI_FALLBACK_ORDER",
    "DEFAULT_MODELS",
    "DEFAULT_OLLAMA_BASE_URL",
    "PROVIDERS",
    "PROVIDER_ORDER",
    "VALID_RUNTIMES",
    "_OLLAMA_CACHE_TTL",
    "ProviderSpec",
    "_normalize_base_url",
    "_ollama_tags_cache",
    "_probe_ollama_sync",
    "detect_available_providers",
    "get_provider",
    "is_ollama_reachable",
    "list_ollama_models",
    "ollama_base_url",
    "ollama_installed_models",
    "provider_label",
    "reset_provider_caches",
    "resolve_default_runtime",
    "serialize_providers",
]

# Priority order when auto-selecting an installed CLI provider before falling back to Ollama.
CLI_FALLBACK_ORDER: tuple[str, ...] = ("claude", "cursor", "codex", "gemini")

# Display order in UI dropdowns and tabs (Ollama first as free/local default fallback).
PROVIDER_ORDER: tuple[str, ...] = ("ollama", "claude", "cursor", "codex", "gemini")


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    label: str
    kind: str  # "local_api" | "cli"
    cli_bin: str
    free: bool
    cost_mode: str  # "free" | "usd" | "credits"
    default_models: dict[str, str]
    presets: tuple[str, ...]
    install_hint: str
    model_hint: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "kind": self.kind,
            "cliBin": self.cli_bin,
            "free": self.free,
            "costMode": self.cost_mode,
            "defaultModels": dict(self.default_models),
            "presets": list(self.presets),
            "installHint": self.install_hint,
            "modelHint": self.model_hint,
        }


PROVIDERS: dict[str, ProviderSpec] = {
    "ollama": ProviderSpec(
        id="ollama",
        label="Ollama",
        kind="local_api",
        cli_bin="ollama",
        free=True,
        cost_mode="free",
        default_models={
            "reason": "qwen2.5-coder:14b",
            "code": "qwen2.5-coder:14b",
            "fast": "qwen2.5-coder:14b",
        },
        presets=(
            "devstral-small-2",
            "qwen3-coder:30b",
            "qwen2.5-coder:14b",
            "qwen3:8b",
            "qwen2.5-coder:7b",
            "deepseek-r1:14b",
        ),
        install_hint="brew install ollama && brew services start ollama && ollama pull qwen2.5-coder:14b",
        model_hint=(
            "Free local models served by Ollama (e.g. qwen2.5-coder:14b, llama3.3:70b). "
            "Pulled local models are discovered automatically."
        ),
    ),
    "claude": ProviderSpec(
        id="claude",
        label="Claude",
        kind="cli",
        cli_bin="claude",
        free=False,
        cost_mode="usd",
        default_models={
            "reason": "opus[1m]",
            "code": "sonnet[1m]",
            "fast": "haiku",
        },
        presets=("opus[1m]", "sonnet[1m]", "haiku", "opus", "sonnet"),
        install_hint="npm install -g @anthropic-ai/claude-code && claude login",
        model_hint=(
            "Anthropic models only (direct or via gateway): opus, sonnet, haiku, "
            "or a claude-... id, optionally with [1m]."
        ),
    ),
    "cursor": ProviderSpec(
        id="cursor",
        label="Cursor",
        kind="cli",
        cli_bin="agent",
        free=False,
        cost_mode="credits",
        default_models={
            "reason": "gemini-4-neon[context=1m,reasoning_effort=medium]",
            "code": "gemini-4-carbon[context=1m,reasoning_effort=medium]",
            "fast": "composer-2.5",
        },
        presets=(
            "gemini-4-neon[context=1m,reasoning_effort=medium]",
            "gemini-4-carbon[context=1m,reasoning_effort=medium]",
            "claude-opus-5-5[context=1m,effort=medium,fast=false]",
            "composer-2.5",
            "composer-2.5-fast",
        ),
        install_hint="Install Cursor CLI (`agent`) and run: agent login",
        model_hint=(
            "Search any Cursor model or enter a parameterized id, "
            "e.g. composer-2.5 or model[context=1m,reasoning_effort=medium]."
        ),
    ),
    "codex": ProviderSpec(
        id="codex",
        label="Codex",
        kind="cli",
        cli_bin="codex",
        free=False,
        cost_mode="usd",
        default_models={
            "reason": "o3",
            "code": "gpt-5-codex",
            "fast": "gpt-5-mini",
        },
        presets=("o3", "gpt-5-codex", "gpt-5", "gpt-5-mini", "o4-mini"),
        install_hint="npm install -g @openai/codex && codex login",
        model_hint="OpenAI Codex CLI models, e.g. o3, gpt-5-codex, gpt-5-mini, or o4-mini.",
    ),
    "gemini": ProviderSpec(
        id="gemini",
        label="Gemini",
        kind="cli",
        cli_bin="gemini",
        free=False,
        cost_mode="usd",
        default_models={
            "reason": "gemini-2.5-pro",
            "code": "gemini-2.5-pro",
            "fast": "gemini-2.5-flash",
        },
        presets=("gemini-2.5-pro", "gemini-2.5-flash", "gemini-2.5-flash-lite"),
        install_hint="npm install -g @google/gemini-cli && gemini",
        model_hint="Google Gemini CLI models, e.g. gemini-2.5-pro or gemini-2.5-flash.",
    ),
}

VALID_RUNTIMES: frozenset[str] = frozenset(PROVIDERS.keys())

DEFAULT_MODELS: dict[str, dict[str, str]] = {
    pid: dict(spec.default_models) for pid, spec in PROVIDERS.items()
}


def reset_provider_caches() -> None:
    """Clear cached Ollama reachability and model tags (useful in tests)."""
    reset_ollama_cache()


def get_provider(runtime: str) -> ProviderSpec:
    """Return ProviderSpec for a runtime id, falling back to Ollama if unknown."""
    return PROVIDERS.get(runtime, PROVIDERS["ollama"])


def provider_label(runtime: str | None) -> str:
    """Human-readable display name for a provider id."""
    if not runtime:
        return "Ollama"
    spec = PROVIDERS.get(runtime)
    return spec.label if spec else str(runtime).capitalize()


def serialize_providers() -> list[dict[str, Any]]:
    """Return ordered provider metadata dicts for the web console."""
    return [PROVIDERS[pid].to_dict() for pid in PROVIDER_ORDER]


def detect_available_providers(*, probe_ollama: bool = True) -> dict[str, bool]:
    """Detect which providers are installed or reachable on this machine."""
    available: dict[str, bool] = {}
    for pid in PROVIDER_ORDER:
        spec = PROVIDERS[pid]
        if pid == "ollama":
            has_bin = shutil.which(spec.cli_bin) is not None
            reachable = is_ollama_reachable() if probe_ollama else False
            available[pid] = has_bin or reachable
        else:
            available[pid] = shutil.which(spec.cli_bin) is not None
    return available


def resolve_default_runtime(available: dict[str, bool] | None = None) -> str:
    """Pick the best default runtime when none is explicitly pinned.

    Prefers the first installed CLI in ``CLI_FALLBACK_ORDER``
    (``claude`` -> ``cursor`` -> ``codex`` -> ``gemini``), and falls back to
    ``ollama`` (free local default) when none of those CLIs are installed.
    """
    avail = available if available is not None else detect_available_providers(probe_ollama=False)
    for pid in CLI_FALLBACK_ORDER:
        if avail.get(pid):
            return pid
    return "ollama"

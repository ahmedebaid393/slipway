"""Pydantic configuration models, regex constants, and runtime/model resolution."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from slipway.providers import (
    DEFAULT_MODELS,
    VALID_RUNTIMES,
    resolve_default_runtime,
)

REPO_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,39}$")
JIRA_PROJECT_RE = re.compile(r"^[A-Z][A-Z0-9]{1,9}$")
GH_REPO_RE = re.compile(r"^[\w.-]+/[\w.-]+$")
JIRA_SITE_RE = re.compile(r"^[a-z0-9.-]+$", re.IGNORECASE)
TICKET_PARTS_RE = re.compile(r"^([A-Z][A-Z0-9]{1,9})-(\d+)$")
ANTHROPIC_MODEL_RE = re.compile(r"^((opus|sonnet|haiku)|claude-[A-Za-z0-9._-]+)(\[1m\])?$")

_TIER_ALIASES: dict[str, str] = {
    "reason": "reason",
    "opus": "reason",
    "code": "code",
    "sonnet": "code",
    "fast": "fast",
    "haiku": "fast",
}


class RepoConfig(BaseModel):
    name: str
    path: str
    profile: str | None = None


class TrackerConfig(BaseModel):
    type: str = "jira"
    project: str = "PROJ"
    site: str | None = None
    repo: str | None = None


class SlipwayConfig(BaseModel):
    ghUser: str | None = None
    repos: list[RepoConfig] = Field(default_factory=list)
    worktrees: str
    targets: list[str] = Field(default_factory=lambda: ["main"])
    mergeTarget: str = "main"
    requireApproval: bool = True
    tracker: TrackerConfig = Field(default_factory=TrackerConfig)


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _read_ticket_state_raw(key: str) -> dict[str, Any]:
    from slipway.config import slipway_dir

    try:
        data = json.loads((slipway_dir() / key / "state.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def resolve_runtime(key: str | None = None) -> str:
    """Resolve active runtime from env, ticket state, slipway.json, or auto-detected fallback.

    Supports all providers in ``VALID_RUNTIMES`` (``ollama``, ``claude``, ``cursor``,
    ``codex``, ``gemini``). When no runtime is explicitly configured, auto-detects the
    first installed CLI provider (``claude`` -> ``cursor`` -> ``codex`` -> ``gemini``)
    and falls back to ``ollama`` (free local model) when none are installed.
    """
    from slipway.config import raw_config

    rt = os.environ.get("SLIPWAY_RUNTIME", "").strip().lower()
    if not rt and key:
        val = _read_ticket_state_raw(key).get("runtime")
        rt = val.strip().lower() if isinstance(val, str) else ""
    if not rt:
        val = raw_config().get("runtime")
        rt = val.strip().lower() if isinstance(val, str) else ""
    if rt in VALID_RUNTIMES:
        return rt
    return resolve_default_runtime()


def resolve_tier(spec: str) -> str | None:
    """Normalize a tier name or legacy alias (opus->reason, sonnet->code, haiku->fast)."""
    return _TIER_ALIASES.get(spec)


def is_anthropic_model(model: str) -> bool:
    return bool(ANTHROPIC_MODEL_RE.fullmatch(model))


def resolve_model(spec: str, runtime: str = "claude", key: str | None = None) -> str:
    """Resolve model identifier for a tier, alias, or explicit model id on a given runtime."""
    from slipway.config import raw_config

    tier = resolve_tier(spec)
    if not tier:
        if runtime == "claude" and not is_anthropic_model(spec):
            print(
                f"slipway-config: {spec} is not an Anthropic model; Claude uses sonnet[1m]",
                file=sys.stderr,
            )
            return "sonnet[1m]"
        return spec

    env_var = f"SLIPWAY_MODEL_{tier.upper()}"
    model = os.environ.get(env_var, "").strip()

    if not model and key:
        st_models = _as_dict(_as_dict(_read_ticket_state_raw(key).get("models")).get(runtime))
        val = st_models.get(tier)
        model = val if isinstance(val, str) else ""

    if not model:
        cfg_models = _as_dict(_as_dict(raw_config().get("models")).get(runtime))
        val = cfg_models.get(tier)
        model = val if isinstance(val, str) else ""

    if model and runtime == "claude" and not is_anthropic_model(model):
        print(
            f"slipway-config: {model} is not an Anthropic model; Claude uses the default for {tier}",
            file=sys.stderr,
        )
        model = ""

    if not model:
        rt_defaults = DEFAULT_MODELS.get(runtime, DEFAULT_MODELS["ollama"])
        model = rt_defaults.get(tier, DEFAULT_MODELS["ollama"]["fast"])

    return model


def resolve_effort(spec: str) -> str | None:
    """Return Claude --effort value for a tier ('medium' for reason/code, None for fast/other)."""
    tier = resolve_tier(spec)
    return "medium" if tier in ("reason", "code") else None


def normalize_result_file(result_file: str | Path, runtime: str, model: str) -> None:
    """Attach runtime/model and default nullable cost/turn fields to a headless result JSON."""
    path = Path(result_file)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    data["runtime"] = runtime
    data["model"] = model
    data.setdefault("num_turns", None)
    data.setdefault("total_cost_usd", None)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)

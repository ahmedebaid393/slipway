"""Pydantic v2 schemas for structured ticket triage and diff risk assessment."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

RiskTier = Literal["Automated", "Attested", "Reviewed"]


class TicketItem(BaseModel):
    """Normalized issue/ticket entry from Jira or GitHub Issues."""

    key: str = Field(..., min_length=2, max_length=32, description="Ticket key, e.g. PROJ-123 or GH-42")
    type: str = Field(default="Issue", max_length=40, description="Issue type or primary label")
    status: str = Field(default="Open", max_length=40, description="Current tracker workflow status")
    summary: str = Field(..., max_length=200, description="Concise single-line ticket summary")

    @field_validator("key", mode="before")
    @classmethod
    def _strip_key(cls, value: object) -> str:
        return str(value or "").strip()

    @field_validator("type", "status", mode="before")
    @classmethod
    def _clip_short(cls, value: object) -> str:
        text = str(value or "").strip()
        return text[:40] if text else "Unknown"

    @field_validator("summary", mode="before")
    @classmethod
    def _clip_summary(cls, value: object) -> str:
        text = " ".join(str(value or "").split())
        return text[:200]


class TicketTriageResult(BaseModel):
    """Structured output returned when normalizing and triaging fetched tracker tickets."""

    tickets: list[TicketItem] = Field(default_factory=list, description="Normalized open tickets (up to 25)")
    summary: str = Field(default="", max_length=400, description="Brief high-level summary of the ticket queue")
    source: Literal["ai", "deterministic"] = Field(
        default="deterministic",
        description="Whether the structured result was produced by PydanticAI or the deterministic fallback",
    )


class DiffRiskAssessment(BaseModel):
    """Structured risk-tier assessment for a git/PR diff."""

    tier: RiskTier = Field(
        ...,
        description="Risk tier: Automated (docs/tests only), Attested (standard code), or Reviewed (security/auth/migrations/CI)",
    )
    summary: str = Field(..., max_length=500, description="Plain-language explanation of the diff's risk posture")
    reasons: list[str] = Field(default_factory=list, description="Specific signals contributing to the risk tier")
    high_risk_paths: list[str] = Field(default_factory=list, description="Files requiring full human diff review")
    source: Literal["ai", "deterministic"] = Field(
        default="deterministic",
        description="Whether the explanation was produced by PydanticAI or the deterministic fallback",
    )

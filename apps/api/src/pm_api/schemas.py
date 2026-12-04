"""Request and response models. These are the OpenAPI surface."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from pmcloud.keys import ALL_SCOPES, DEFAULT_SCOPES
from pmcloud.models import Run

Scope = Literal["mine", "read", "keys", "billing"]
RunStatus = Literal["queued", "running", "succeeded", "failed", "cancelled"]
ReportFormat = Literal["json", "md", "html"]

assert set(ALL_SCOPES) == {"mine", "read", "keys", "billing"}  # keep the Literal in step


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# -- mine -----------------------------------------------------------------


class CandidateIn(BaseModel):
    """One candidate claim. Unknown fields are ignored, as in the library's JSON format."""

    claim: str = Field(max_length=10_000)
    url: str = Field(min_length=1, max_length=2_048)
    title: str = Field(default="", max_length=1_000)
    publisher: str = Field(default="", max_length=500)
    published_at: str = Field(default="", max_length=64)
    observed_at: str = Field(default="", max_length=64)
    excerpt: str = Field(default="", max_length=5_000)
    tags: list[str] = Field(default_factory=list, max_length=50)
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    extraction_note: str = Field(default="", max_length=500)


class PipelineConfigIn(_Strict):
    max_age_days: int | None = Field(default=None, ge=0)
    duplicate_threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    known_threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    min_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    min_impact: float | None = Field(default=None, ge=0.0, le=1.0)
    blocked_domains: list[str] | None = Field(default=None, max_length=1_000)
    since: str | None = Field(default=None, max_length=64)
    until: str | None = Field(default=None, max_length=64)
    numeric_conflict_guard: bool | None = None


class SourceIn(_Strict):
    urls: list[str] = Field(min_length=1)


class MineRequest(_Strict):
    query: str = Field(min_length=1, max_length=1_000)
    candidates: list[CandidateIn] | None = None
    source: SourceIn | None = None
    known: list[str] = Field(default_factory=list, max_length=10_000)
    config: PipelineConfigIn = Field(default_factory=PipelineConfigIn)
    webhook_url: str | None = Field(default=None, max_length=2_048)

    @model_validator(mode="after")
    def _one_input(self) -> MineRequest:
        if not self.query.strip():
            raise ValueError("'query' must not be blank")
        if (self.candidates is None) == (self.source is None):
            raise ValueError("provide exactly one of 'candidates' or 'source'")
        if self.candidates is not None and not self.candidates:
            raise ValueError("'candidates' must not be empty")
        return self


class MineAccepted(BaseModel):
    id: uuid.UUID
    status: RunStatus
    poll_url: str


# -- runs -----------------------------------------------------------------


class RunSummary(BaseModel):
    accepted: int
    rejected: int
    acceptance_rate: float


class RunOut(BaseModel):
    id: uuid.UUID
    status: RunStatus
    query: str
    config: dict[str, Any]
    input_count: int
    accepted: int
    rejected: int
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    poll_url: str
    # Present once the run has succeeded.
    summary: RunSummary | None = None
    report_url: str | None = Field(
        default=None, description="Signed, expiring URL of the JSON report."
    )
    report_urls: dict[str, str] | None = Field(
        default=None, description="Signed, expiring URLs of every format: json, md, html."
    )

    @classmethod
    def from_run(cls, run: Run, report_urls: dict[str, str] | None = None) -> RunOut:
        summary = None
        if run.status == "succeeded":
            total = run.accepted + run.rejected
            summary = RunSummary(
                accepted=run.accepted,
                rejected=run.rejected,
                acceptance_rate=round(run.accepted / total, 4) if total else 0.0,
            )
        return cls(
            id=run.id,
            status=run.status,
            query=run.query,
            config=run.config,
            input_count=run.input_count,
            accepted=run.accepted,
            rejected=run.rejected,
            error=run.error,
            created_at=run.created_at,
            started_at=run.started_at,
            finished_at=run.finished_at,
            poll_url=f"/v1/runs/{run.id}",
            summary=summary,
            report_url=report_urls["json"] if report_urls else None,
            report_urls=report_urls,
        )


class RunList(BaseModel):
    data: list[RunOut]
    next_cursor: str | None


# -- keys -----------------------------------------------------------------


class KeyCreate(_Strict):
    name: str = Field(min_length=1, max_length=200)
    scopes: list[Scope] = Field(default_factory=lambda: list(DEFAULT_SCOPES), min_length=1)  # type: ignore[arg-type]


class KeyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    prefix: str
    scopes: list[str]
    last_used_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime


class KeyCreated(KeyOut):
    key: str = Field(description="The plaintext key. Shown once; it cannot be retrieved again.")


class KeyList(BaseModel):
    data: list[KeyOut]


# -- usage and billing ------------------------------------------------------


class Meter(BaseModel):
    used: int = Field(description="Billed this period.")
    in_flight: int = Field(description="Reserved by runs that are queued or running.")
    limit: int | None = Field(description="Included in the plan. null means unlimited.")
    remaining: int | None = Field(description="null when unlimited or when overage is billed.")


class ClaimMeter(Meter):
    overage: int = Field(description="Claims used beyond the included amount.")
    overage_billed: bool = Field(
        description="true: usage past the limit is billed. false: it is a hard stop."
    )
    overage_cents_per_1k: int | None


class UsageOut(BaseModel):
    plan: str
    status: str
    period: date
    resets_at: date
    runs: Meter
    claims: ClaimMeter
    fetches: int
    access_ends_at: datetime | None = Field(
        description="Set while a payment is overdue: when new runs will be refused."
    )


class CheckoutRequest(_Strict):
    plan: Literal["starter", "pro"]


class BillingUrl(BaseModel):
    url: str

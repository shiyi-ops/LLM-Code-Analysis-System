"""API request/response models for reviews, evidence and evaluation."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ReviewCreated(BaseModel):
    task_id: str
    status: str
    filename: str


class ReviewTaskSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    filename: str
    source_kind: str
    status: str
    model: str | None = None
    run_id: str | None = None
    evidence_count: int = 0
    finding_count: int = 0
    duration_ms: int | None = None
    error: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class VerdictOut(BaseModel):
    evidence_id: str
    verdict: str
    reason: str = ""


class FindingOut(BaseModel):
    evidence_ids: list[str] = Field(default_factory=list)
    severity: str
    line: int
    quote: str = ""
    title: str
    reason: str = ""
    suggestion: str = ""
    tier: str | None = None


class ReviewResultOut(BaseModel):
    model_config = ConfigDict(extra="allow")

    summary: str = ""
    verdicts: list[VerdictOut] = Field(default_factory=list)
    findings: list[FindingOut] = Field(default_factory=list)


class RawHallucinationStatsOut(BaseModel):
    finding_total: int = 0
    finding_failed: int = 0
    verdict_total: int = 0
    verdict_failed: int = 0
    total_conclusions: int = 0
    failed_conclusions: int = 0
    rate: float = 0.0


class ValidationReportOut(BaseModel):
    model_config = ConfigDict(extra="allow")

    complete: bool = False
    needs_retry: bool = False
    retry_feedback: str | None = None
    missing_verdict_ids: list[str] = Field(default_factory=list)
    unknown_verdict_ids: list[str] = Field(default_factory=list)
    duplicate_verdict_ids: list[str] = Field(default_factory=list)
    finding_reports: list[dict[str, Any]] = Field(default_factory=list)
    dropped_finding_indices: list[int] = Field(default_factory=list)
    rewritten_finding_indices: list[int] = Field(default_factory=list)
    unreviewed_evidence_ids: list[str] = Field(default_factory=list)
    raw_hallucination: RawHallucinationStatsOut | None = None


class EvidenceOut(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    rule_id: str = ""
    severity: str = ""
    file: str = ""
    start_line: int = 0
    end_line: int = 0
    snippet: str = ""
    message: str = ""
    fingerprint: str = ""


class ReviewTaskDetail(ReviewTaskSummary):
    result: ReviewResultOut | None = None
    validation: ValidationReportOut | None = None
    meta: dict[str, Any] | None = None
    evidence: list[EvidenceOut] = Field(default_factory=list)
    artifacts: list[str] = Field(default_factory=list)


class ReviewList(BaseModel):
    items: list[ReviewTaskSummary]
    total: int


class EvalRunCreate(BaseModel):
    task_id: str | None = None
    ground_truth_path: str | None = None


class EvalRunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    status: str
    task_id: str | None = None
    ground_truth_path: str | None = None
    metrics: dict[str, Any] | None = None
    error: str | None = None
    created_at: datetime
    finished_at: datetime | None = None

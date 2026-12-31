"""API request/response models for reviews, evidence and evaluation."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class DiffEntryOut(BaseModel):
    """One file entry of a diff submission (reviewed / skipped / failed)."""

    path: str
    status: str  # reviewed | skipped | failed
    reason: str | None = None
    task_id: str | None = None
    error: str | None = None


class ReviewCreated(BaseModel):
    task_id: str
    status: str
    filename: str
    batch_id: str | None = None
    task_ids: list[str] = Field(default_factory=list)
    total: int = 1
    entries: list[DiffEntryOut] = Field(default_factory=list)


class ReviewTaskSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    filename: str
    source_kind: str
    batch_id: str | None = None
    replay: bool = False
    review_mode: str = "file"
    repo_root: str | None = None
    status: str
    model: str | None = None
    run_id: str | None = None
    evidence_count: int = 0
    finding_count: int = 0
    duration_ms: int | None = None
    error: str | None = None
    tier_b_status: str | None = None
    tier_b_model: str | None = None
    tier_b_error: str | None = None
    tier_b_duration_ms: int | None = None
    tier_b_started_at: datetime | None = None
    tier_b_finished_at: datetime | None = None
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
    cwe: str | None = None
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
    tier_b: dict[str, Any] | None = None
    disabled_rule_ids: list[str] = Field(default_factory=list)
    evidence: list[EvidenceOut] = Field(default_factory=list)
    artifacts: list[str] = Field(default_factory=list)

    @field_validator("disabled_rule_ids", mode="before")
    @classmethod
    def _none_disabled_to_empty(cls, value: Any) -> Any:
        return [] if value is None else value


class ReviewList(BaseModel):
    items: list[ReviewTaskSummary]
    total: int


class ReviewReplayCreate(BaseModel):
    run_id: str | None = None
    run_dir: str | None = None


class EvalRunCreate(BaseModel):
    task_id: str | None = None
    ground_truth_path: str | None = None
    mode: str = "B3"
    source_root: str | None = None
    model: str | None = None
    snapshot_date: str | None = None
    line_tolerance: int = Field(default=2, ge=0, le=10)
    concurrency: int = Field(default=2, ge=1, le=2)
    rule_commit: str | None = None
    semgrep_version: str | None = None
    tier_b_model: str | None = None
    sample_ids: list[str] | None = None
    limit: int | None = Field(default=None, ge=1)


class EvalRunRead(BaseModel):
    id: str
    status: str
    task_id: str | None = None
    ground_truth_path: str | None = None
    mode: str = "B3"
    source_root: str | None = None
    model: str | None = None
    snapshot_date: str | None = None
    prompt_version: str | None = None
    rule_commit: str | None = None
    semgrep_version: str | None = None
    tier_b_model: str | None = None
    line_tolerance: int = 2
    concurrency: int = 2
    total_samples: int = 0
    completed_samples: int = 0
    failed_samples: int = 0
    csv_available: bool = False
    metrics: dict[str, Any] | None = None
    error: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class EvalSampleRead(BaseModel):
    id: int
    sample_id: str
    file: str | None = None
    status: str
    error: str | None = None
    metrics: dict[str, Any] | None = None
    counts: dict[str, Any] | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class EvalSampleList(BaseModel):
    items: list[EvalSampleRead]
    total: int


class EvalRunList(BaseModel):
    items: list[EvalRunRead]
    total: int

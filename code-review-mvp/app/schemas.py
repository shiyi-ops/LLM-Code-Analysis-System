"""Pydantic contract shared by the LLM adapter, the validator and reports.

The model-facing schema is ``ReviewResult``: it deliberately contains no
``tier`` field.  Tier A is assigned by the validator after C1-C4 checks, so the
LLM cannot claim a traceability tier on its own.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Severity = Literal["critical", "high", "medium", "low"]
VerdictValue = Literal["confirmed", "dismissed"]
CheckCode = Literal["C1", "C2", "C3", "C4"]
FindingAction = Literal["kept", "rewritten", "dropped"]


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_id: str
    verdict: VerdictValue
    reason: str


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_ids: list[str] = Field(min_length=1)
    severity: Severity
    line: int
    quote: str
    title: str
    reason: str
    suggestion: str


class ReviewResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str
    verdicts: list[Verdict]
    findings: list[Finding]


class ValidatedFinding(Finding):
    """Final finding: the validator has verified it against the evidence."""

    tier: Literal["A"] = "A"


class ValidatedReviewResult(ReviewResult):
    findings: list[ValidatedFinding]


class CheckFailure(BaseModel):
    check: CheckCode
    detail: str


class FindingReport(BaseModel):
    index: int
    evidence_ids: list[str]
    original_line: int
    final_line: int | None
    failures: list[CheckFailure] = Field(default_factory=list)
    action: FindingAction


class RawHallucinationStats(BaseModel):
    finding_total: int = 0
    finding_failed: int = 0
    verdict_total: int = 0
    verdict_failed: int = 0
    total_conclusions: int = 0
    failed_conclusions: int = 0
    rate: float = 0.0


class ValidationReport(BaseModel):
    complete: bool
    needs_retry: bool
    retry_feedback: str | None = None
    missing_verdict_ids: list[str] = Field(default_factory=list)
    unknown_verdict_ids: list[str] = Field(default_factory=list)
    duplicate_verdict_ids: list[str] = Field(default_factory=list)
    finding_reports: list[FindingReport] = Field(default_factory=list)
    dropped_finding_indices: list[int] = Field(default_factory=list)
    rewritten_finding_indices: list[int] = Field(default_factory=list)
    unreviewed_evidence_ids: list[str] = Field(default_factory=list)
    raw_hallucination: RawHallucinationStats

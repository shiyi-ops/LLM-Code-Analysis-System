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


class ReviewResultNoVerdicts(BaseModel):
    """Ablation contract: evidence-grounded findings without verdict gates."""

    model_config = ConfigDict(extra="forbid")

    summary: str
    findings: list[Finding]


class ValidatedFinding(Finding):
    """Final finding: the validator has verified it against the evidence."""

    tier: Literal["A"] = "A"


class ValidatedReviewResult(ReviewResult):
    findings: list[ValidatedFinding]


class TierBObservation(BaseModel):
    """Tier B 补充观察：结构上不包含 line/evidence_id，禁止定位。

    它来自“无证据的独立第二次调用”，不参与精确率与幻觉率指标，
    仅作为人工复核的参考信息单独统计。
    """

    model_config = ConfigDict(extra="forbid")

    severity: Severity
    cwe: str = Field(min_length=1)
    title: str
    reason: str
    suggestion: str = ""


class TierBResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str
    observations: list[TierBObservation] = Field(default_factory=list)


class B2Finding(BaseModel):
    """无证据基线（B2）的一条结论：与 Tier B 不同，允许并必须给出行号与 CWE。

    B2 没有证据可引用，因此不包含 evidence_ids / verdicts；幻觉由三条非证据
    规则判定（见 app.b2）。
    """

    model_config = ConfigDict(extra="forbid")

    severity: Severity
    line: int
    quote: str
    title: str
    reason: str
    suggestion: str = ""
    cwe: str = Field(min_length=1)


class B2Result(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str
    findings: list[B2Finding] = Field(default_factory=list)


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

"""Contract tests for the model-facing schemas (offline)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schemas import Finding, ReviewResult, ValidatedFinding, ValidatedReviewResult


def finding_kwargs(**overrides):
    data = {
        "evidence_ids": ["EV-0001"],
        "severity": "high",
        "line": 7,
        "quote": '"admin123"',
        "title": "硬编码口令",
        "reason": "源码中直接保存了明文口令",
        "suggestion": "改为从密钥管理服务读取",
    }
    data.update(overrides)
    return data


def test_finding_schema_has_no_tier_field():
    schema = Finding.model_json_schema()
    assert "tier" not in schema["properties"]
    # tier belongs to the validator, so a model must not be able to set it
    with pytest.raises(ValidationError):
        Finding(**finding_kwargs(), tier="A")


def test_finding_rejects_invalid_severity():
    with pytest.raises(ValidationError):
        Finding(**finding_kwargs(severity="urgent"))


def test_finding_requires_evidence_ids():
    with pytest.raises(ValidationError):
        Finding(**finding_kwargs(evidence_ids=[]))


def test_schema_keeps_zero_line_for_c2_validator():
    # C2 is a semantic check, not a schema check: line=0 must reach the validator.
    finding = Finding(**finding_kwargs(line=0, quote="   "))
    assert finding.line == 0
    assert finding.quote == "   "


def test_validated_result_adds_tier_a():
    review = ReviewResult(
        summary="summary",
        verdicts=[{
            "evidence_id": "EV-0001",
            "verdict": "confirmed",
            "reason": "命中",
        }],
        findings=[Finding(**finding_kwargs())],
    )
    validated = ValidatedReviewResult(
        summary=review.summary,
        verdicts=review.verdicts,
        findings=[ValidatedFinding(**finding_kwargs())],
    )
    dumped = validated.model_dump()
    assert dumped["findings"][0]["tier"] == "A"

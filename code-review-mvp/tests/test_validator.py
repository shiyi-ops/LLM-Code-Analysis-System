"""Offline tests for the C1-C4 validator contract."""

from __future__ import annotations

import pytest

from app.evidence import Evidence
from app.schemas import Finding, ReviewResult, Verdict
from app.validator import validate_review


def evidence(eid: str = "EV-0001", start: int = 7, end: int = 7,
             snippet: str = 'String password = "admin123";') -> Evidence:
    return Evidence(
        id=eid,
        rule_id="java-hardcoded-secret",
        severity="ERROR",
        file="BuggyService.java",
        start_line=start,
        end_line=end,
        snippet=snippet,
        message="Hard-coded password",
        fingerprint="0" * 16,
    )


def verdict(eid: str = "EV-0001", value: str = "confirmed") -> Verdict:
    return Verdict(evidence_id=eid, verdict=value, reason="静态证据成立")


def finding(**overrides) -> Finding:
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
    return Finding(**data)


def review(verdicts: list[Verdict], findings: list[Finding]) -> ReviewResult:
    return ReviewResult(summary="ok", verdicts=verdicts, findings=findings)


def checks(report) -> list[str]:
    return [f.check for r in report.finding_reports for f in r.failures]


def test_valid_review_passes_and_gets_tier_a():
    result, report = validate_review(
        review([verdict()], [finding()]), [evidence()], total_lines=41)

    assert report.complete is True
    assert report.needs_retry is False
    assert report.retry_feedback is None
    assert report.finding_reports[0].action == "kept"
    assert result.findings[0].tier == "A"
    assert result.findings[0].line == 7
    assert [v.evidence_id for v in result.verdicts] == ["EV-0001"]
    assert report.raw_hallucination.failed_conclusions == 0


@pytest.mark.parametrize("line", [0, 42])
def test_c2_out_of_range_line_is_dropped_without_retry(line: int):
    result, report = validate_review(
        review([verdict()], [finding(line=line)]), [evidence()], total_lines=41)

    assert result.findings == []
    assert report.finding_reports[0].action == "dropped"
    assert report.complete is False
    assert report.needs_retry is False
    assert "C2" in checks(report)
    assert report.dropped_finding_indices == [0]


def test_c3_line_off_by_more_than_two_is_rewritten_to_evidence_start():
    result, report = validate_review(
        review([verdict()], [finding(line=10)]), [evidence()], total_lines=41)

    assert result.findings[0].line == 7
    assert result.findings[0].tier == "A"
    assert report.finding_reports[0].action == "rewritten"
    assert report.finding_reports[0].original_line == 10
    assert report.finding_reports[0].final_line == 7
    assert "C3" in checks(report)
    assert report.needs_retry is False
    assert report.complete is True
    # the wrong raw line still counts as a raw hallucination
    assert report.raw_hallucination.finding_failed == 1


@pytest.mark.parametrize("quote", ["fabricated()", "   "])
def test_c4_bad_quote_is_dropped_and_triggers_retry(quote: str):
    result, report = validate_review(
        review([verdict()], [finding(quote=quote)]), [evidence()], total_lines=41)

    assert result.findings == []
    assert report.finding_reports[0].action == "dropped"
    assert "C4" in checks(report)
    assert report.needs_retry is True
    assert report.retry_feedback is not None
    assert "C4" in report.retry_feedback
    assert "findings[0]" in report.retry_feedback
    assert report.complete is False


def test_c4_matches_after_removing_whitespace():
    ev = evidence(snippet="if (user != null) {\n    query(user);\n}")
    result, report = validate_review(
        review([verdict()], [finding(quote="if (user != null) {\n query(user);\n }")]),
        [ev], total_lines=41)

    assert result.findings[0].line == 7
    assert report.finding_reports[0].action == "kept"


def test_missing_verdict_marks_evidence_unreviewed_and_retries():
    result, report = validate_review(
        review([], []), [evidence()], total_lines=41)

    assert result.verdicts == []
    assert report.missing_verdict_ids == ["EV-0001"]
    assert report.unreviewed_evidence_ids == ["EV-0001"]
    assert report.needs_retry is True
    assert report.complete is False
    assert "EV-0001" in report.retry_feedback


def test_finding_citing_missing_verdict_fails_c1():
    result, report = validate_review(
        review([], [finding()]), [evidence()], total_lines=41)

    assert result.findings == []
    assert result.verdicts == []
    assert "C1" in checks(report)
    assert report.finding_reports[0].action == "dropped"
    assert report.needs_retry is True
    assert report.missing_verdict_ids == ["EV-0001"]
    assert "C1" in report.retry_feedback


def test_multi_evidence_finding_requires_all_refs_confirmed():
    evs = [evidence(), evidence("EV-0002", start=12, end=13,
                                snippet='} catch (Exception e) {\n        }')]
    result, report = validate_review(
        review([verdict(), verdict("EV-0002", "dismissed")],
               [finding(evidence_ids=["EV-0001", "EV-0002"], line=12,
                        quote="catch (Exception e) {")]),
        evs, total_lines=41)

    assert result.findings == []
    assert "C1" in checks(report)
    assert report.needs_retry is True


def test_multi_evidence_c3_c4_pass_if_any_cited_evidence_matches():
    evs = [evidence(), evidence("EV-0002", start=12, end=13,
                                snippet='} catch (Exception e) {\n        }')]
    result, report = validate_review(
        review([verdict(), verdict("EV-0002")],
               [finding(evidence_ids=["EV-0001", "EV-0002"], line=12,
                        quote="catch (Exception e) {")]),
        evs, total_lines=41)

    assert result.findings[0].line == 12
    assert result.findings[0].tier == "A"
    assert report.needs_retry is False
    assert report.finding_reports[0].action == "kept"


def test_multi_evidence_c3_rewrites_to_closest_cited_evidence_start():
    evs = [evidence(), evidence("EV-0002", start=12, end=13,
                                snippet='} catch (Exception e) {\n        }')]
    result, report = validate_review(
        review([verdict(), verdict("EV-0002")],
               [finding(evidence_ids=["EV-0001", "EV-0002"], line=20,
                        quote="catch (Exception e) {")]),
        evs, total_lines=41)

    assert result.findings[0].line == 12
    assert report.finding_reports[0].action == "rewritten"
    assert "C3" in checks(report)


def test_unknown_and_duplicate_verdicts_are_c1_failures():
    result, report = validate_review(
        review([verdict(), verdict(), verdict("EV-9999")], []),
        [evidence()], total_lines=41)

    assert [v.evidence_id for v in result.verdicts] == ["EV-0001"]
    assert report.duplicate_verdict_ids == ["EV-0001"]
    assert report.unknown_verdict_ids == ["EV-9999"]
    assert report.needs_retry is True
    assert report.complete is False
    assert "C1" in report.retry_feedback


def test_raw_hallucination_counts_findings_and_verdicts():
    result, report = validate_review(
        review([verdict("EV-0001", "dismissed")],
               [finding(line=10), finding(line=99)]),
        [evidence()], total_lines=41)

    stats = report.raw_hallucination
    # findings: one C1 failure (dismissed ref) and one C2 failure; missing verdicts: 0
    assert stats.finding_total == 2
    assert stats.finding_failed == 2
    # raw verdict entries: 1 valid dismissed for EV-0001, plus no missing
    assert stats.verdict_total == 1
    assert stats.verdict_failed == 0
    assert stats.total_conclusions == 3
    assert stats.failed_conclusions == 2
    assert stats.rate == pytest.approx(2 / 3)

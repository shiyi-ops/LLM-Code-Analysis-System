from __future__ import annotations

import csv
from pathlib import Path

from app.metrics import (
    Defect,
    GroundTruth,
    Prediction,
    aggregate,
    compute_rates,
    evaluate_sample,
    load_buggy_service_ground_truth,
    load_owasp_ground_truth,
    match_predictions,
    normalize_cwe,
    write_metrics_csv,
)


ROOT = Path(__file__).resolve().parents[1]


def test_normalize_cwe_variants():
    assert normalize_cwe("89") == "CWE-89"
    assert normalize_cwe("cwe-89") == "CWE-89"
    assert normalize_cwe("CWE-79: xss") == "CWE-79"
    assert normalize_cwe(" CWE 22 ") == "CWE-22"
    assert normalize_cwe(None) is None
    assert normalize_cwe("hello") is None


def test_evaluate_buggy_service_counts_and_rates():
    gt = load_buggy_service_ground_truth(
        ROOT / "samples" / "ground_truth" / "BuggyService.json")
    predictions = [
        Prediction(cwe="CWE-798", line=7, file="samples/BuggyService.java"),
        Prediction(cwe="CWE-89", line=18, file="samples/BuggyService.java"),
        Prediction(cwe="CWE-369", line=27, file="samples/BuggyService.java"),
        Prediction(cwe="CWE-89", line=13, file="samples/BuggyService.java"),
        Prediction(cwe="CWE-999", line=34, file="samples/BuggyService.java"),
    ]
    result = evaluate_sample(gt, predictions, mode="b3")
    counts = result.counts
    assert counts.finding_total == 5
    assert counts.matched_findings == 3
    assert counts.defect_total == 7
    assert counts.line_hit == 4
    assert counts.line_applicable == 5
    assert result.metrics["precision"] == 3 / 5
    assert result.metrics["recall"] == 3 / 7
    assert result.metrics["line_hit_rate"] == 4 / 5
    assert result.metrics["residual_hallucination_rate"] == 2 / 5
    assert {pair[1] for pair in result.match.pairs} == {0, 2, 4}


def test_match_is_one_to_one():
    gt = GroundTruth(
        sample_id="x",
        file="X.java",
        defects=(Defect(cwe="CWE-89", line=10, file="X.java"),),
    )
    predictions = [
        Prediction(cwe="CWE-89", line=10, file="X.java"),
        Prediction(cwe="CWE-89", line=11, file="X.java"),
    ]
    match = match_predictions(gt, predictions)
    assert len(match.pairs) == 1
    assert 0 in match.matched_predictions
    assert 1 not in match.matched_predictions


def test_owasp_csv_loading_and_line_not_applicable(tmp_path):
    csv_path = tmp_path / "expectedresults.csv"
    csv_path.write_text(
        "# test name, category, real vulnerability, cwe\n"
        "BenchmarkTest00001,pathtraver,true,22\n"
        "BenchmarkTest00002,sqlinjection,false,89\n"
        "BenchmarkTest00003,xss,true,79\n",
        encoding="utf-8",
    )
    samples = load_owasp_ground_truth(csv_path, limit=3)
    assert [s.sample_id for s in samples] == [
        "BenchmarkTest00001", "BenchmarkTest00002", "BenchmarkTest00003"]
    assert samples[0].defects[0].cwe == "CWE-22"
    assert samples[0].defects[0].line is None
    assert samples[1].defects == ()
    assert samples[1].is_vulnerable is False
    assert not samples[0].line_annotated

    result = evaluate_sample(
        samples[0],
        [Prediction(cwe="CWE-22", line=999, file="/any/where/BenchmarkTest00001.java")],
        mode="b3",
    )
    assert result.counts.matched_findings == 1
    assert result.metrics["precision"] == 1.0
    assert result.metrics["recall"] == 1.0
    assert result.metrics["line_hit_rate"] is None


def test_aggregate_and_csv(tmp_path):
    gt1 = GroundTruth("s1", "A.java", (Defect("CWE-1", 10, "A.java"),))
    gt2 = GroundTruth("s2", "B.java", (Defect("CWE-2", 20, "B.java"),))
    e1 = evaluate_sample(
        gt1,
        [Prediction("CWE-1", 10, "A.java")],
        raw_total=2, raw_failed=1,
        grounded_total=2, grounded_passed=1,
        dismissed_total=1, dismissed_errors=0,
    )
    e2 = evaluate_sample(
        gt2,
        [Prediction("CWE-2", 30, "B.java"), Prediction("CWE-9", 1, "B.java")],
        raw_total=2, raw_failed=1,
        grounded_total=2, grounded_passed=1,
        dismissed_total=1, dismissed_errors=1,
    )
    total = aggregate([e1, e2])
    rates = compute_rates(total)
    assert total.finding_total == 3
    assert total.matched_findings == 1
    assert rates["precision"] == 1 / 3
    assert rates["recall"] == 1 / 2
    assert rates["dismissal_error_rate"] == 1 / 2
    assert rates["raw_hallucination_rate"] == 0.5

    out = tmp_path / "metrics.csv"
    write_metrics_csv(
        out,
        [e1, e2],
        metadata={
            "model": "deepseek-flash",
            "prompt_version": "m2-v1",
            "rule_commit": "abc123",
            "semgrep_version": "1.189.0",
            "tier_b_model": "deepseek-flash",
            "timestamp": "2026-12-15T00:00:00Z",
        },
    )
    with out.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 3
    aggregate_row = rows[-1]
    assert aggregate_row["sample_id"] == "__aggregate__"
    assert aggregate_row["sample_count"] == "2"
    assert aggregate_row["model"] == "deepseek-flash"
    assert float(aggregate_row["precision"]) == round(1 / 3, 6)
    for column in (
        "precision", "recall", "f1", "line_hit_rate",
        "raw_hallucination_rate", "grounded_rate",
        "residual_hallucination_rate", "dismissal_error_rate",
    ):
        assert column in rows[0]
    assert rows[0]["finding_total"] == "1"

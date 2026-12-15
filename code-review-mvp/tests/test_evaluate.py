"""Offline tests for the B1/B2/B3 evaluation runner."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from app.b2 import check_b2_findings
from app.evaluate import evaluate_one, run_batch
from app.llm import AttemptRecord, LLMB2Review, LLMReview
from app.metrics import Defect, GroundTruth, Prediction, evaluate_sample
from app.scanner import Finding
from app.schemas import B2Finding, B2Result
from app.schemas import Finding as ReviewFinding
from app.schemas import ReviewResult, Verdict


SOURCE = (
    "public class Demo {\n"
    "    String sql = \"select\";\n"
    "    void f() {\n"
    "        String p = \"secret\";\n"
    "    }\n"
    "}\n"
)


def write_source(tmp_path: Path, name: str = "Demo.java") -> Path:
    path = tmp_path / name
    path.write_text(SOURCE, encoding="utf-8")
    return path


def fake_finding(line: int = 2, cwe: str | None = "CWE-89",
                 path: str = "Demo.java") -> Finding:
    return Finding(
        rule_id="demo-rule",
        path=path,
        start_line=line,
        end_line=line,
        message="demo",
        severity="ERROR",
        cwe=cwe,
        raw={},
    )


class FakeB2LLM:
    def __init__(self, result: B2Result):
        self.result = result

    def review_b2_with_attempts(self, file_name, file_code):
        return LLMB2Review(
            result=self.result,
            attempts=[AttemptRecord(stage="b2", attempt=1, ok=True,
                                    response_model="fake")],
            requested_model="fake",
            snapshot_date="2026-12-15",
        )


class FakeB3LLM:
    def __init__(self, result: ReviewResult):
        self.result = result

    def review_with_attempts(self, context, *, feedback=None, previous=None,
                             stage="initial"):
        return LLMReview(
            result=self.result,
            attempts=[AttemptRecord(stage=stage, attempt=1, ok=True,
                                    response_model="fake")],
            requested_model="fake",
            snapshot_date="2026-12-15",
        )


def test_b1_evaluate_one_with_fake_scan(tmp_path):
    write_source(tmp_path)
    ground_truth = GroundTruth(
        sample_id="Demo",
        file="Demo.java",
        defects=(Defect(cwe="CWE-89", line=2, file="Demo.java"),),
    )
    evaluation = evaluate_one(
        ground_truth,
        mode="B1",
        source_root=tmp_path,
        scan_fn=lambda target: [fake_finding()],
    )
    assert evaluation.error is None
    assert evaluation.counts.finding_total == 1
    assert evaluation.counts.matched_findings == 1
    assert evaluation.metrics["precision"] == 1.0
    assert evaluation.metrics["recall"] == 1.0
    assert evaluation.metrics["raw_hallucination_rate"] == 0.0
    assert evaluation.metrics["grounded_rate"] == 1.0
    assert evaluation.metrics["line_hit_rate"] == 1.0


def test_b2_evaluate_one_with_fake_llm(tmp_path):
    write_source(tmp_path)
    ground_truth = GroundTruth(
        sample_id="Demo",
        file="Demo.java",
        defects=(Defect(cwe="CWE-89", line=2, file="Demo.java"),),
    )
    llm = FakeB2LLM(B2Result(
        summary="x",
        findings=[B2Finding(
            severity="high",
            line=2,
            quote='String sql = "select";',
            title="SQL 注入",
            reason="拼接 SQL",
            suggestion="使用参数化查询",
            cwe="CWE-89",
        )],
    ))
    evaluation = evaluate_one(
        ground_truth,
        mode="B2",
        source_root=tmp_path,
        llm=llm,
        runs_root=tmp_path / "b2_runs",
    )
    assert evaluation.error is None
    assert evaluation.counts.finding_total == 1
    assert evaluation.counts.matched_findings == 1
    assert evaluation.counts.raw_total == 1
    assert evaluation.counts.raw_failed == 0
    assert evaluation.counts.grounded_total == 1
    assert evaluation.counts.grounded_passed == 1
    assert evaluation.metrics["raw_hallucination_rate"] == 0.0
    assert evaluation.metrics["grounded_rate"] == 1.0
    assert evaluation.metrics["line_hit_rate"] == 1.0


def test_b2_three_hallucination_rules():
    result = B2Result(
        summary="x",
        findings=[
            B2Finding(
                severity="high", line=3, quote="void f() {",
                title="正常", reason="使用 `sql` 变量", cwe="CWE-89",
            ),
            B2Finding(
                severity="high", line=99, quote="nope",
                title="错误", reason="`missingVar` 不存在", cwe="CWE-89",
            ),
            B2Finding(
                severity="high", line=4, quote="String sql",
                title="错行", reason="no backticks", cwe="CWE-89",
            ),
        ],
    )
    checks = check_b2_findings(result, SOURCE)
    assert checks[0].passed is True
    assert checks[1].passed is False
    joined = " ".join(checks[1].failures)
    assert "R1" in joined and "R2" in joined and "R3" in joined
    assert checks[2].passed is False
    assert any("R1" in failure for failure in checks[2].failures)
    assert not any("R2" in failure for failure in checks[2].failures)


def test_b3_evaluate_one_with_fake_llm(tmp_path):
    write_source(tmp_path)
    ground_truth = GroundTruth(
        sample_id="Demo",
        file="Demo.java",
        defects=(Defect(cwe="CWE-798", line=4, file="Demo.java"),),
    )
    llm = FakeB3LLM(ReviewResult(
        summary="done",
        verdicts=[Verdict(
            evidence_id="EV-0001", verdict="confirmed", reason="hit")],
        findings=[ReviewFinding(
            evidence_ids=["EV-0001"],
            severity="high",
            line=4,
            quote='String p = "secret"',
            title="硬编码密码",
            reason="密码写死",
            suggestion="使用环境变量",
        )],
    ))
    evaluation = evaluate_one(
        ground_truth,
        mode="B3",
        source_root=tmp_path,
        llm=llm,
        scan_fn=lambda target: [
            fake_finding(line=4, cwe="CWE-798", path=target.as_posix())],
        runs_root=tmp_path / "runs",
    )
    assert evaluation.error is None
    assert evaluation.counts.finding_total == 1
    assert evaluation.counts.matched_findings == 1
    assert evaluation.metrics["precision"] == 1.0
    assert evaluation.metrics["recall"] == 1.0
    assert evaluation.counts.raw_total == 2
    assert evaluation.counts.raw_failed == 0
    assert evaluation.counts.grounded_total == 2
    assert evaluation.counts.grounded_passed == 2
    assert evaluation.metrics["dismissal_error_rate"] is None
    assert evaluation.details["complete"] is True


def test_batch_resume_skips_completed(tmp_path):
    gts = [
        GroundTruth("s1", "A.java", (Defect("CWE-1", 1, "A.java"),)),
        GroundTruth("s2", "B.java", (Defect("CWE-2", 2, "B.java"),)),
    ]
    calls: list[str] = []

    def evaluator(gt):
        calls.append(gt.sample_id)
        prediction = Prediction(gt.defects[0].cwe, gt.defects[0].line, gt.file)
        return evaluate_sample(gt, [prediction], mode="B3")

    out = tmp_path / "run"
    first = run_batch(
        gts, mode="B3", output_dir=out, model="fake",
        evaluator=evaluator, concurrency=2,
    )
    assert len(calls) == 2
    assert len(first.completed) == 2
    assert first.csv_path.exists()

    def forbidden(gt):
        raise AssertionError("completed sample must not be re-run")

    second = run_batch(
        gts, mode="B3", output_dir=out, model="fake",
        evaluator=forbidden, resume=True,
    )
    assert len(second.completed) == 2
    assert second.failed == []

    with second.csv_path.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 3
    assert rows[-1]["sample_id"] == "__aggregate__"
    assert rows[-1]["sample_count"] == "2"


def test_batch_records_failed_sample(tmp_path):
    gts = [
        GroundTruth("ok", "A.java", (Defect("CWE-1", 1, "A.java"),)),
        GroundTruth("bad", "B.java", (Defect("CWE-2", 2, "B.java"),)),
    ]

    def evaluator(gt):
        if gt.sample_id == "bad":
            raise RuntimeError("boom")
        return evaluate_sample(
            gt, [Prediction("CWE-1", 1, "A.java")], mode="B3")

    batch = run_batch(
        gts, mode="B3", output_dir=tmp_path / "run", model="fake",
        evaluator=evaluator, concurrency=2,
    )
    assert len(batch.completed) == 1
    assert len(batch.failed) == 1
    assert batch.failed[0].error and "boom" in batch.failed[0].error

    with batch.csv_path.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    error_rows = [row for row in rows if row["sample_id"] == "bad"]
    assert len(error_rows) == 1
    assert "boom" in error_rows[0]["error"]
    assert rows[-1]["sample_count"] == "1"

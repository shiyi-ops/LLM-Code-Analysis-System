"""Offline tests for the §5.4 ablation variants (no_verdicts / no_c3c4 / no_retry)."""

from __future__ import annotations

from pathlib import Path

from app.evaluate import (
    MODE_B3_NO_C3C4,
    MODE_B3_NO_RETRY,
    MODE_B3_NO_VERDICTS,
    evaluate_one,
    prompt_version_for_mode,
    review_ablation_for,
)
from app.evidence import Evidence, build_context
from app.llm import (
    AttemptRecord,
    LLMReview,
    LLMReviewNoVerdicts,
    review_no_verdicts_with_attempts,
)
from app.metrics import Defect, GroundTruth
from app.prompt import build_prompt
from app.review import review_file
from app.scanner import Finding
from app.schemas import Finding as ReviewFinding
from app.schemas import ReviewResult, ReviewResultNoVerdicts, Verdict
from app.validator import validate_review


SOURCE = (
    "public class Demo {\n"
    "    String p = \"secret\";\n"
    "    void f() {\n"
    "        int x = 1;\n"
    "        System.out.println(x);\n"
    "    }\n"
    "}\n"
)
SNIPPET = '    String p = "secret";'
EV = Evidence(
    id="EV-0001",
    rule_id="demo-hardcoded-secret",
    severity="ERROR",
    file="Demo.java",
    start_line=2,
    end_line=2,
    snippet=SNIPPET,
    message="Hard-coded secret",
    fingerprint="0" * 16,
)


def write_source(tmp_path: Path) -> Path:
    path = tmp_path / "Demo.java"
    path.write_text(SOURCE, encoding="utf-8")
    return path


def fake_finding(path: str) -> Finding:
    return Finding(
        rule_id="demo-hardcoded-secret",
        path=path,
        start_line=2,
        end_line=2,
        message="Hard-coded secret",
        severity="ERROR",
        cwe="CWE-798",
        raw={},
    )


def finding(line: int = 2, quote: str = SNIPPET,
            evidence_ids: list[str] | None = None) -> ReviewFinding:
    return ReviewFinding(
        evidence_ids=evidence_ids or ["EV-0001"],
        severity="high",
        line=line,
        quote=quote,
        title="硬编码口令",
        reason="源码中写死了口令",
        suggestion="改为从环境变量读取",
    )


class FakeLLM:
    def __init__(self, results: list[ReviewResult]):
        self.results = list(results)
        self.calls: list[dict] = []

    def review_with_attempts(self, context, *, feedback=None, previous=None,
                             stage="initial"):
        self.calls.append({
            "feedback": feedback,
            "previous": previous,
            "stage": stage,
        })
        result = self.results.pop(0)
        return LLMReview(
            result=result,
            attempts=[AttemptRecord(
                stage=stage, attempt=1, ok=True, response_model="fake")],
            requested_model="fake",
            snapshot_date="2026-12-15",
        )


class FakeNoVerdictsLLM:
    def __init__(self, results: list[ReviewResultNoVerdicts]):
        self.results = list(results)
        self.calls: list[dict] = []

    def review_no_verdicts_with_attempts(self, context, *, feedback=None,
                                         previous=None, stage="initial"):
        self.calls.append({
            "feedback": feedback,
            "previous": previous,
            "stage": stage,
        })
        result = self.results.pop(0)
        return LLMReviewNoVerdicts(
            result=result,
            attempts=[AttemptRecord(
                stage=stage, attempt=1, ok=True, response_model="fake")],
            requested_model="fake",
            snapshot_date="2026-12-15",
        )


def test_prompt_without_verdict_contract():
    context = build_context("Demo.java", SOURCE, [EV])
    normal = build_prompt(context)
    ablated = build_prompt(context, verdicts_enabled=False)
    assert '"verdicts":' in normal
    assert '"verdicts":' not in ablated
    assert "ReviewResultNoVerdicts" in ablated


def test_llm_no_verdicts_uses_no_verdict_schema():
    class FakeResponse:
        model = "fake"

        def model_dump(self, mode=None, **kwargs):
            return {"model": self.model}

    class FakeClient:
        def __init__(self):
            self.calls: list[dict] = []

        @property
        def chat(self):
            return self

        @property
        def completions(self):
            return self

        def create_with_completion(self, **kwargs):
            self.calls.append(kwargs)
            return ReviewResultNoVerdicts(summary="ok", findings=[]), FakeResponse()

    client = FakeClient()
    out = review_no_verdicts_with_attempts(
        build_context("Demo.java", SOURCE, [EV]),
        client=client,
        model="fake",
        snapshot_date="2026-12-15",
        stage="initial",
    )
    assert client.calls[0]["response_model"] is ReviewResultNoVerdicts
    assert "ReviewResultNoVerdicts" in client.calls[0]["messages"][1]["content"]
    assert out.result.summary == "ok"


def test_validator_require_verdicts_false_accepts_citation_without_verdicts():
    result = ReviewResult(summary="ok", verdicts=[], findings=[finding()])
    validated, report = validate_review(
        result, [EV], len(SOURCE.splitlines()), require_verdicts=False)
    assert report.complete is True
    assert validated.findings[0].tier == "A"
    assert report.raw_hallucination.verdict_total == 0
    assert report.raw_hallucination.finding_total == 1
    assert report.raw_hallucination.failed_conclusions == 0

    bad = ReviewResult(
        summary="ok", verdicts=[],
        findings=[finding(evidence_ids=["EV-9999"])],
    )
    _, bad_report = validate_review(
        bad, [EV], len(SOURCE.splitlines()), require_verdicts=False)
    assert bad_report.complete is False
    assert any(
        failure.check == "C1"
        for item in bad_report.finding_reports
        for failure in item.failures
    )


def test_validator_c3c4_disabled_keeps_line_and_quote():
    result = ReviewResult(
        summary="ok",
        verdicts=[Verdict(evidence_id="EV-0001", verdict="confirmed", reason="命中")],
        findings=[finding(line=5, quote="源码里根本没有这一行")],
    )
    validated, report = validate_review(
        result, [EV], len(SOURCE.splitlines()), c3c4_enabled=False)
    assert report.complete is True
    assert report.finding_reports[0].action == "kept"
    assert report.finding_reports[0].final_line == 5
    assert report.rewritten_finding_indices == []
    assert validated.findings[0].line == 5
    assert validated.findings[0].quote == "源码里根本没有这一行"
    assert report.raw_hallucination.failed_conclusions == 0


def test_review_file_no_verdicts_ablation(tmp_path):
    source_path = write_source(tmp_path)
    llm = FakeNoVerdictsLLM([
        ReviewResultNoVerdicts(summary="ok", findings=[finding()]),
    ])
    run = review_file(
        source_path,
        llm=llm,
        scan_fn=lambda target: [fake_finding(str(source_path))],
        runs_root=tmp_path / "runs",
        ablation="no_verdicts",
    )
    assert run.result.verdicts == []
    assert len(run.result.findings) == 1
    assert run.result.findings[0].tier == "A"
    assert run.report.complete is True
    assert len(llm.calls) == 1
    assert run.ablation == "no_verdicts"

    prompt_text = (run.run_dir / "prompt.txt").read_text(encoding="utf-8")
    assert "ReviewResultNoVerdicts" in prompt_text
    assert '"verdicts":' not in prompt_text

    meta = (run.run_dir / "meta.json").read_text(encoding="utf-8")
    assert '"ablation": "no_verdicts"' in meta
    assert '"prompt_version": "m2-v1-noverdicts"' in meta
    assert '"verdicts_enabled": false' in meta


def test_review_file_no_retry_calls_once(tmp_path):
    source_path = write_source(tmp_path)
    missing = ReviewResult(summary="缺少表态", verdicts=[], findings=[])
    llm = FakeLLM([missing, missing])
    run = review_file(
        source_path,
        llm=llm,
        scan_fn=lambda target: [fake_finding(str(source_path))],
        runs_root=tmp_path / "runs",
        ablation="no_retry",
    )
    assert len(llm.calls) == 1
    assert run.semantic_retry_count == 0
    assert run.report.complete is False
    assert run.report.needs_retry is True
    assert run.ablation == "no_retry"
    assert not (run.run_dir / "prompt_retry.txt").exists()


def test_review_file_no_c3c4_skips_rewrite_and_quote_check(tmp_path):
    source_path = write_source(tmp_path)
    result = ReviewResult(
        summary="ok",
        verdicts=[Verdict(evidence_id="EV-0001", verdict="confirmed", reason="命中")],
        findings=[finding(line=5, quote="源码里根本没有这一行")],
    )
    run = review_file(
        source_path,
        llm=FakeLLM([result]),
        scan_fn=lambda target: [fake_finding(str(source_path))],
        runs_root=tmp_path / "runs",
        ablation="no_c3c4",
    )
    assert run.report.complete is True
    assert run.report.rewritten_finding_indices == []
    assert run.result.findings[0].line == 5
    assert run.result.findings[0].quote == "源码里根本没有这一行"
    assert run.ablation == "no_c3c4"


def test_evaluate_one_b3_no_verdicts_records_ablation(tmp_path):
    write_source(tmp_path)
    gt = GroundTruth(
        sample_id="Demo",
        file="Demo.java",
        defects=(Defect(cwe="CWE-798", line=2, file="Demo.java"),),
    )
    llm = FakeNoVerdictsLLM([
        ReviewResultNoVerdicts(summary="ok", findings=[finding()]),
    ])
    evaluation = evaluate_one(
        gt,
        mode=MODE_B3_NO_VERDICTS,
        source_root=tmp_path,
        llm=llm,
        scan_fn=lambda target: [fake_finding(str(target))],
    )
    assert evaluation.error is None
    assert evaluation.counts.matched_findings == 1
    assert evaluation.metrics["precision"] == 1.0
    assert evaluation.metrics["recall"] == 1.0
    assert evaluation.details["mode"] == MODE_B3_NO_VERDICTS
    assert evaluation.details["ablation"] == "no_verdicts"
    assert evaluation.details["prompt_version"] == "m2-v1-noverdicts"


def test_ablation_mode_mapping():
    assert review_ablation_for("b3-nv") == "no_verdicts"
    assert review_ablation_for(MODE_B3_NO_C3C4) == "no_c3c4"
    assert review_ablation_for(MODE_B3_NO_RETRY) == "no_retry"
    assert review_ablation_for("B3") is None
    assert prompt_version_for_mode(MODE_B3_NO_VERDICTS) == "m2-v1-noverdicts"
    assert prompt_version_for_mode(MODE_B3_NO_C3C4) == "m2-v1"
    assert prompt_version_for_mode(MODE_B3_NO_RETRY) == "m2-v1"

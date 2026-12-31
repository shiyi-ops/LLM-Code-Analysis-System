"""Offline tests for the M2 orchestrator and run artifacts."""

from __future__ import annotations

import json
from pathlib import Path

from app.llm import AttemptRecord, LLMReview
from app.review import review_file
from app.scanner import Finding
from app.schemas import Finding as ReviewFinding
from app.schemas import ReviewResult, Verdict

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = "samples/BuggyService.java"


def fake_finding(start_line: int = 7) -> Finding:
    return Finding(
        rule_id="java.lang.security.audit.hardcoded-password.hardcoded-password",
        path=SAMPLE,
        start_line=start_line,
        end_line=start_line,
        message="Hard-coded password",
        severity="ERROR",
        cwe="CWE-798",
        raw={},
    )


def valid_result() -> ReviewResult:
    return ReviewResult(
        summary="已完成",
        verdicts=[Verdict(evidence_id="EV-0001", verdict="confirmed", reason="命中")],
        findings=[],
    )


def missing_verdict_result() -> ReviewResult:
    return ReviewResult(summary="缺少表态", verdicts=[], findings=[])


class FakeLLM:
    def __init__(self, results: list[ReviewResult]):
        self.results = list(results)
        self.calls: list[dict] = []

    def review_with_attempts(self, context, *, feedback=None, previous=None,
                             stage="initial"):
        self.calls.append({
            "context": context,
            "feedback": feedback,
            "previous": previous,
            "stage": stage,
        })
        result = self.results.pop(0)
        return LLMReview(
            result=result,
            attempts=[AttemptRecord(
                stage=stage, attempt=1, ok=True,
                response_model="deepseek-flash")],
            requested_model="deepseek-flash",
            snapshot_date="2026-12-15",
        )


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_review_file_runs_pipeline_and_writes_artifacts(tmp_path):
    llm = FakeLLM([valid_result()])

    run = review_file(
        SAMPLE, llm=llm, scan_fn=lambda target: [fake_finding()],
        runs_root=tmp_path,
    )

    assert run.run_dir.parent == tmp_path
    assert run.run_dir.name == run.run_id
    assert run.result.verdicts[0].evidence_id == "EV-0001"
    assert run.report.complete is True
    assert len(llm.calls) == 1
    assert llm.calls[0]["stage"] == "initial"
    assert llm.calls[0]["feedback"] is None

    assert (run.run_dir / "evidence.json").exists()
    assert (run.run_dir / "prompt.txt").exists()
    assert (run.run_dir / "llm_response.json").exists()
    assert (run.run_dir / "result.json").exists()
    assert (run.run_dir / "meta.json").exists()

    evidence_payload = read_json(run.run_dir / "evidence.json")
    assert evidence_payload[0]["id"] == "EV-0001"
    prompt_text = (run.run_dir / "prompt.txt").read_text(encoding="utf-8")
    assert "EV-0001" in prompt_text
    assert "BuggyService.java" in prompt_text

    llm_payload = read_json(run.run_dir / "llm_response.json")
    assert len(llm_payload) == 1
    assert llm_payload[0]["stage"] == "initial"
    assert llm_payload[0]["status"] == "ok"
    assert llm_payload[0]["attempts"][0]["ok"] is True

    result_payload = read_json(run.run_dir / "result.json")
    assert result_payload["review_result"]["verdicts"][0]["evidence_id"] == "EV-0001"
    assert result_payload["validation_report"]["complete"] is True
    assert result_payload["retries"]["semantic_retried"] is False
    assert result_payload["retries"]["semantic_retry_count"] == 0

    meta_payload = read_json(run.run_dir / "meta.json")
    assert meta_payload["requested_model"] == "deepseek-flash"
    assert meta_payload["snapshot_date"] == "2026-12-15"
    assert meta_payload["evidence_ids"] == ["EV-0001"]
    assert meta_payload["diff"] is None
    assert not (run.run_dir / "diff.json").exists()


def test_semantic_retry_once_on_missing_verdict(tmp_path):
    first = missing_verdict_result()
    llm = FakeLLM([first, valid_result()])

    run = review_file(
        SAMPLE, llm=llm, scan_fn=lambda target: [fake_finding()],
        runs_root=tmp_path,
    )

    assert len(llm.calls) == 2
    assert llm.calls[0]["stage"] == "initial"
    assert llm.calls[1]["stage"] == "semantic_retry"
    assert "C1" in (llm.calls[1]["feedback"] or "")
    assert llm.calls[1]["previous"] == first
    assert run.report.complete is True
    assert run.semantic_retry_count == 1
    assert (run.run_dir / "prompt_retry.txt").exists()
    retry_prompt = (run.run_dir / "prompt_retry.txt").read_text(encoding="utf-8")
    assert "C1" in retry_prompt

    result_payload = read_json(run.run_dir / "result.json")
    assert result_payload["retries"]["semantic_retried"] is True
    assert result_payload["retries"]["semantic_retry_count"] == 1
    assert result_payload["initial_validation_report"]["missing_verdict_ids"] == ["EV-0001"]
    assert result_payload["validation_report"]["complete"] is True


def test_semantic_retry_is_at_most_once(tmp_path):
    llm = FakeLLM([missing_verdict_result(), missing_verdict_result()])

    run = review_file(
        SAMPLE, llm=llm, scan_fn=lambda target: [fake_finding()],
        runs_root=tmp_path,
    )

    assert len(llm.calls) == 2
    assert run.semantic_retry_count == 1
    assert run.report.complete is False
    assert run.report.needs_retry is True
    result_payload = read_json(run.run_dir / "result.json")
    assert result_payload["validation_report"]["complete"] is False


def test_c2_only_drop_does_not_trigger_semantic_retry(tmp_path):
    bad_line = ReviewResult(
        summary="行号越界",
        verdicts=[Verdict(evidence_id="EV-0001", verdict="confirmed", reason="命中")],
        findings=[ReviewFinding(
            evidence_ids=["EV-0001"], severity="high", line=999,
            quote="anything", title="标题", reason="原因", suggestion="建议")],
    )
    llm = FakeLLM([bad_line])

    run = review_file(
        SAMPLE, llm=llm, scan_fn=lambda target: [fake_finding()],
        runs_root=tmp_path,
    )

    assert len(llm.calls) == 1
    assert run.report.needs_retry is False
    assert run.report.complete is False
    assert run.result.findings == []


def test_review_writes_raw_semgrep_json_and_provenance(monkeypatch, tmp_path):
    from app import review as review_module

    raw_payload = {
        "version": "1.189.0",
        "results": [{"check_id": "rules.x"}],
        "errors": [],
    }
    monkeypatch.setenv("DISABLED_RULE_IDS", "")
    monkeypatch.setattr(
        review_module, "scan_with_raw",
        lambda target, **kwargs: ([fake_finding()], raw_payload),
    )
    monkeypatch.setattr(review_module, "rules_commit", lambda: "abc123")

    run = review_file(
        SAMPLE, llm=FakeLLM([valid_result()]),
        runs_root=tmp_path / "runs",
    )

    assert (run.run_dir / "semgrep_raw.json").exists()
    raw_copy = tmp_path / "raw" / f"{run.run_id}.json"
    assert raw_copy.exists()
    meta = read_json(run.run_dir / "meta.json")
    assert meta["semgrep_version"] == "1.189.0"
    assert meta["rule_commit"] == "abc123"
    assert meta["raw_output_path"] == str(raw_copy)
    assert meta["disabled_rule_ids"] == []
    assert meta["prompt_source"] == {
        "windowed": False,
        "kept_lines": meta["total_lines"],
        "omitted_lines": 0,
    }


def test_review_rule_switch_filters_injected_findings(monkeypatch, tmp_path):
    monkeypatch.setenv("DISABLED_RULE_IDS", "")
    finding = fake_finding()
    hidden = Finding(
        rule_id="java-hardcoded-secret",
        path=SAMPLE,
        start_line=7,
        end_line=7,
        message="hidden",
        severity="ERROR",
        cwe="CWE-798",
        raw={},
    )
    run = review_file(
        SAMPLE, llm=FakeLLM([valid_result()]),
        scan_fn=lambda target: [finding, hidden],
        disabled_rule_ids=["java-hardcoded-secret"],
        runs_root=tmp_path,
    )
    assert run.evidence_count == 1
    meta = read_json(run.run_dir / "meta.json")
    assert meta["evidence_ids"] == ["EV-0001"]
    assert meta["disabled_rule_ids"] == ["java-hardcoded-secret"]

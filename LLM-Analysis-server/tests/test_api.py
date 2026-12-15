from __future__ import annotations

import os
import shutil
import tempfile
import json
from pathlib import Path

import pytest

# Configure a throwaway data directory before importing the application.
_TMP_DIR = Path(tempfile.mkdtemp(prefix="llm-analysis-test-"))
os.environ["LLM_ANALYSIS_DATA_DIR"] = str(_TMP_DIR)

from fastapi.testclient import TestClient  # noqa: E402

from app.core.database import engine  # noqa: E402
from app.main import app  # noqa: E402
from app.services import eval_service, review_service  # noqa: E402
from app.services.core_bridge import load_core  # noqa: E402


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as test_client:
        yield test_client
    engine.dispose()
    shutil.rmtree(_TMP_DIR, ignore_errors=True)


def test_health(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["core_available"] is True


def test_create_review_by_path(client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    java_file = tmp_path / "Demo.java"
    java_file.write_text("class Demo { void run() {} }\n", encoding="utf-8")
    captured: dict[str, str] = {}

    def fake_run(task_id: str) -> None:
        captured["task_id"] = task_id
        review_service.update_task_fields(task_id, status="completed", run_id="fake-run")

    monkeypatch.setattr(review_service, "run_review_task", fake_run)

    response = client.post("/api/review", json={"path": str(java_file)})
    assert response.status_code == 202
    task_id = response.json()["task_id"]

    detail = client.get(f"/api/review/{task_id}")
    assert detail.status_code == 200
    assert detail.json()["status"] == "completed"
    assert captured["task_id"] == task_id
    assert client.get(f"/api/review/{task_id}/source").text.startswith("class Demo")
    assert client.get(f"/api/evidence/{task_id}").json() == []


def test_create_review_by_upload(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(task_id: str) -> None:
        review_service.update_task_fields(task_id, status="completed")

    monkeypatch.setattr(review_service, "run_review_task", fake_run)

    response = client.post(
        "/api/review",
        files={"file": ("Sample.java", b"class Sample {}\n", "text/x-java-source")},
    )
    assert response.status_code == 202
    body = response.json()
    assert body["filename"] == "Sample.java"
    assert client.get(f"/api/review/{body['task_id']}").json()["source_kind"] == "upload"


def test_reject_non_java(client: TestClient) -> None:
    response = client.post(
        "/api/review",
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert response.status_code == 400


def test_list_reviews(client: TestClient) -> None:
    response = client.get("/api/reviews")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] >= 2
    assert len(body["items"]) >= 2


def test_directory_path_creates_batch_and_persists_rule_switch(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root = tmp_path / "batch"
    (root / "sub").mkdir(parents=True)
    (root / "A.java").write_text("class A {}\n", encoding="utf-8")
    (root / "sub" / "B.java").write_text("class B {}\n", encoding="utf-8")
    (root / "target").mkdir()
    (root / "target" / "Skip.java").write_text("class Skip {}\n", encoding="utf-8")
    (root / "notes.txt").write_text("notes", encoding="utf-8")
    completed: list[str] = []

    def fake_run(task_id: str) -> None:
        completed.append(task_id)
        review_service.update_task_fields(task_id, status="completed")

    monkeypatch.setattr(review_service, "run_review_task", fake_run)

    response = client.post(
        "/api/review",
        json={
            "path": str(root),
            "disabled_rule_ids": ["java-hardcoded-secret", "rules.java-empty-catch"],
        },
    )
    assert response.status_code == 202
    body = response.json()
    assert body["total"] == 2
    assert body["batch_id"]
    assert len(body["task_ids"]) == 2
    assert sorted(completed) == sorted(body["task_ids"])

    listing = client.get("/api/reviews", params={"batch_id": body["batch_id"]}).json()
    assert listing["total"] == 2
    assert all(item["batch_id"] == body["batch_id"] for item in listing["items"])

    detail = client.get(f"/api/review/{body['task_id']}").json()
    assert detail["disabled_rule_ids"] == ["java-hardcoded-secret", "rules.java-empty-catch"]


def test_directory_batch_rejects_rule_switch_limit_and_non_java_path(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from app.core.config import settings

    root = tmp_path / "many"
    root.mkdir()
    for name in ("A.java", "B.java"):
        (root / name).write_text("class X {}\n", encoding="utf-8")
    monkeypatch.setattr(settings, "batch_max_files", 1)
    response = client.post("/api/review", json={"path": str(root)})
    assert response.status_code == 400
    assert "超过上限" in response.json()["detail"]

    notes = tmp_path / "notes.txt"
    notes.write_text("hi", encoding="utf-8")
    response = client.post("/api/review", json={"path": str(notes)})
    assert response.status_code == 400


def test_eval_requires_ground_truth(client: TestClient) -> None:
    response = client.post("/api/eval/run", json={})
    assert response.status_code == 400


def test_eval_batch_records_samples_and_resumes(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    csv_path = tmp_path / "expectedresults.csv"
    csv_path.write_text(
        "Bench1,pathtraver,true,89\nBench2,sqlinjection,false,89\n",
        encoding="utf-8",
    )
    source_root = tmp_path / "owasp"
    source_root.mkdir()
    core = load_core()

    def make_evaluation(gt):
        if gt.sample_id == "Bench2" and make_evaluation.fail_bench2:
            raise RuntimeError("boom")
        predictions = []
        if gt.defects:
            defect = gt.defects[0]
            predictions.append(core.metrics.Prediction(
                cwe=defect.cwe,
                line=10,
                file=gt.file,
            ))
        return core.metrics.evaluate_sample(gt, predictions, mode="B1")

    make_evaluation.fail_bench2 = True  # type: ignore[attr-defined]
    calls: list[str] = []

    def fake_evaluate(gt, **kwargs):
        calls.append(gt.sample_id)
        return make_evaluation(gt)

    monkeypatch.setattr(eval_service, "run_core_eval_sample", fake_evaluate)

    response = client.post(
        "/api/eval/run",
        json={
            "mode": "B1",
            "ground_truth_path": str(csv_path),
            "source_root": str(source_root),
            "concurrency": 2,
        },
    )
    assert response.status_code == 202
    eval_id = response.json()["id"]
    assert response.json()["total_samples"] == 2

    detail = client.get(f"/api/eval/{eval_id}").json()
    assert detail["status"] == "completed"
    assert detail["completed_samples"] == 1
    assert detail["failed_samples"] == 1
    assert detail["csv_available"] is True
    assert "1 个样本失败" in detail["error"]
    assert detail["metrics"]["recall"] == 1.0

    samples = client.get(f"/api/eval/{eval_id}/samples").json()
    assert samples["total"] == 2
    statuses = {item["sample_id"]: item["status"] for item in samples["items"]}
    assert statuses == {"Bench1": "completed", "Bench2": "failed"}

    csv_response = client.get(f"/api/eval/{eval_id}/csv")
    assert csv_response.status_code == 200
    assert "Bench1" in csv_response.text
    assert "__aggregate__" in csv_response.text

    make_evaluation.fail_bench2 = False  # type: ignore[attr-defined]
    calls.clear()
    resume = client.post(f"/api/eval/{eval_id}/resume")
    assert resume.status_code == 200
    detail_after = client.get(f"/api/eval/{eval_id}").json()
    assert detail_after["completed_samples"] == 2
    assert detail_after["failed_samples"] == 0
    assert detail_after["error"] is None
    assert calls == ["Bench2"]


def test_tier_b_service_records_result(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    java_file = tmp_path / "Demo.java"
    java_file.write_text("class Demo { void run() {} }\n", encoding="utf-8")
    task = review_service.create_path_task(str(java_file))

    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "tier_b.json").write_text(
        json.dumps({
            "status": "completed",
            "observations": [
                {"severity": "medium", "cwe": "CWE-369", "title": "t", "reason": "r"}
            ],
        }),
        encoding="utf-8",
    )
    review_service.update_task_fields(task.id, status="completed", run_dir=str(run_dir))

    class FakeResult:
        request_model = "deepseek-flash"
        requested_model = "deepseek-flash"

        def __init__(self) -> None:
            self.run_dir = run_dir

    monkeypatch.setattr(review_service, "run_core_tier_b", lambda _run_dir: FakeResult())
    review_service.run_tier_b_task(task.id)

    detail = client.get(f"/api/review/{task.id}").json()
    assert detail["status"] == "completed"
    assert detail["tier_b_status"] == "completed"
    assert detail["tier_b_model"] == "deepseek-flash"
    assert detail["tier_b"]["observations"][0]["cwe"] == "CWE-369"


def test_tier_b_skipped_when_tier_a_incomplete(client: TestClient) -> None:
    java_file = Path(tempfile.mkdtemp(prefix="llm-analysis-b-")) / "B.java"
    java_file.write_text("class B {}\n", encoding="utf-8")
    task = review_service.create_path_task(str(java_file))
    review_service.run_tier_b_task(task.id)
    detail = client.get(f"/api/review/{task.id}").json()
    assert detail["tier_b_status"] == "failed"
    assert "Tier A 未完成" in detail["tier_b_error"]


def test_replay_loads_cached_artifacts_without_running_pipeline(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from app.core.config import settings

    source = tmp_path / "Demo.java"
    source.write_text("class Demo {}\n", encoding="utf-8")
    run_dir = tmp_path / "core" / "data" / "runs" / "run-123"
    run_dir.mkdir(parents=True)
    evidence = [{
        "id": "EV-0001",
        "rule_id": "demo-rule",
        "severity": "HIGH",
        "cwe": "CWE-89",
        "file": "Demo.java",
        "start_line": 1,
        "end_line": 1,
        "snippet": "class Demo {}",
        "message": "demo",
        "fingerprint": "abc",
    }]
    result_payload = {
        "run_id": "run-123",
        "file": "Demo.java",
        "requested_model": "deepseek-flash",
        "review_result": {
            "summary": "cached",
            "verdicts": [{"evidence_id": "EV-0001", "verdict": "confirmed", "reason": "ok"}],
            "findings": [{
                "evidence_ids": ["EV-0001"],
                "severity": "HIGH",
                "line": 1,
                "quote": "class Demo {}",
                "title": "demo",
                "reason": "r",
                "suggestion": "s",
            }],
        },
        "validation_report": {"complete": True, "needs_retry": False},
    }
    meta = {
        "run_id": "run-123",
        "file": "Demo.java",
        "source_path": str(source),
        "requested_model": "deepseek-flash",
    }
    (run_dir / "evidence.json").write_text(json.dumps(evidence), encoding="utf-8")
    (run_dir / "result.json").write_text(json.dumps(result_payload), encoding="utf-8")
    (run_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    (run_dir / "tier_b.json").write_text(
        json.dumps({
            "status": "completed",
            "requested_model": "deepseek-flash",
            "elapsed_ms": 12,
            "observations": [{"severity": "medium", "cwe": "CWE-369", "title": "t", "reason": "r"}],
        }),
        encoding="utf-8",
    )

    def forbidden(*_args, **_kwargs):
        raise AssertionError("缓存回放不应调用扫描或模型流水线")

    monkeypatch.setattr(review_service, "run_core_review", forbidden)
    monkeypatch.setattr(review_service, "run_core_tier_b", forbidden)

    # Resolve by absolute run_dir.
    response = client.post("/api/review/replay", json={"run_dir": str(run_dir)})
    assert response.status_code == 201
    body = response.json()
    assert body["replay"] is True
    assert body["status"] == "completed"
    assert body["source_kind"] == "replay"
    assert body["finding_count"] == 1
    assert body["result"]["summary"] == "cached"
    assert body["evidence"][0]["id"] == "EV-0001"
    assert body["tier_b"]["observations"][0]["cwe"] == "CWE-369"
    replay_id = body["id"]
    assert client.get(f"/api/review/{replay_id}/source").text.startswith("class Demo")

    # Resolve by run_id under settings.core_root/data/runs.
    monkeypatch.setattr(settings, "core_root", tmp_path / "core")
    by_id = client.post("/api/review/replay", json={"run_id": "run-123"})
    assert by_id.status_code == 201
    assert by_id.json()["meta"]["run_id"] == "run-123"

    missing = tmp_path / "core" / "data" / "runs" / "broken"
    missing.mkdir()
    (missing / "result.json").write_text("{}", encoding="utf-8")
    assert client.post("/api/review/replay", json={"run_id": "broken"}).status_code == 404
    assert client.post("/api/review/replay", json={}).status_code == 400
    assert client.post("/api/review/replay", json={"run_id": "no-such"}).status_code == 404

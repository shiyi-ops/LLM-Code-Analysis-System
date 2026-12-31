from __future__ import annotations

import os
import shutil
import subprocess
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


DIFF_BATCH_PATCH = """diff --git a/src/Demo.java b/src/Demo.java
--- a/src/Demo.java
+++ b/src/Demo.java
@@ -1,2 +1,3 @@
 class Demo {
+    void run() {}
 }
diff --git a/README.md b/README.md
--- a/README.md
+++ b/README.md
@@ -1 +1,2 @@
 readme
+more
diff --git a/src/Other.java b/src/Other.java
--- a/src/Other.java
+++ b/src/Other.java
@@ -1 +1,2 @@
 class Other {}
+// changed
"""

DIFF_SINGLE_PATCH = """diff --git a/src/Demo.java b/src/Demo.java
--- a/src/Demo.java
+++ b/src/Demo.java
@@ -1,2 +1,3 @@
 class Demo {
+    void run() {}
 }
"""


def _make_diff_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "Demo.java").write_text("class Demo {\n}\n", encoding="utf-8")
    (repo / "src" / "Other.java").write_text("class Other {}\n", encoding="utf-8")
    (repo / "README.md").write_text("readme\n", encoding="utf-8")
    return repo


def test_diff_review_by_text_creates_batch_and_entries(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from sqlmodel import Session

    from app.models.review import ReviewTask

    repo = _make_diff_repo(tmp_path)
    started: list[str] = []

    def fake_run(task_id: str) -> None:
        started.append(task_id)
        review_service.update_task_fields(task_id, status="completed")

    monkeypatch.setattr(review_service, "run_review_task", fake_run)

    response = client.post(
        "/api/review",
        json={
            "diff_text": DIFF_BATCH_PATCH,
            "repo_root": str(repo),
            "diff_context_lines": 2,
            "disabled_rule_ids": ["R2", "R1", "R1"],
        },
    )
    assert response.status_code == 202
    body = response.json()
    assert body["total"] == 2
    assert body["filename"] == "Demo.java"
    assert body["batch_id"]
    assert len(body["task_ids"]) == 2
    assert sorted(started) == sorted(body["task_ids"])
    entries = body["entries"]
    assert [entry["path"] for entry in entries] == [
        "src/Demo.java", "README.md", "src/Other.java"]
    assert [entry["status"] for entry in entries] == [
        "reviewed", "skipped", "reviewed"]
    assert entries[1]["reason"] == "not_java"
    assert entries[0]["task_id"] == body["task_ids"][0]
    assert entries[2]["task_id"] == body["task_ids"][1]
    assert entries[1]["task_id"] is None

    detail = client.get(f"/api/review/{body['task_ids'][0]}").json()
    assert detail["status"] == "completed"
    assert detail["filename"] == "Demo.java"
    assert detail["review_mode"] == "diff"
    assert detail["repo_root"] == str(repo.resolve())
    assert detail["disabled_rule_ids"] == ["R1", "R2"]

    with Session(engine) as session:
        task = session.get(ReviewTask, body["task_ids"][0])
        assert task is not None
        assert task.source_path == str((repo / "src" / "Demo.java").resolve())
        assert task.diff_context_lines == 2
        assert task.diff_base is None
        assert task.diff_head is None
        assert task.diff_patch_path is not None
        assert Path(task.diff_patch_path).read_text(encoding="utf-8") == DIFF_BATCH_PATCH
        assert task.diff_json["path"] == "src/Demo.java"


def test_diff_review_multipart_upload_with_single_target(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from sqlmodel import Session

    from app.models.review import ReviewTask

    repo = _make_diff_repo(tmp_path)
    started: list[str] = []

    def fake_run(task_id: str) -> None:
        started.append(task_id)
        review_service.update_task_fields(task_id, status="completed")

    monkeypatch.setattr(review_service, "run_review_task", fake_run)

    response = client.post(
        "/api/review",
        data={
            "repo_root": str(repo),
            "path": "src/Demo.java",
            "diff_context_lines": "2",
            "disabled_rule_ids": "R2,R1",
        },
        files={
            "diff": ("change.patch", DIFF_SINGLE_PATCH.encode("utf-8"), "text/x-diff"),
        },
    )
    assert response.status_code == 202
    body = response.json()
    assert body["total"] == 1
    assert body["batch_id"] is None
    assert body["filename"] == "Demo.java"
    assert body["entries"] == [{
        "path": "src/Demo.java",
        "status": "reviewed",
        "reason": None,
        "task_id": body["task_id"],
        "error": None,
    }]
    assert started == [body["task_id"]]
    detail = client.get(f"/api/review/{body['task_id']}").json()
    assert detail["review_mode"] == "diff"
    assert detail["repo_root"] == str(repo.resolve())
    assert detail["disabled_rule_ids"] == ["R1", "R2"]

    with Session(engine) as session:
        task = session.get(ReviewTask, body["task_id"])
        assert task is not None
        assert task.diff_context_lines == 2
        assert task.diff_patch_path is not None
        assert Path(task.diff_patch_path).name.endswith(".patch")
        assert Path(task.diff_patch_path).read_text(encoding="utf-8") == DIFF_SINGLE_PATCH
        assert task.source_path == str((repo / "src" / "Demo.java").resolve())

    # The JSON path form also accepts an absolute single-file target.
    absolute = client.post(
        "/api/review",
        json={
            "diff_text": DIFF_SINGLE_PATCH,
            "repo_root": str(repo),
            "path": str(repo / "src" / "Demo.java"),
        },
    )
    assert absolute.status_code == 202
    assert absolute.json()["batch_id"] is None
    assert absolute.json()["entries"][0]["status"] == "reviewed"


def test_diff_review_by_git_base_and_head(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from sqlmodel import Session

    from app.models.review import ReviewTask

    repo = tmp_path / "gitrepo"
    (repo / "src").mkdir(parents=True)
    source = repo / "src" / "Demo.java"
    source.write_text("class Demo {\n}\n", encoding="utf-8")

    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-C", str(repo), *args],
            check=True,
            capture_output=True,
            text=True,
        )

    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True, text=True)
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    git("add", ".")
    git("commit", "-m", "init")
    source.write_text("class Demo {\n    void run() {}\n}\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "change")

    def fake_run(task_id: str) -> None:
        review_service.update_task_fields(task_id, status="completed")

    monkeypatch.setattr(review_service, "run_review_task", fake_run)

    response = client.post(
        "/api/review",
        json={"repo_root": str(repo), "base": "HEAD~1", "head": "HEAD"},
    )
    assert response.status_code == 202
    body = response.json()
    assert body["total"] == 1
    assert body["entries"] == [{
        "path": "src/Demo.java",
        "status": "reviewed",
        "reason": None,
        "task_id": body["task_id"],
        "error": None,
    }]
    with Session(engine) as session:
        task = session.get(ReviewTask, body["task_id"])
        assert task is not None
        assert task.review_mode == "diff"
        assert task.diff_base == "HEAD~1"
        assert task.diff_head == "HEAD"
        assert task.diff_patch_path is not None
        patch_text = Path(task.diff_patch_path).read_text(encoding="utf-8")
        assert "+    void run() {}" in patch_text
        assert isinstance(task.diff_json, dict)
        assert task.diff_json["path"] == "src/Demo.java"


def test_review_patch_endpoint(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root = _make_diff_repo(tmp_path)

    def fake_run(task_id: str) -> None:
        review_service.update_task_fields(task_id, status="completed")

    monkeypatch.setattr(review_service, "run_review_task", fake_run)
    response = client.post(
        "/api/review",
        json={"diff_text": DIFF_SINGLE_PATCH, "repo_root": str(root)},
    )
    assert response.status_code == 202
    task_id = response.json()["task_id"]

    patch_response = client.get(f"/api/review/{task_id}/patch")
    assert patch_response.status_code == 200
    assert patch_response.text == DIFF_SINGLE_PATCH
    assert patch_response.headers["content-type"].startswith("text/plain")

    java_file = root / "src" / "Demo.java"
    full_response = client.post("/api/review", json={"path": str(java_file)})
    assert full_response.status_code == 202
    full_id = full_response.json()["task_id"]
    assert client.get(f"/api/review/{full_id}/patch").status_code == 400
    assert client.get("/api/review/not-a-task/patch").status_code == 404


def test_diff_review_rejects_validation_errors(
    client: TestClient,
    tmp_path: Path,
) -> None:
    repo = _make_diff_repo(tmp_path)
    bad_hunk = (
        "diff --git a/src/Demo.java b/src/Demo.java\n"
        "--- a/src/Demo.java\n"
        "+++ b/src/Demo.java\n"
        "@@ -1 +1 @@\n"
        "badline\n"
    )
    cases: list[tuple[dict[str, object], int]] = [
        ({}, 400),
        ({"diff_text": "   "}, 400),
        ({"diff_text": 123}, 400),
        ({"diff_text": DIFF_SINGLE_PATCH, "base": "HEAD~1"}, 400),
        ({"base": "HEAD~1"}, 400),
        ({"diff_text": DIFF_SINGLE_PATCH, "base": "HEAD~1", "head": "HEAD"}, 400),
        ({"repo_root": str(repo)}, 400),
        ({"diff_text": DIFF_SINGLE_PATCH, "repo_root": str(tmp_path / "missing")}, 404),
        ({"diff_text": DIFF_SINGLE_PATCH, "repo_root": str(repo), "diff_context_lines": -1}, 400),
        ({"diff_text": DIFF_SINGLE_PATCH, "repo_root": str(repo), "diff_context_lines": True}, 400),
        ({"diff_text": DIFF_SINGLE_PATCH, "repo_root": str(repo), "diff_context_lines": 1.5}, 400),
        ({"diff_text": DIFF_SINGLE_PATCH, "repo_root": str(repo), "diff_context_lines": "x"}, 400),
        ({"diff_text": bad_hunk, "repo_root": str(repo)}, 400),
        ({"diff_text": DIFF_SINGLE_PATCH, "repo_root": 123}, 400),
        ({"diff_text": DIFF_SINGLE_PATCH, "repo_root": str(repo), "path": "src"}, 400),
        ({"diff_text": DIFF_SINGLE_PATCH, "repo_root": str(repo), "path": "src/Other.java"}, 400),
        ({"diff_text": "no diff headers here", "repo_root": str(repo)}, 400),
    ]
    for payload, expected in cases:
        response = client.post("/api/review", json=payload)
        assert response.status_code == expected, (payload, response.text)

    # Non-diff file upload + diff source is rejected in v1.
    conflict = client.post(
        "/api/review",
        data={"repo_root": str(repo)},
        files={
            "file": ("Demo.java", b"class Demo {}\n", "text/x-java-source"),
            "diff": ("change.patch", DIFF_SINGLE_PATCH.encode("utf-8"), "text/x-diff"),
        },
    )
    assert conflict.status_code == 400
    assert "暂不支持" in conflict.json()["detail"]

    # Single-file mode also rejects skipped / missing targets.
    readme_target = client.post(
        "/api/review",
        json={"diff_text": DIFF_BATCH_PATCH, "repo_root": str(repo), "path": "README.md"},
    )
    assert readme_target.status_code == 400
    assert "没有可审查" in readme_target.json()["detail"]

    missing_patch = (
        "diff --git a/src/New.java b/src/New.java\n"
        "--- /dev/null\n"
        "+++ b/src/New.java\n"
        "@@ -0,0 +1 @@\n"
        "+class New {}\n"
    )
    missing_file = client.post(
        "/api/review",
        json={
            "diff_text": missing_patch,
            "repo_root": str(repo),
            "path": "src/New.java",
        },
    )
    assert missing_file.status_code == 404

    # No reviewable Java files in a batch diff.
    no_java = client.post(
        "/api/review",
        json={
            "diff_text": (
                "diff --git a/README.md b/README.md\n"
                "--- a/README.md\n"
                "+++ b/README.md\n"
                "@@ -1 +1,2 @@\n"
                " readme\n"
                "+more\n"
            ),
            "repo_root": str(repo),
        },
    )
    assert no_java.status_code == 400
    assert "没有可审查" in no_java.json()["detail"]


def test_diff_review_rejects_oversized_and_invalid_uploads(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from app.core.config import settings

    repo = _make_diff_repo(tmp_path)
    data = {"repo_root": str(repo)}

    monkeypatch.setattr(settings, "max_diff_mb", 0)
    too_big = client.post(
        "/api/review",
        json={"diff_text": DIFF_SINGLE_PATCH, "repo_root": str(repo)},
    )
    assert too_big.status_code == 413
    upload_too_big = client.post(
        "/api/review",
        data=data,
        files={"diff": ("a.patch", DIFF_SINGLE_PATCH.encode("utf-8"), "text/x-diff")},
    )
    assert upload_too_big.status_code == 413
    monkeypatch.setattr(settings, "max_diff_mb", 10)

    bad_utf8 = client.post(
        "/api/review",
        data=data,
        files={"diff": ("a.patch", b"\xff\xfe", "text/x-diff")},
    )
    assert bad_utf8.status_code == 400
    assert "UTF-8" in bad_utf8.json()["detail"]

    empty_upload = client.post(
        "/api/review",
        data=data,
        files={"diff": ("a.patch", b"", "text/x-diff")},
    )
    assert empty_upload.status_code == 400
    assert "diff 文件内容为空" in empty_upload.json()["detail"]


def test_diff_review_schedules_tier_a_and_tier_b(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repo = _make_diff_repo(tmp_path)
    tier_a: list[str] = []
    tier_b: list[str] = []

    def fake_run(task_id: str) -> None:
        tier_a.append(task_id)
        review_service.update_task_fields(
            task_id, status="completed", run_id="fake-diff"
        )

    def fake_tier_b(task_id: str) -> None:
        tier_b.append(task_id)

    monkeypatch.setattr(review_service, "run_review_task", fake_run)
    monkeypatch.setattr(review_service, "run_tier_b_task", fake_tier_b)

    response = client.post(
        "/api/review",
        json={"diff_text": DIFF_BATCH_PATCH, "repo_root": str(repo)},
    )
    assert response.status_code == 202
    body = response.json()
    task_ids = [
        entry["task_id"]
        for entry in body["entries"]
        if entry["status"] == "reviewed"
    ]
    assert len(task_ids) == 2
    assert tier_a == task_ids
    assert tier_b == task_ids


def test_replay_diff_run_preserves_mode_and_artifacts(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    source = tmp_path / "Demo.java"
    source.write_text("class Demo {\\n}\\n", encoding="utf-8")
    run_dir = tmp_path / "diff-run"
    run_dir.mkdir()
    evidence = [{
        "id": "EV-0001",
        "rule_id": "demo-rule",
        "severity": "HIGH",
        "cwe": "CWE-89",
        "file": "src/Demo.java",
        "start_line": 2,
        "end_line": 2,
        "snippet": "void run() {}",
        "message": "demo",
        "fingerprint": "abc",
    }]
    result_payload = {
        "run_id": "diff-run",
        "file": "src/Demo.java",
        "requested_model": "deepseek-flash",
        "review_result": {
            "summary": "cached diff",
            "verdicts": [
                {"evidence_id": "EV-0001", "verdict": "confirmed", "reason": "ok"}
            ],
            "findings": [{
                "evidence_ids": ["EV-0001"],
                "severity": "HIGH",
                "line": 2,
                "quote": "void run() {}",
                "title": "demo",
                "reason": "r",
                "suggestion": "s",
            }],
        },
        "validation_report": {"complete": True, "needs_retry": False},
    }
    meta = {
        "run_id": "diff-run",
        "file": "src/Demo.java",
        "source_path": str(source),
        "requested_model": "deepseek-flash",
        "diff": {
            "path": "src/Demo.java",
            "status": "modified",
            "added_line_count": 1,
            "added_ranges": [[2, 2]],
            "context_lines": 1,
            "raw_finding_count": 1,
            "kept_finding_count": 1,
            "dropped_finding_count": 0,
        },
    }
    diff_payload = {
        "path": "src/Demo.java",
        "old_path": None,
        "status": "modified",
        "added_lines": [2],
        "removed_lines": [],
        "is_binary": False,
        "context_lines": 1,
        "hunks": [{
            "old_start": 1,
            "new_start": 1,
            "lines": [" class Demo {", "+    void run() {}", " }"],
        }],
    }
    (run_dir / "evidence.json").write_text(json.dumps(evidence), encoding="utf-8")
    (run_dir / "result.json").write_text(json.dumps(result_payload), encoding="utf-8")
    (run_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    (run_dir / "diff.json").write_text(json.dumps(diff_payload), encoding="utf-8")

    def forbidden(*_args, **_kwargs):
        raise AssertionError("缓存回放不应调用扫描或模型流水线")

    monkeypatch.setattr(review_service, "run_core_review", forbidden)
    monkeypatch.setattr(review_service, "run_core_tier_b", forbidden)

    response = client.post("/api/review/replay", json={"run_dir": str(run_dir)})
    assert response.status_code == 201
    body = response.json()
    assert body["review_mode"] == "diff"
    assert body["replay"] is True
    assert body["meta"]["diff"]["path"] == "src/Demo.java"
    assert body["meta"]["diff"]["context_lines"] == 1
    assert body["evidence"][0]["id"] == "EV-0001"
    assert "diff.json" in body["artifacts"]
    artifact = client.get(f"/api/review/{body['id']}/artifacts/diff.json")
    assert artifact.status_code == 200
    assert artifact.json()["added_lines"] == [2]


def test_diff_repo_root_allowlist(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from app.core.config import settings

    allowed_root = tmp_path / "allowed"
    repo = _make_diff_repo(allowed_root)          # allowed_root/repo
    outside_repo = _make_diff_repo(tmp_path / "outside")  # outside/repo

    monkeypatch.setattr(
        settings, "repo_root_allowlist", [allowed_root.resolve()]
    )

    def fake_run(task_id: str) -> None:
        review_service.update_task_fields(task_id, status="completed")

    def fake_tier_b(task_id: str) -> None:
        return None

    monkeypatch.setattr(review_service, "run_review_task", fake_run)
    monkeypatch.setattr(review_service, "run_tier_b_task", fake_tier_b)

    allowed = client.post(
        "/api/review",
        json={"diff_text": DIFF_SINGLE_PATCH, "repo_root": str(repo)},
    )
    assert allowed.status_code == 202, allowed.text

    denied = client.post(
        "/api/review",
        json={"diff_text": DIFF_SINGLE_PATCH, "repo_root": str(outside_repo)},
    )
    assert denied.status_code == 403
    assert "白名单" in denied.json()["detail"]

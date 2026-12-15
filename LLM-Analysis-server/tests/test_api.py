from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

# Configure a throwaway data directory before importing the application.
_TMP_DIR = Path(tempfile.mkdtemp(prefix="llm-analysis-test-"))
os.environ["LLM_ANALYSIS_DATA_DIR"] = str(_TMP_DIR)

from fastapi.testclient import TestClient  # noqa: E402

from app.core.database import engine  # noqa: E402
from app.main import app  # noqa: E402
from app.services import review_service  # noqa: E402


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


def test_eval_is_reserved(client: TestClient) -> None:
    response = client.post("/api/eval/run", json={})
    assert response.status_code == 501

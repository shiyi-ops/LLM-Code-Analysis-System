#!/usr/bin/env python3
"""End-to-end check for the server-side diff review flow.

Default (offline) mode starts the FastAPI app in-process with TestClient and a
stubbed core runner, so it exercises every layer of our server (request
parsing, task creation, background execution, artifact persistence, patch
storage, history) without Semgrep or an LLM.

Use ``--base-url http://127.0.0.1:8000`` against a running server to run the
same assertions against the real core pipeline (Semgrep + model).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from types import SimpleNamespace

SERVER_ROOT = Path(__file__).resolve().parents[1]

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


def _make_repo(root: Path) -> Path:
    repo = root / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "Demo.java").write_text(
        "class Demo {\n    void run() {}\n}\n", encoding="utf-8")
    (repo / "src" / "Other.java").write_text(
        "class Other {}\n// changed\n", encoding="utf-8")
    (repo / "README.md").write_text("readme\nmore\n", encoding="utf-8")
    return repo


def _ranges(lines: list[int]) -> list[list[int]]:
    ranges: list[list[int]] = []
    for line in sorted(lines):
        if ranges and line == ranges[-1][1] + 1:
            ranges[-1][1] = line
        else:
            ranges.append([line, line])
    return ranges


def _check_detail(
    detail: dict,
    *,
    repo: Path,
    diff_text: str,
    context_lines: int,
    rel_path: str,
    added_lines: list[int],
    get_artifact,
    get_patch,
) -> None:
    assert detail["status"] == "completed", detail.get("error")
    assert detail["error"] is None
    assert detail["review_mode"] == "diff"
    assert detail["repo_root"] == str(repo.resolve())
    meta = detail.get("meta") or {}
    diff_meta = meta.get("diff")
    assert isinstance(diff_meta, dict), f"meta.diff is missing: {meta}"
    assert diff_meta["path"] == rel_path
    assert diff_meta["added_line_count"] == len(added_lines)
    assert diff_meta["added_ranges"] == _ranges(added_lines)
    assert diff_meta["context_lines"] == context_lines

    assert "diff.json" in detail["artifacts"], detail["artifacts"]
    artifact_status, artifact_text = get_artifact("diff.json")
    assert artifact_status == 200
    artifact = json.loads(artifact_text)
    assert artifact["file"] == rel_path
    assert artifact["added_lines"] == sorted(added_lines)
    assert artifact["context_lines"] == context_lines

    patch_status, patch_text = get_patch()
    assert patch_status == 200
    assert patch_text == diff_text

    source_status, source_text = get_artifact("__source__")
    assert source_status == 200
    assert source_text == (repo / rel_path).read_text(encoding="utf-8")


def run_offline(timeout: float) -> None:
    with tempfile.TemporaryDirectory(prefix="llm-analysis-diff-e2e-") as tmp:
        base = Path(tmp)
        data_dir = base / "data"
        os.environ["LLM_ANALYSIS_DATA_DIR"] = str(data_dir)
        if str(SERVER_ROOT) not in sys.path:
            sys.path.insert(0, str(SERVER_ROOT))

        from fastapi.testclient import TestClient

        from app.core.database import engine
        from app.main import app
        from app.services import review_service

        repo = _make_repo(base)
        run_counter = {"n": 0}
        original_review = review_service.run_core_review
        original_tier_b = review_service.run_tier_b_task

        def fake_run_core_review(
            target,
            *,
            disabled_rule_ids=None,
            diff=None,
            diff_context_lines=None,
            repo_root=None,
        ):
            assert diff is not None, "offline stub expects a diff task"
            run_counter["n"] += 1
            run_id = f"e2e-{run_counter['n']:02d}"
            run_dir = base / "runs" / run_id
            run_dir.mkdir(parents=True, exist_ok=True)
            root = Path(repo_root) if repo_root else settings_core_root()
            rel = diff.path
            added = sorted(diff.added_lines)
            line = added[0]
            contexts = diff_context_lines if diff_context_lines is not None else 0
            evidence = [{
                "id": "EV-0001",
                "rule_id": "e2e-stub-rule",
                "severity": "HIGH",
                "cwe": "CWE-798",
                "file": rel,
                "start_line": line,
                "end_line": line,
                "snippet": "void run() {}",
                "message": "stub finding",
                "fingerprint": "stub-fp",
            }]
            result_payload = {
                "run_id": run_id,
                "file": rel,
                "requested_model": "e2e-stub",
                "review_result": {
                    "summary": "diff E2E stub result",
                    "verdicts": [{
                        "evidence_id": "EV-0001",
                        "verdict": "confirmed",
                        "reason": "stub",
                    }],
                    "findings": [{
                        "evidence_ids": ["EV-0001"],
                        "severity": "HIGH",
                        "line": line,
                        "quote": "void run() {}",
                        "title": "stub finding",
                        "reason": "stub",
                        "suggestion": "stub",
                        "tier": "A",
                    }],
                },
                "validation_report": {
                    "complete": True,
                    "needs_retry": False,
                },
            }
            meta = {
                "run_id": run_id,
                "file": rel,
                "source_path": str((root / rel).resolve()),
                "requested_model": "e2e-stub",
                "diff": {
                    "path": rel,
                    "status": diff.status,
                    "added_line_count": len(added),
                    "added_ranges": _ranges(added),
                    "context_lines": contexts,
                    "raw_finding_count": 1,
                    "kept_finding_count": 1,
                    "dropped_finding_count": 0,
                },
            }
            diff_payload = {
                "file": rel,
                "old_path": diff.old_path,
                "status": diff.status,
                "added_lines": added,
                "removed_lines": sorted(diff.removed_lines),
                "hunks": [{
                    "old_start": h.old_start,
                    "old_count": h.old_count,
                    "new_start": h.new_start,
                    "new_count": h.new_count,
                } for h in diff.hunks],
                "context_lines": contexts,
                "raw_finding_count": 1,
                "kept_finding_count": 1,
                "dropped_finding_count": 0,
                "dropped_findings": [],
            }
            (run_dir / "evidence.json").write_text(
                json.dumps(evidence, ensure_ascii=False), encoding="utf-8")
            (run_dir / "result.json").write_text(
                json.dumps(result_payload, ensure_ascii=False), encoding="utf-8")
            (run_dir / "meta.json").write_text(
                json.dumps(meta, ensure_ascii=False), encoding="utf-8")
            (run_dir / "diff.json").write_text(
                json.dumps(diff_payload, ensure_ascii=False), encoding="utf-8")
            return SimpleNamespace(
                run_dir=run_dir, run_id=run_id, requested_model="e2e-stub")

        def settings_core_root() -> Path:
            from app.core.config import settings
            return settings.core_root

        def fake_run_tier_b_task(task_id: str) -> None:
            review_service.update_task_fields(
                task_id,
                tier_b_status="completed",
                tier_b_json={"status": "completed", "observations": []},
            )

        review_service.run_core_review = fake_run_core_review
        review_service.run_tier_b_task = fake_run_tier_b_task
        try:
            with TestClient(app) as client:
                response = client.post(
                    "/api/review",
                    json={
                        "diff_text": DIFF_BATCH_PATCH,
                        "repo_root": str(repo),
                        "diff_context_lines": 2,
                        "disabled_rule_ids": ["R2", "R1", "R1"],
                    },
                )
                assert response.status_code == 202, response.text
                body = response.json()
                print(
                    f"[offline] POST /api/review -> 202, "
                    f"batch_id={body['batch_id']}, total={body['total']}")
                assert body["total"] == 2
                entries = body["entries"]
                assert [entry["path"] for entry in entries] == [
                    "src/Demo.java", "README.md", "src/Other.java"]
                assert [entry["status"] for entry in entries] == [
                    "reviewed", "skipped", "reviewed"]
                assert entries[1]["reason"] == "not_java"
                assert body["task_id"] == body["task_ids"][0]
                assert entries[0]["task_id"] == body["task_ids"][0]
                assert entries[2]["task_id"] == body["task_ids"][1]

                expectations = [
                    (body["task_ids"][0], "src/Demo.java", [2]),
                    (body["task_ids"][1], "src/Other.java", [2]),
                ]
                deadline = time.monotonic() + timeout
                details: dict[str, dict] = {}
                for task_id, rel_path, added_lines in expectations:
                    while True:
                        detail = client.get(f"/api/review/{task_id}").json()
                        if detail["status"] in ("completed", "failed"):
                            break
                        if time.monotonic() > deadline:
                            raise AssertionError(
                                f"timeout waiting for {task_id}: "
                                f"{detail['status']}")
                        time.sleep(0.1)
                    details[task_id] = detail

                    def get_artifact(name: str, task_id=task_id):
                        if name == "__source__":
                            item = client.get(f"/api/review/{task_id}/source")
                        else:
                            item = client.get(
                                f"/api/review/{task_id}/artifacts/{name}")
                        return item.status_code, item.text

                    def get_patch(task_id=task_id):
                        item = client.get(f"/api/review/{task_id}/patch")
                        return item.status_code, item.text

                    _check_detail(
                        detail,
                        repo=repo,
                        diff_text=DIFF_BATCH_PATCH,
                        context_lines=2,
                        rel_path=rel_path,
                        added_lines=added_lines,
                        get_artifact=get_artifact,
                        get_patch=get_patch,
                    )
                    assert detail["disabled_rule_ids"] == ["R1", "R2"]
                    assert detail["filename"] == Path(rel_path).name
                    assert detail["tier_b"]["status"] == "completed"
                    assert detail["meta"]["diff"]["kept_finding_count"] == 1
                    print(
                        f"[offline] {rel_path} task={task_id} completed "
                        f"(added_lines={added_lines}, diff.json + patch OK)")

                listing = client.get(
                    "/api/reviews",
                    params={"batch_id": body["batch_id"], "status": "completed"},
                )
                assert listing.status_code == 200
                history = listing.json()
                assert history["total"] == 2
                items = {item["id"]: item for item in history["items"]}
                assert set(items) == set(body["task_ids"])
                for task_id, rel_path, _added in expectations:
                    item = items[task_id]
                    assert item["status"] == "completed"
                    assert item["review_mode"] == "diff"
                    assert item["repo_root"] == str(repo.resolve())
                    assert item["batch_id"] == body["batch_id"]
                    assert item["filename"] == Path(rel_path).name
                print(
                    f"[offline] GET /api/reviews?batch_id={body['batch_id']} "
                    f"-> total={history['total']}, diff fields OK")
                print("[offline] OK")
        finally:
            review_service.run_core_review = original_review
            review_service.run_tier_b_task = original_tier_b
            engine.dispose()


def _http_request(
    method: str, url: str, payload: dict | None = None, timeout: float = 30
) -> tuple[int, str]:
    data = None
    headers: dict[str, str] = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(
            f"{method} {url} -> {exc.code}: "
            f"{exc.read().decode('utf-8', 'replace')}"
        ) from exc


def run_live(base_url: str, timeout: float, poll_interval: float) -> None:
    base_url = base_url.rstrip("/")
    with tempfile.TemporaryDirectory(prefix="llm-analysis-diff-live-") as tmp:
        repo = _make_repo(Path(tmp))
        payload = {
            "diff_text": DIFF_SINGLE_PATCH,
            "repo_root": str(repo.resolve()),
            "diff_context_lines": 1,
        }
        status_code, body_text = _http_request(
            "POST", f"{base_url}/api/review", payload)
        assert status_code == 202, body_text
        body = json.loads(body_text)
        task_id = body["task_id"]
        batch_id = body["batch_id"]
        print(
            f"[live] POST /api/review -> 202, task_id={task_id}, "
            f"batch_id={batch_id}")
        assert body["total"] == 1
        assert body["entries"][0]["path"] == "src/Demo.java"
        assert body["entries"][0]["status"] == "reviewed"

        deadline = time.monotonic() + timeout
        detail = {}
        while True:
            status_code, detail_text = _http_request(
                "GET", f"{base_url}/api/review/{task_id}")
            assert status_code == 200, detail_text
            detail = json.loads(detail_text)
            if detail["status"] in ("completed", "failed"):
                break
            if time.monotonic() > deadline:
                raise AssertionError(
                    f"timeout waiting for {task_id}: {detail['status']}")
            time.sleep(poll_interval)
        if detail["status"] == "failed":
            raise AssertionError(f"review failed: {detail.get('error')}")
        print(
            f"[live] GET /api/review/{task_id} -> completed "
            f"(run_id={detail.get('run_id')}, "
            f"duration_ms={detail.get('duration_ms')})")

        def get_artifact(name: str):
            if name == "__source__":
                return _http_request(
                    "GET", f"{base_url}/api/review/{task_id}/source")
            return _http_request(
                "GET", f"{base_url}/api/review/{task_id}/artifacts/{name}")

        def get_patch():
            return _http_request(
                "GET", f"{base_url}/api/review/{task_id}/patch")

        _check_detail(
            detail,
            repo=repo,
            diff_text=DIFF_SINGLE_PATCH,
            context_lines=1,
            rel_path="src/Demo.java",
            added_lines=[2],
            get_artifact=get_artifact,
            get_patch=get_patch,
        )
        print("[live] meta.diff, diff.json, patch and source OK")

        query = urllib.parse.urlencode(
            {"batch_id": batch_id, "status": "completed"})
        status_code, history_text = _http_request(
            "GET", f"{base_url}/api/reviews?{query}")
        assert status_code == 200, history_text
        history = json.loads(history_text)
        assert history["total"] == 1, history
        item = history["items"][0]
        assert item["id"] == task_id
        assert item["status"] == "completed"
        assert item["review_mode"] == "diff"
        assert item["repo_root"] == str(repo.resolve())
        assert item["batch_id"] == batch_id
        assert item["filename"] == "Demo.java"
        print(
            f"[live] GET /api/reviews?batch_id={batch_id} -> "
            f"total={history['total']}, diff fields OK")
        print("[live] OK")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base-url",
        help="Run against a live server (real Semgrep + LLM). Omit for the "
             "offline in-process mode.",
    )
    parser.add_argument(
        "--timeout", type=float, default=300.0,
        help="Seconds to wait for a review to finish (default: 300).",
    )
    parser.add_argument(
        "--poll-interval", type=float, default=1.0,
        help="Polling interval in seconds for live mode (default: 1).",
    )
    args = parser.parse_args()
    if args.base_url:
        run_live(args.base_url, args.timeout, args.poll_interval)
    else:
        run_offline(args.timeout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

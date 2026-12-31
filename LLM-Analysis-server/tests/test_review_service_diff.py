from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

# Configure a throwaway data directory before importing the application when
# this module is run on its own (test_api.py does the same for the full suite).
if "LLM_ANALYSIS_DATA_DIR" not in os.environ:
    os.environ["LLM_ANALYSIS_DATA_DIR"] = tempfile.mkdtemp(
        prefix="llm-analysis-diff-test-"
    )

from app.core import database  # noqa: E402
from app.services import review_service  # noqa: E402
from app.services.core_bridge import load_core  # noqa: E402

PATCH_DEMO = """diff --git a/src/Demo.java b/src/Demo.java
--- a/src/Demo.java
+++ b/src/Demo.java
@@ -1,2 +1,3 @@
 class Demo {
+    void run() {}
 }
"""

BATCH_PATCH = """diff --git a/src/Demo.java b/src/Demo.java
index 1111111..2222222 100644
--- a/src/Demo.java
+++ b/src/Demo.java
@@ -1,2 +1,3 @@
 class Demo {
+    void run() {}
 }
diff --git a/src/Old.java b/src/Old.java
deleted file mode 100644
--- a/src/Old.java
+++ /dev/null
@@ -1 +0,0 @@
-class Old {}
diff --git a/img.png b/img.png
Binary files a/img.png and b/img.png differ
diff --git a/README.md b/README.md
--- a/README.md
+++ b/README.md
@@ -1 +1,2 @@
 readme
+more
diff --git a/src/NoAdd.java b/src/NoAdd.java
--- a/src/NoAdd.java
+++ b/src/NoAdd.java
@@ -1,2 +1 @@
-class NoAdd {
 }
diff --git a/src/Missing.java b/src/Missing.java
--- a/src/Missing.java
+++ b/src/Missing.java
@@ -0,0 +1 @@
+class Missing {}
diff --git a/../Escape.java b/../Escape.java
--- a/../Escape.java
+++ b/../Escape.java
@@ -0,0 +1 @@
+class Escape {}
"""


@pytest.fixture(autouse=True)
def _prepare_db() -> None:
    # The module-scoped client fixture in test_api.py removes its temp data
    # directory when that module finishes; recreate tables before every test.
    database.init_db()


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return proc.stdout


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")


def _make_java_repo(tmp_path: Path, name: str = "repo") -> tuple[Path, Path]:
    root = tmp_path / name
    (root / "src").mkdir(parents=True)
    source = root / "src" / "Demo.java"
    source.write_text("class Demo {\n    void run() {}\n}\n", encoding="utf-8")
    return root, source


def test_create_diff_tasks_batch_filters_and_records_entries(
    tmp_path: Path,
) -> None:
    root, _ = _make_java_repo(tmp_path)

    tasks, entries = review_service.create_diff_tasks(
        diff_text=BATCH_PATCH,
        repo_root=root,
        diff_context_lines=2,
        disabled_rule_ids=["R2", "R1", "R1"],
    )

    assert len(tasks) == 1
    task = tasks[0]
    assert task.review_mode == "diff"
    assert task.repo_root == str(root.resolve())
    assert task.filename == "Demo.java"
    assert task.source_kind == "path"
    assert task.source_path == str((root / "src" / "Demo.java").resolve())
    assert task.batch_id and len(task.batch_id) == 32
    assert task.disabled_rule_ids == ["R1", "R2"]
    assert task.diff_context_lines == 2
    assert task.diff_base is None and task.diff_head is None
    assert task.diff_json is not None
    assert task.diff_json["path"] == "src/Demo.java"
    assert task.diff_json["added_lines"] == [2]
    patch_path = Path(task.diff_patch_path or "")
    assert patch_path.is_file()
    assert patch_path.parent == Path(review_service.settings.diff_dir)
    assert patch_path.name == f"{task.batch_id}.patch"
    assert patch_path.read_text(encoding="utf-8") == BATCH_PATCH

    assert [
        (entry["path"], entry["status"], entry["reason"]) for entry in entries
    ] == [
        ("src/Demo.java", "reviewed", None),
        ("src/Old.java", "skipped", "deleted"),
        ("img.png", "skipped", "binary"),
        ("README.md", "skipped", "not_java"),
        ("src/NoAdd.java", "skipped", "no_added_lines"),
        ("src/Missing.java", "failed", "missing_file"),
        ("../Escape.java", "failed", "invalid_path"),
    ]
    assert entries[0]["task_id"] == task.id
    assert entries[5]["error"] == "target file does not exist: src/Missing.java"
    assert entries[6]["error"] == "path escapes repository root: ../Escape.java"


def test_create_diff_tasks_single_target_mode(tmp_path: Path) -> None:
    root, source = _make_java_repo(tmp_path)

    tasks, entries = review_service.create_diff_tasks(
        diff_text=PATCH_DEMO, repo_root=root, target="src/Demo.java"
    )
    assert len(tasks) == 1
    task = tasks[0]
    assert task.batch_id is None
    assert task.source_path == str(source.resolve())
    assert task.diff_base is None and task.diff_head is None
    assert entries == [
        {
            "path": "src/Demo.java",
            "status": "reviewed",
            "reason": None,
            "task_id": task.id,
            "error": None,
        }
    ]
    assert Path(task.diff_patch_path or "").read_text(encoding="utf-8") == PATCH_DEMO

    absolute_tasks, _ = review_service.create_diff_tasks(
        diff_text=PATCH_DEMO, repo_root=root, target=str(source)
    )
    assert len(absolute_tasks) == 1

    with pytest.raises(ValueError, match="file not found in diff: src/Other.java"):
        review_service.create_diff_tasks(
            diff_text=PATCH_DEMO, repo_root=root, target="src/Other.java"
        )

    skipped_tasks, skipped_entries = review_service.create_diff_tasks(
        diff_text=BATCH_PATCH, repo_root=root, target="src/Old.java"
    )
    assert skipped_tasks == []
    assert skipped_entries == [
        {
            "path": "src/Old.java",
            "status": "skipped",
            "reason": "deleted",
            "task_id": None,
            "error": None,
        }
    ]

    source.unlink()
    with pytest.raises(FileNotFoundError):
        review_service.create_diff_tasks(
            diff_text=PATCH_DEMO, repo_root=root, target="src/Demo.java"
        )


def test_create_diff_tasks_validates_sources_and_context(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()

    with pytest.raises(ValueError, match="只能提供一种"):
        review_service.create_diff_tasks(
            diff_text=PATCH_DEMO, repo_root=root, base="a", head="b"
        )
    with pytest.raises(ValueError, match="同时提供 base 和 head"):
        review_service.create_diff_tasks(repo_root=root)
    with pytest.raises(ValueError, match="同时提供 base 和 head"):
        review_service.create_diff_tasks(repo_root=root, base="HEAD")
    with pytest.raises(ValueError, match="非负整数"):
        review_service.create_diff_tasks(
            diff_text=PATCH_DEMO, repo_root=root, diff_context_lines=-1
        )
    with pytest.raises(FileNotFoundError):
        review_service.create_diff_tasks(
            diff_text=PATCH_DEMO, repo_root=tmp_path / "missing"
        )
    not_a_dir = tmp_path / "file.txt"
    not_a_dir.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="不是目录"):
        review_service.create_diff_tasks(
            diff_text=PATCH_DEMO, repo_root=not_a_dir
        )
    with pytest.raises(ValueError, match="必须是字符串"):
        review_service.create_diff_tasks(
            diff_text=123, repo_root=root  # type: ignore[arg-type]
        )


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_create_diff_tasks_git_base_head(tmp_path: Path) -> None:
    root = tmp_path / "gitrepo"
    _init_git_repo(root)
    java = root / "src" / "Demo.java"
    java.parent.mkdir()
    java.write_text("class Demo {\n    int a = 1;\n}\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "base")
    java.write_text(
        "class Demo {\n    int a = 1;\n    void run() {}\n}\n",
        encoding="utf-8",
    )
    _git(root, "add", ".")
    _git(root, "commit", "-m", "head")

    tasks, entries = review_service.create_diff_tasks(
        repo_root=root, base="HEAD~1", head="HEAD"
    )
    assert len(tasks) == 1
    task = tasks[0]
    assert task.review_mode == "diff"
    assert task.diff_base == "HEAD~1"
    assert task.diff_head == "HEAD"
    assert task.diff_patch_path is not None
    patch_text = Path(task.diff_patch_path).read_text(encoding="utf-8")
    assert "diff --git a/src/Demo.java b/src/Demo.java" in patch_text
    assert "+    void run() {}" in patch_text
    assert review_service.read_patch(task).startswith("diff --git ")
    assert task.diff_json is not None
    assert task.diff_json["added_lines"] == [3]
    assert task.batch_id and len(task.batch_id) == 32
    assert entries[0]["status"] == "reviewed"

    diff_error = load_core().diff_review.DiffError
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(diff_error):
        review_service.create_diff_tasks(
            repo_root=plain, base="HEAD~1", head="HEAD"
        )


def test_run_review_task_passes_diff_and_reads_diff_artifact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, source = _make_java_repo(tmp_path)
    tasks, _ = review_service.create_diff_tasks(
        diff_text=PATCH_DEMO,
        repo_root=root,
        diff_context_lines=1,
        disabled_rule_ids=["R1"],
    )
    task = tasks[0]

    run_dir = tmp_path / "run-1"
    run_dir.mkdir()
    (run_dir / "result.json").write_text(
        json.dumps(
            {
                "requested_model": "fake-model",
                "review_result": {"findings": []},
                "validation_report": {},
            }
        ),
        encoding="utf-8",
    )
    (run_dir / "meta.json").write_text(
        json.dumps(
            {
                "file": "src/Demo.java",
                "diff": {"path": "src/Demo.java", "context_lines": 1},
            }
        ),
        encoding="utf-8",
    )
    (run_dir / "evidence.json").write_text("[]", encoding="utf-8")
    (run_dir / "diff.json").write_text("{}", encoding="utf-8")

    captured: dict[str, object] = {}

    def fake_run(target, **kwargs):
        captured["target"] = target
        captured.update(kwargs)
        return SimpleNamespace(
            run_dir=run_dir, run_id="run-1", requested_model="fake-model"
        )

    monkeypatch.setattr(review_service, "run_core_review", fake_run)
    review_service.run_review_task(task.id)

    assert captured["target"] == str(source.resolve())
    assert captured["disabled_rule_ids"] == ["R1"]
    assert captured["diff_context_lines"] == 1
    assert captured["repo_root"] == str(root.resolve())
    diff_file = captured["diff"]
    assert diff_file.path == "src/Demo.java"
    assert diff_file.added_lines == frozenset({2})

    completed = review_service.update_task_fields(task.id)
    assert completed is not None
    assert completed.status == "completed"
    assert completed.run_id == "run-1"
    assert completed.result_json == {"findings": []}
    assert completed.meta_json is not None
    assert completed.meta_json["diff"]["path"] == "src/Demo.java"
    detail = review_service.build_detail(completed)
    assert detail.review_mode == "diff"
    assert detail.repo_root == str(root.resolve())
    assert "diff.json" in detail.artifacts
    assert detail.meta is not None
    assert detail.meta["diff"]["path"] == "src/Demo.java"


def test_run_review_task_diff_failure_marks_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = _make_java_repo(tmp_path)
    tasks, _ = review_service.create_diff_tasks(
        diff_text=PATCH_DEMO, repo_root=root
    )
    task = tasks[0]

    def failing_run(target, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(review_service, "run_core_review", failing_run)
    review_service.run_review_task(task.id)

    failed = review_service.update_task_fields(task.id)
    assert failed is not None
    assert failed.status == "failed"
    assert failed.error == "boom"


def test_run_review_task_file_mode_passes_no_diff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "Plain.java"
    source.write_text("class Plain {}\n", encoding="utf-8")
    task = review_service.create_path_task(str(source))
    run_dir = tmp_path / "run-file"

    captured: dict[str, object] = {}

    def fake_run(target, **kwargs):
        captured["target"] = target
        captured.update(kwargs)
        return SimpleNamespace(run_dir=run_dir, run_id="run-file")

    monkeypatch.setattr(review_service, "run_core_review", fake_run)
    review_service.run_review_task(task.id)

    assert captured["target"] == str(source)
    assert captured["disabled_rule_ids"] is None
    assert captured["diff"] is None
    assert captured["diff_context_lines"] is None
    assert captured["repo_root"] is None


def test_create_replay_task_backfills_diff_mode(tmp_path: Path) -> None:
    cache = tmp_path / "cached-run"
    cache.mkdir()
    (cache / "result.json").write_text(
        json.dumps(
            {"requested_model": "m", "review_result": {"findings": []}}
        ),
        encoding="utf-8",
    )
    (cache / "evidence.json").write_text("[]", encoding="utf-8")
    (cache / "meta.json").write_text(
        json.dumps(
            {
                "file": "src/Demo.java",
                "run_id": "cached-run",
                "diff": {
                    "path": "src/Demo.java",
                    "status": "modified",
                    "added_line_count": 1,
                    "added_ranges": [[2, 2]],
                    "context_lines": 1,
                    "raw_finding_count": 0,
                    "kept_finding_count": 0,
                    "dropped_finding_count": 0,
                },
            }
        ),
        encoding="utf-8",
    )

    task = review_service.create_replay_task(run_dir=str(cache))
    assert task.review_mode == "diff"
    assert task.diff_context_lines == 1
    detail = review_service.build_detail(task)
    assert detail.review_mode == "diff"
    assert detail.meta is not None
    assert detail.meta["diff"]["path"] == "src/Demo.java"

    cache_file = tmp_path / "cached-file"
    cache_file.mkdir()
    (cache_file / "result.json").write_text(
        json.dumps({"review_result": {"findings": []}}), encoding="utf-8"
    )
    (cache_file / "evidence.json").write_text("[]", encoding="utf-8")
    (cache_file / "meta.json").write_text(
        json.dumps({"file": "Plain.java", "run_id": "cached-file"}),
        encoding="utf-8",
    )
    file_task = review_service.create_replay_task(run_dir=str(cache_file))
    assert file_task.review_mode == "file"
    assert file_task.diff_context_lines is None


def test_run_tier_b_task_for_diff_task_records_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = _make_java_repo(tmp_path)
    tasks, _ = review_service.create_diff_tasks(
        diff_text=PATCH_DEMO, repo_root=root
    )
    task = tasks[0]

    run_dir = tmp_path / "run-diff-tier-b"
    run_dir.mkdir()
    (run_dir / "tier_b.json").write_text(
        json.dumps(
            {
                "status": "completed",
                "observations": [
                    {
                        "severity": "medium",
                        "cwe": "CWE-369",
                        "title": "t",
                        "reason": "r",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    review_service.update_task_fields(
        task.id, status="completed", run_dir=str(run_dir)
    )

    captured: dict[str, str] = {}

    class FakeResult:
        requested_model = "deepseek-flash"

        def __init__(self) -> None:
            self.run_dir = run_dir

    def fake_tier_b(path: str) -> FakeResult:
        captured["run_dir"] = path
        return FakeResult()

    monkeypatch.setattr(review_service, "run_core_tier_b", fake_tier_b)
    review_service.run_tier_b_task(task.id)

    assert captured["run_dir"] == str(run_dir)
    completed = review_service.update_task_fields(task.id)
    assert completed is not None
    assert completed.review_mode == "diff"
    assert completed.tier_b_status == "completed"
    assert completed.tier_b_model == "deepseek-flash"
    assert completed.tier_b_json is not None
    assert completed.tier_b_json["observations"][0]["cwe"] == "CWE-369"
    detail = review_service.build_detail(completed)
    assert detail.review_mode == "diff"
    assert detail.tier_b is not None
    assert detail.tier_b["observations"][0]["cwe"] == "CWE-369"


def test_read_patch_saved_git_fallback_and_errors(
    tmp_path: Path,
) -> None:
    root, _ = _make_java_repo(tmp_path)
    tasks, _ = review_service.create_diff_tasks(
        diff_text=PATCH_DEMO, repo_root=root
    )
    assert review_service.read_patch(tasks[0]) == PATCH_DEMO

    plain_task = SimpleNamespace(review_mode="file", diff_patch_path=None)
    with pytest.raises(ValueError, match="不是 diff"):
        review_service.read_patch(plain_task)  # type: ignore[arg-type]

    missing_task = SimpleNamespace(
        review_mode="diff", diff_patch_path=None, repo_root=None,
        diff_base=None, diff_head=None,
    )
    with pytest.raises(FileNotFoundError, match="补丁原文已不存在"):
        review_service.read_patch(missing_task)  # type: ignore[arg-type]

    if shutil.which("git") is None:
        return
    repo = tmp_path / "gitrepo"
    _init_git_repo(repo)
    java = repo / "src" / "Demo.java"
    java.parent.mkdir()
    java.write_text("class Demo {\n}\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    java.write_text("class Demo {\n    void run() {}\n}\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "head")
    git_tasks, _ = review_service.create_diff_tasks(
        repo_root=repo, base="HEAD~1", head="HEAD"
    )
    saved_patch = Path(git_tasks[0].diff_patch_path or "").read_text(
        encoding="utf-8"
    )
    assert review_service.read_patch(git_tasks[0]) == saved_patch

    legacy_task = SimpleNamespace(
        review_mode="diff", diff_patch_path=None, repo_root=str(repo),
        diff_base="HEAD~1", diff_head="HEAD",
    )
    regenerated = review_service.read_patch(legacy_task)  # type: ignore[arg-type]
    assert "diff --git a/src/Demo.java b/src/Demo.java" in regenerated
    assert "+    void run() {}" in regenerated

    legacy_task.repo_root = str(tmp_path / "missing-repo")
    with pytest.raises(FileNotFoundError, match="无法重新生成"):
        review_service.read_patch(legacy_task)  # type: ignore[arg-type]

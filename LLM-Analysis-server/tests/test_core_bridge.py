from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.core.config import settings
from app.services import core_bridge
from app.services.core_bridge import (
    diff_file_from_dict,
    diff_file_to_dict,
    load_core,
    parse_core_diff,
    run_core_git_diff,
    run_core_review,
)

PATCH = """diff --git a/src/Demo.java b/src/Demo.java
--- a/src/Demo.java
+++ b/src/Demo.java
@@ -1,2 +1,3 @@
 class Demo {
+    void run() {}
 }
"""


def test_load_core_includes_diff_review() -> None:
    core = load_core()
    assert core.diff_review.__name__.endswith(".diff_review")
    assert hasattr(core.diff_review, "parse_unified_diff")
    assert hasattr(core.diff_review, "git_diff")


def test_parse_core_diff_returns_parsed_files() -> None:
    parsed = parse_core_diff(PATCH)
    assert len(parsed.files) == 1
    diff_file = parsed.files[0]
    assert diff_file.path == "src/Demo.java"
    assert diff_file.status == "modified"
    assert diff_file.added_lines == frozenset({2})


def test_parse_core_diff_rejects_oversize(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    core = load_core()
    monkeypatch.setattr(
        core.diff_review, "DIFF_MAX_BYTES", len(PATCH.encode("utf-8")) - 1
    )
    with pytest.raises(core.diff_review.DiffError):
        parse_core_diff(PATCH)


def test_parse_core_diff_rejects_non_string() -> None:
    with pytest.raises(ValueError):
        parse_core_diff(None)  # type: ignore[arg-type]


def test_diff_file_dict_roundtrip() -> None:
    parsed = parse_core_diff(PATCH)
    source = parsed.files[0]
    payload = diff_file_to_dict(source)
    # Must be JSON-serialisable (no frozensets / tuples leaking through).
    restored_payload = json.loads(json.dumps(payload))
    restored = diff_file_from_dict(restored_payload)
    assert restored.path == source.path
    assert restored.old_path == source.old_path
    assert restored.status == source.status
    assert restored.is_binary == source.is_binary
    assert restored.added_lines == source.added_lines
    assert restored.removed_lines == source.removed_lines
    assert restored.had_changes == source.had_changes
    assert [
        (hunk.old_start, hunk.old_count, hunk.new_start, hunk.new_count)
        for hunk in restored.hunks
    ] == [
        (hunk.old_start, hunk.old_count, hunk.new_start, hunk.new_count)
        for hunk in source.hunks
    ]


def test_diff_file_from_dict_rejects_bad_payload() -> None:
    with pytest.raises(ValueError):
        diff_file_from_dict({"status": "modified"})
    with pytest.raises(ValueError):
        diff_file_from_dict({"path": "A.java", "status": "bogus"})
    with pytest.raises(ValueError):
        diff_file_from_dict({"path": "A.java", "hunks": [{"old_start": 1}]})
    with pytest.raises(ValueError):
        diff_file_from_dict("not-a-dict")  # type: ignore[arg-type]


def test_run_core_review_forwards_diff_kwargs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    core = load_core()
    parsed = parse_core_diff(PATCH)
    diff_file = parsed.files[0]
    captured: dict[str, object] = {}

    def fake_review_file(target: object, **kwargs: object) -> str:
        captured["target"] = target
        captured["kwargs"] = kwargs
        return "fake-run-result"

    monkeypatch.setattr(core.review, "review_file", fake_review_file)

    target = tmp_path / "Demo.java"
    result = run_core_review(
        target,
        disabled_rule_ids=["java-sql-injection"],
        diff=diff_file,
        diff_context_lines=2,
        repo_root=tmp_path,
    )

    assert result == "fake-run-result"
    assert captured["target"] == target
    assert captured["kwargs"] == {
        "runs_root": str(settings.runs_dir),
        "disabled_rule_ids": ["java-sql-injection"],
        "diff": diff_file,
        "diff_context_lines": 2,
        "repo_root": tmp_path,
    }


def test_run_core_review_without_diff_keeps_defaults(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    core = load_core()
    captured: dict[str, object] = {}

    def fake_review_file(target: object, **kwargs: object) -> str:
        captured["kwargs"] = kwargs
        return "ok"

    monkeypatch.setattr(core.review, "review_file", fake_review_file)

    assert run_core_review(tmp_path / "Demo.java") == "ok"
    assert captured["kwargs"] == {
        "runs_root": str(settings.runs_dir),
        "disabled_rule_ids": None,
        "diff": None,
        "diff_context_lines": None,
        "repo_root": None,
    }


def test_run_core_git_diff_forwards_arguments(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    core = load_core()
    captured: dict[str, object] = {}

    def fake_git_diff(repo_root: Path, **kwargs: object) -> str:
        captured["repo_root"] = repo_root
        captured["kwargs"] = kwargs
        return "parsed"

    monkeypatch.setattr(core.diff_review, "git_diff", fake_git_diff)

    result = run_core_git_diff(tmp_path, base="main", head="feature")
    assert result == "parsed"
    assert captured["repo_root"] == tmp_path.resolve()
    assert captured["kwargs"] == {"base": "main", "head": "feature"}

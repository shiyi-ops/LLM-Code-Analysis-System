"""Offline tests for unified-diff parsing and changed-line filtering."""

from __future__ import annotations

import json
import io
import shutil
import subprocess
import sys
from types import SimpleNamespace
from pathlib import Path

import pytest

import app.review as review_module
from app.llm import AttemptRecord, LLMReview
from app.diff_review import (
    DiffBatch,
    DiffError,
    DiffFile,
    DiffFileRun,
    diff_context_default,
    dropped_summary,
    git_diff,
    filter_findings,
    parse_unified_diff,
)
from app.review import main, review_diff, review_file
from app.scanner import Finding
from app.schemas import ReviewResult, Verdict

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "diffs"


def patch(text: str) -> str:
    """Smallest git-style patch around a single modified Java file."""
    return (
        "diff --git a/Foo.java b/Foo.java\n"
        "--- a/Foo.java\n"
        "+++ b/Foo.java\n"
        + text
    )


def fake_finding(start_line: int, end_line: int | None = None) -> Finding:
    return Finding(
        rule_id="java.lang.security.audit.hardcoded-password.hardcoded-password",
        path="Foo.java",
        start_line=start_line,
        end_line=start_line if end_line is None else end_line,
        message="Hard-coded password",
        severity="ERROR",
        cwe="CWE-798",
        raw={},
    )


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def test_single_line_modification():
    parsed = parse_unified_diff(patch(
        "@@ -10,3 +10,3 @@ class Foo {\n"
        " ctx\n"
        "-old\n"
        "+new\n"
        " ctx\n"
    ))
    assert len(parsed.files) == 1
    file = parsed.files[0]
    assert file.path == "Foo.java"
    assert file.old_path == "Foo.java"
    assert file.status == "modified"
    assert file.is_binary is False
    assert file.added_lines == frozenset({11})
    assert file.removed_lines == frozenset({11})
    assert file.hunks[0].new_lines == frozenset({10, 11, 12})
    assert file.had_changes is True


def test_only_plus_lines_are_added_even_with_context():
    parsed = parse_unified_diff(patch(
        "@@ -40,7 +40,7 @@ class Foo {\n"
        " a\n"
        " b\n"
        " c\n"
        "-old\n"
        "+new\n"
        " d\n"
        " e\n"
        " f\n"
    ))
    file = parsed.files[0]
    # Context lines 40-42 and 44-46 are in the hunk but not changed.
    assert file.added_lines == frozenset({43})
    assert file.removed_lines == frozenset({43})
    assert file.hunks[0].new_lines == frozenset({40, 41, 42, 43, 44, 45, 46})


def test_zero_context_patch():
    parsed = parse_unified_diff(patch(
        "@@ -10,0 +11,2 @@\n"
        "+a\n"
        "+b\n"
    ))
    file = parsed.files[0]
    assert file.added_lines == frozenset({11, 12})
    assert file.removed_lines == frozenset()
    assert file.hunks[0].old_start == 10
    assert file.hunks[0].old_count == 0
    assert file.hunks[0].new_start == 11
    assert file.hunks[0].new_count == 2


def test_added_file():
    parsed = parse_unified_diff(
        "diff --git a/New.java b/New.java\n"
        "new file mode 100644\n"
        "index 0000000..abcdef1\n"
        "--- /dev/null\n"
        "+++ b/New.java\n"
        "@@ -0,0 +1,3 @@\n"
        "+line1\n"
        "+line2\n"
        "+line3\n"
    )
    file = parsed.files[0]
    assert file.path == "New.java"
    assert file.old_path is None
    assert file.status == "added"
    assert file.added_lines == frozenset({1, 2, 3})
    assert file.removed_lines == frozenset()


def test_deleted_file():
    parsed = parse_unified_diff(
        "diff --git a/Old.java b/Old.java\n"
        "deleted file mode 100644\n"
        "index abcdef1..0000000\n"
        "--- a/Old.java\n"
        "+++ /dev/null\n"
        "@@ -1,2 +0,0 @@\n"
        "-class Old {\n"
        "-}\n"
    )
    file = parsed.files[0]
    assert file.path == "Old.java"
    assert file.status == "deleted"
    assert file.added_lines == frozenset()
    assert file.removed_lines == frozenset({1, 2})
    assert file.has_added_lines is False


def test_pure_deletion_hunk_is_valid():
    parsed = parse_unified_diff(patch(
        "@@ -5,2 +5,0 @@\n"
        "-x\n"
        "-y\n"
    ))
    file = parsed.files[0]
    assert file.added_lines == frozenset()
    assert file.removed_lines == frozenset({5, 6})
    assert file.had_changes is True
    assert file.has_added_lines is False


def test_rename_without_changes():
    parsed = parse_unified_diff(
        "diff --git a/old/Foo.java b/new/Foo.java\n"
        "similarity index 100%\n"
        "rename from old/Foo.java\n"
        "rename to new/Foo.java\n"
    )
    file = parsed.files[0]
    assert file.path == "new/Foo.java"
    assert file.old_path == "old/Foo.java"
    assert file.status == "renamed"
    assert file.added_lines == frozenset()
    assert file.had_changes is False


def test_rename_with_changes():
    parsed = parse_unified_diff(
        "diff --git a/old/Foo.java b/new/Foo.java\n"
        "similarity index 90%\n"
        "rename from old/Foo.java\n"
        "rename to new/Foo.java\n"
        "index abcdef1..1234567 100644\n"
        "--- a/old/Foo.java\n"
        "+++ b/new/Foo.java\n"
        "@@ -1,2 +1,2 @@\n"
        " x\n"
        "-y\n"
        "+z\n"
    )
    file = parsed.files[0]
    assert file.path == "new/Foo.java"
    assert file.old_path == "old/Foo.java"
    assert file.status == "renamed"
    assert file.added_lines == frozenset({2})
    assert file.removed_lines == frozenset({2})


def test_copy():
    parsed = parse_unified_diff(
        "diff --git a/src/A.java b/src/B.java\n"
        "similarity index 100%\n"
        "copy from src/A.java\n"
        "copy to src/B.java\n"
    )
    file = parsed.files[0]
    assert file.status == "copied"
    assert file.path == "src/B.java"
    assert file.old_path == "src/A.java"


def test_binary_file():
    parsed = parse_unified_diff(
        "diff --git a/assets/logo.png b/assets/logo.png\n"
        "index 4444444..5555555 100644\n"
        "Binary files a/assets/logo.png and b/assets/logo.png differ\n"
        "diff --git a/A.java b/A.java\n"
        "--- a/A.java\n"
        "+++ b/A.java\n"
        "@@ -1 +1 @@\n"
        "-a\n"
        "+b\n"
    )
    assert len(parsed.files) == 2
    binary, java = parsed.files
    assert binary.is_binary is True
    assert binary.status == "binary"
    assert binary.path == "assets/logo.png"
    assert binary.added_lines == frozenset()
    assert java.path == "A.java"
    assert java.added_lines == frozenset({1})


def test_git_binary_patch_body_is_skipped():
    parsed = parse_unified_diff(
        "diff --git a/logo.png b/logo.png\n"
        "index 1..2 100644\n"
        "GIT binary patch\n"
        "literal 12\n"
        "TcmZQzU|?Wn0RR91\n"
        "\n"
        "diff --git a/A.java b/A.java\n"
        "--- a/A.java\n"
        "+++ b/A.java\n"
        "@@ -1 +1 @@\n"
        "-a\n"
        "+b\n"
    )
    assert len(parsed.files) == 2
    assert parsed.files[0].is_binary is True
    assert parsed.files[0].status == "binary"
    assert parsed.files[1].path == "A.java"
    assert parsed.files[1].added_lines == frozenset({1})


def test_crlf_patch():
    parsed = parse_unified_diff(patch(
        "@@ -1,2 +1,2 @@\r\n"
        " x\r\n"
        "-y\r\n"
        "+z\r\n"
    ))
    file = parsed.files[0]
    assert file.added_lines == frozenset({2})
    assert file.path == "Foo.java"


def test_no_newline_at_end_of_file_marker():
    parsed = parse_unified_diff(patch(
        "@@ -1 +1 @@\n"
        "-a\n"
        "\\ No newline at end of file\n"
        "+b\n"
        "\\ No newline at end of file\n"
    ))
    file = parsed.files[0]
    assert file.added_lines == frozenset({1})
    assert file.removed_lines == frozenset({1})


def test_multiple_hunks_accumulate_line_numbers():
    parsed = parse_unified_diff(patch(
        "@@ -1,2 +1,2 @@\n"
        " a\n"
        "-b\n"
        "+c\n"
        "@@ -10,2 +10,3 @@\n"
        " x\n"
        "+y\n"
        " z\n"
    ))
    file = parsed.files[0]
    assert file.added_lines == frozenset({2, 11})
    assert file.removed_lines == frozenset({2})
    assert len(file.hunks) == 2


def test_plain_diff_without_git_header_and_timestamps():
    parsed = parse_unified_diff(
        "--- a/Foo.java\t2024-01-01 00:00:00 +0000\n"
        "+++ b/Foo.java\t2024-01-01 00:00:00 +0000\n"
        "@@ -1,2 +1,2 @@\n"
        " x\n"
        "-y\n"
        "+z\n"
    )
    file = parsed.files[0]
    assert file.path == "Foo.java"
    assert file.old_path == "Foo.java"
    assert file.status == "modified"
    assert file.added_lines == frozenset({2})


def test_quoted_paths_and_escapes():
    parsed = parse_unified_diff(
        'diff --git "a/dir/\\"q\\".java" "b/dir/\\"q\\".java"\n'
        '--- "a/dir/\\"q\\".java"\n'
        '+++ "b/dir/\\"q\\".java"\n'
        "@@ -1 +1 @@\n"
        "-a\n"
        "+b\n"
    )
    assert parsed.files[0].path == 'dir/"q".java'


def test_octal_escaped_utf8_path():
    parsed = parse_unified_diff(
        'diff --git "a/\\346\\226\\207.java" "b/\\346\\226\\207.java"\n'
        '--- "a/\\346\\226\\207.java"\n'
        '+++ "b/\\346\\226\\207.java"\n'
        "@@ -1 +1 @@\n"
        "-a\n"
        "+b\n"
    )
    assert parsed.files[0].path == "\u6587.java"


def test_bad_hunk_header_raises():
    with pytest.raises(DiffError, match="bad hunk header"):
        parse_unified_diff(
            "--- a/X.java\n"
            "+++ b/X.java\n"
            "@@ -x +1 @@\n"
        )


def test_truncated_hunk_raises():
    with pytest.raises(DiffError, match="truncated hunk"):
        parse_unified_diff(
            "--- a/X.java\n"
            "+++ b/X.java\n"
            "@@ -1,2 +1,2 @@\n"
            " only-one\n"
        )


def test_empty_diff():
    assert parse_unified_diff("").files == ()
    assert parse_unified_diff("\n\n").files == ()


def test_multi_file_fixture():
    text = (FIXTURES / "sample_multi.patch").read_text(encoding="utf-8")
    parsed = parse_unified_diff(text)
    by_path = {file.path: file for file in parsed.files}
    assert len(parsed.files) == 7
    assert [file.path for file in parsed.files] == [
        "src/main/java/demo/Added.java",
        "src/main/java/demo/Service.java",
        "src/main/java/demo/Old.java",
        "src/main/java/demo/Renamed.java",
        "assets/logo.png",
        "src/main/java/demo/NoChange2.java",
        "scripts/tool.py",
    ]
    added = by_path["src/main/java/demo/Added.java"]
    assert added.status == "added"
    assert added.added_lines == frozenset({1, 2})

    service = by_path["src/main/java/demo/Service.java"]
    assert service.status == "modified"
    assert service.added_lines == frozenset({11, 12})

    old = by_path["src/main/java/demo/Old.java"]
    assert old.status == "deleted"
    assert old.added_lines == frozenset()

    renamed = by_path["src/main/java/demo/Renamed.java"]
    assert renamed.status == "renamed"
    assert renamed.old_path == "src/main/java/demo/Rename.java"
    assert renamed.added_lines == frozenset({2})

    logo = by_path["assets/logo.png"]
    assert logo.status == "binary"
    assert logo.is_binary is True

    no_change = by_path["src/main/java/demo/NoChange2.java"]
    assert no_change.status == "renamed"
    assert no_change.had_changes is False
    assert no_change.added_lines == frozenset()

    tool = by_path["scripts/tool.py"]
    assert tool.status == "modified"
    assert tool.added_lines == frozenset({1})


# ---------------------------------------------------------------------------
# Filtering
# ---------------------------------------------------------------------------


def test_filter_keeps_only_findings_on_added_lines():
    diff = DiffFile(path="Foo.java", added_lines=frozenset({12}))
    findings = [fake_finding(12), fake_finding(18)]
    kept, dropped = filter_findings(findings, diff)
    assert [f.start_line for f in kept] == [12]
    assert [f.start_line for f in dropped] == [18]


def test_filter_context_tolerance():
    diff = DiffFile(path="Foo.java", added_lines=frozenset({12}))
    findings = [fake_finding(line) for line in (9, 10, 11, 12, 13, 14, 15)]
    kept, dropped = filter_findings(findings, diff, context_lines=2)
    assert [f.start_line for f in kept] == [10, 11, 12, 13, 14]
    assert [f.start_line for f in dropped] == [9, 15]


def test_filter_multiline_finding_intersects_added_line():
    diff = DiffFile(path="Foo.java", added_lines=frozenset({30}))
    findings = [fake_finding(25, 32), fake_finding(31, 40), fake_finding(1, 24)]
    kept, dropped = filter_findings(findings, diff)
    assert [(f.start_line, f.end_line) for f in kept] == [(25, 32)]
    assert [(f.start_line, f.end_line) for f in dropped] == [
        (31, 40), (1, 24)]


def test_filter_pure_deletion_drops_everything():
    diff = DiffFile(
        path="Foo.java", status="deleted", added_lines=frozenset())
    kept, dropped = filter_findings([fake_finding(1), fake_finding(9)], diff)
    assert kept == []
    assert len(dropped) == 2


def test_filter_negative_context_is_clamped_to_zero():
    diff = DiffFile(path="Foo.java", added_lines=frozenset({12}))
    kept, dropped = filter_findings(
        [fake_finding(12), fake_finding(11)], diff, context_lines=-5)
    assert [f.start_line for f in kept] == [12]
    assert [f.start_line for f in dropped] == [11]


def test_dropped_summary_shape():
    findings = [fake_finding(3), fake_finding(8, 10)]
    summary = dropped_summary(findings)
    assert summary == [
        {
            "rule_id": findings[0].rule_id,
            "file": "Foo.java",
            "start_line": 3,
            "end_line": 3,
        },
        {
            "rule_id": findings[1].rule_id,
            "file": "Foo.java",
            "start_line": 8,
            "end_line": 10,
        },
    ]


# ---------------------------------------------------------------------------
# review_file integration
# ---------------------------------------------------------------------------

DEMO_JAVA = """\
public class Demo {
    void a() {
        String p = "x";
    }
    void b() {
        String q = "y";
    }
}
"""


def repo_finding(path: str, line: int) -> Finding:
    return Finding(
        rule_id="java.lang.security.audit.hardcoded-password.hardcoded-password",
        path=path,
        start_line=line,
        end_line=line,
        message="Hard-coded password",
        severity="ERROR",
        cwe="CWE-798",
        raw={},
    )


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


def confirmed_result() -> ReviewResult:
    return ReviewResult(
        summary="已确认",
        verdicts=[Verdict(
            evidence_id="EV-0001", verdict="confirmed", reason="命中")],
        findings=[],
    )


def make_repo(tmp_path: Path, rel: str = "src/Demo.java") -> tuple[Path, Path]:
    target = tmp_path / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(DEMO_JAVA, encoding="utf-8")
    return tmp_path, target


def test_review_file_diff_filters_evidence_and_writes_artifacts(tmp_path):
    repo, target = make_repo(tmp_path)
    rel = "src/Demo.java"
    diff = DiffFile(path=rel, added_lines=frozenset({3}))
    llm = FakeLLM([confirmed_result()])
    findings = [repo_finding(rel, 3), repo_finding(rel, 6)]
    runs_root = tmp_path / "runs"

    run = review_file(
        target,
        llm=llm,
        scan_fn=lambda path: findings,
        runs_root=runs_root,
        repo_root=repo,
        diff=diff,
    )

    # Only the changed-line evidence reached the model.
    assert len(llm.calls) == 1
    assert len(llm.calls[0]["context"].evidences) == 1
    assert llm.calls[0]["context"].evidences[0].start_line == 3
    assert run.file == rel
    assert run.evidence_count == 1
    assert run.diff_path == run.run_dir / "diff.json"

    meta = read_json(run.run_dir / "meta.json")
    assert meta["file"] == rel
    assert meta["diff"] == {
        "path": rel,
        "status": "modified",
        "added_line_count": 1,
        "added_ranges": [[3, 3]],
        "context_lines": 0,
        "raw_finding_count": 2,
        "kept_finding_count": 1,
        "dropped_finding_count": 1,
    }

    diff_artifact = read_json(run.run_dir / "diff.json")
    assert diff_artifact["file"] == rel
    assert diff_artifact["added_lines"] == [3]
    assert diff_artifact["context_lines"] == 0
    assert diff_artifact["raw_finding_count"] == 2
    assert diff_artifact["kept_finding_count"] == 1
    assert diff_artifact["dropped_finding_count"] == 1
    assert diff_artifact["dropped_findings"] == [{
        "rule_id": findings[1].rule_id,
        "file": rel,
        "start_line": 6,
        "end_line": 6,
    }]
    assert diff_artifact["hunks"] == []
    assert read_json(run.run_dir / "evidence.json")[0]["start_line"] == 3


def test_review_file_diff_context_tolerance(tmp_path):
    repo, target = make_repo(tmp_path)
    rel = "src/Demo.java"
    diff = DiffFile(path=rel, added_lines=frozenset({3}))
    llm = FakeLLM([confirmed_result()])
    findings = [repo_finding(rel, 2), repo_finding(rel, 6)]

    run = review_file(
        target,
        llm=llm,
        scan_fn=lambda path: findings,
        runs_root=tmp_path / "runs",
        repo_root=repo,
        diff=diff,
        diff_context_lines=1,
    )
    assert len(llm.calls[0]["context"].evidences) == 1
    assert llm.calls[0]["context"].evidences[0].start_line == 2
    meta = read_json(run.run_dir / "meta.json")
    assert meta["diff"]["context_lines"] == 1
    assert meta["diff"]["kept_finding_count"] == 1
    assert meta["diff"]["dropped_finding_count"] == 1
    assert read_json(run.run_dir / "diff.json")["context_lines"] == 1


def test_review_file_without_diff_keeps_old_shape(tmp_path):
    repo, target = make_repo(tmp_path)
    rel = "src/Demo.java"
    llm = FakeLLM([ReviewResult(
        summary="ok",
        verdicts=[Verdict(
            evidence_id=f"EV-{i:04d}", verdict="confirmed", reason="命中")
            for i in (1, 2)],
        findings=[],
    )])
    findings = [repo_finding(rel, 3), repo_finding(rel, 6)]

    run = review_file(
        target,
        llm=llm,
        scan_fn=lambda path: findings,
        runs_root=tmp_path / "runs",
        repo_root=repo,
    )
    assert len(llm.calls[0]["context"].evidences) == 2
    assert run.diff_path is None
    assert not (run.run_dir / "diff.json").exists()
    meta = read_json(run.run_dir / "meta.json")
    assert meta["diff"] is None


def test_review_file_diff_with_no_added_lines_yields_empty_evidence(tmp_path):
    repo, target = make_repo(tmp_path)
    rel = "src/Demo.java"
    diff = DiffFile(
        path=rel, status="deleted", added_lines=frozenset())
    llm = FakeLLM([ReviewResult(
        summary="无可审变更", verdicts=[], findings=[])])

    run = review_file(
        target,
        llm=llm,
        scan_fn=lambda path: [repo_finding(rel, 3)],
        runs_root=tmp_path / "runs",
        repo_root=repo,
        diff=diff,
    )
    assert len(llm.calls[0]["context"].evidences) == 0
    assert run.evidence_count == 0
    meta = read_json(run.run_dir / "meta.json")
    assert meta["diff"]["kept_finding_count"] == 0
    assert meta["diff"]["dropped_finding_count"] == 1
    assert read_json(run.run_dir / "diff.json")["dropped_findings"][0][
        "start_line"] == 3


# ---------------------------------------------------------------------------
# review_diff batch
# ---------------------------------------------------------------------------


def write_fixture_repo(tmp_path: Path) -> Path:
    files = {
        "src/main/java/demo/Added.java": (
            "class Added {\n"
            "    int a;\n"
            "    int b;\n"
            "    int c;\n"
            "    String password = \"x\";\n"
            "}\n"
        ),
        "src/main/java/demo/Service.java": (
            "public class Service {\n"
            "    void a() {\n"
            "    }\n"
            "    void b() {\n"
            "    }\n"
            "    void c() {\n"
            "    }\n"
            "    void d() {\n"
            "    }\n"
            "    void e() {\n"
            "    void f() {\n"
            "    }\n"
            "}\n"
        ),
        "src/main/java/demo/Renamed.java": (
            "class Renamed {\n"
            "    int a = 2;\n"
            "}\n"
        ),
        "src/main/java/demo/NoChange2.java": "class NoChange2 {}\n",
        "scripts/tool.py": "print('b')\n",
    }
    for rel, content in files.items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return tmp_path


def batch_scan_fn(target: Path) -> list[Finding]:
    name = target.name
    if name == "Added.java":
        rel = "src/main/java/demo/Added.java"
        return [repo_finding(rel, 1), repo_finding(rel, 5)]
    if name == "Service.java":
        return [repo_finding("src/main/java/demo/Service.java", 11)]
    if name == "Renamed.java":
        return [repo_finding("src/main/java/demo/Renamed.java", 2)]
    return []


def test_review_diff_batch_manifest_and_skips(tmp_path):
    repo = write_fixture_repo(tmp_path)
    patch_text = (
        Path(__file__).resolve().parent
        / "fixtures" / "diffs" / "sample_multi.patch"
    ).read_text(encoding="utf-8")
    runs_root = tmp_path / "runs"
    llm = FakeLLM([confirmed_result(), confirmed_result(), confirmed_result()])

    batch = review_diff(
        patch_text,
        repo_root=repo,
        runs_root=runs_root,
        llm=llm,
        scan_fn=batch_scan_fn,
    )

    statuses = {item.path: (item.status, item.reason) for item in batch.files}
    assert statuses == {
        "src/main/java/demo/Added.java": ("reviewed", None),
        "src/main/java/demo/Service.java": ("reviewed", None),
        "src/main/java/demo/Old.java": ("skipped", "deleted"),
        "src/main/java/demo/Renamed.java": ("reviewed", None),
        "assets/logo.png": ("skipped", "binary"),
        "src/main/java/demo/NoChange2.java": ("skipped", "no_added_lines"),
        "scripts/tool.py": ("skipped", "not_java"),
    }
    reviewed = [item for item in batch.files if item.status == "reviewed"]
    assert len(reviewed) == 3
    assert all(item.run_id for item in reviewed)
    assert all(item.findings == 0 for item in reviewed)
    assert len(llm.calls) == 3

    added_run = reviewed[0].run
    assert added_run is not None
    diff_artifact = read_json(added_run.run_dir / "diff.json")
    assert diff_artifact["added_lines"] == [1,2]
    assert diff_artifact["raw_finding_count"] == 2
    assert diff_artifact["kept_finding_count"] == 1
    assert diff_artifact["dropped_findings"][0]["start_line"] == 5

    assert batch.manifest_path.is_file()
    assert batch.manifest_path == (
        runs_root / "diff-batches" / f"{batch.batch_id}.json")
    manifest = read_json(batch.manifest_path)
    assert manifest["summary"] == {
        "total": 7, "reviewed": 3, "skipped": 4, "failed": 0}
    assert manifest["diff_context_lines"] == 0
    assert manifest["base_sha"] is None
    assert manifest["head_sha"] is None
    by_path = {item["path"]: item for item in manifest["files"]}
    assert by_path["assets/logo.png"]["reason"] == "binary"
    assert by_path["src/main/java/demo/Service.java"]["run_id"] == \
        reviewed[1].run_id


def test_review_diff_rejects_path_traversal_and_continues(tmp_path):
    repo = tmp_path
    ok = repo / "Ok.java"
    ok.write_text("class Ok {}\n", encoding="utf-8")
    (repo / ".." / "evil.java").write_text("class Evil {}\n", encoding="utf-8")
    patch_text = (
        "diff --git a/../evil.java b/../evil.java\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/../evil.java\n"
        "@@ -0,0 +1 @@\n"
        "+class Evil {}\n"
        "diff --git a/Ok.java b/Ok.java\n"
        "--- a/Ok.java\n"
        "+++ b/Ok.java\n"
        "@@ -1 +1 @@\n"
        "-class Ok {}\n"
        "+class Ok { }\n"
    )
    llm = FakeLLM([confirmed_result()])
    batch = review_diff(
        patch_text,
        repo_root=repo,
        runs_root=tmp_path / "runs",
        llm=llm,
        scan_fn=lambda target: [repo_finding("Ok.java", 1)],
    )
    by_path = {item.path: item for item in batch.files}
    assert by_path["../evil.java"].status == "failed"
    assert by_path["../evil.java"].reason == "invalid_path"
    assert by_path["Ok.java"].status == "reviewed"
    manifest = read_json(batch.manifest_path)
    assert manifest["summary"]["failed"] == 1
    assert manifest["summary"]["reviewed"] == 1


def test_review_diff_missing_file_does_not_abort_batch(tmp_path):
    repo = tmp_path
    (repo / "Ok.java").write_text("class Ok {}\n", encoding="utf-8")
    patch_text = (
        "diff --git a/Missing.java b/Missing.java\n"
        "--- a/Missing.java\n"
        "+++ b/Missing.java\n"
        "@@ -1 +1 @@\n"
        "-a\n"
        "+b\n"
        "diff --git a/Ok.java b/Ok.java\n"
        "--- a/Ok.java\n"
        "+++ b/Ok.java\n"
        "@@ -1 +1 @@\n"
        "-class Ok {}\n"
        "+class Ok { }\n"
    )
    llm = FakeLLM([confirmed_result()])
    batch = review_diff(
        patch_text,
        repo_root=repo,
        runs_root=tmp_path / "runs",
        llm=llm,
        scan_fn=lambda target: [repo_finding("Ok.java", 1)],
    )
    by_path = {item.path: item for item in batch.files}
    assert by_path["Missing.java"].status == "failed"
    assert by_path["Missing.java"].reason == "missing_file"
    assert by_path["Ok.java"].status == "reviewed"
    manifest = read_json(batch.manifest_path)
    assert manifest["summary"] == {
        "total": 2, "reviewed": 1, "skipped": 0, "failed": 1}
    assert manifest["files"][0]["error"]


def test_review_diff_llm_failure_isolated_per_file(tmp_path):
    repo = tmp_path
    (repo / "A.java").write_text("class A {}\n", encoding="utf-8")
    (repo / "B.java").write_text("class B {}\n", encoding="utf-8")
    patch_text = (
        "diff --git a/A.java b/A.java\n"
        "--- a/A.java\n"
        "+++ b/A.java\n"
        "@@ -1 +1 @@\n"
        "-a\n"
        "+b\n"
        "diff --git a/B.java b/B.java\n"
        "--- a/B.java\n"
        "+++ b/B.java\n"
        "@@ -1 +1 @@\n"
        "-a\n"
        "+b\n"
    )
    llm = FakeLLM([confirmed_result(), confirmed_result()])
    batch = review_diff(
        patch_text,
        repo_root=repo,
        runs_root=tmp_path / "runs",
        llm=llm,
        scan_fn=lambda target: [repo_finding(target.name, 1)],
    )
    assert [item.status for item in batch.files] == ["reviewed", "reviewed"]


def test_review_diff_requires_source(tmp_path):
    with pytest.raises(DiffError, match="base and head"):
        review_diff(repo_root=tmp_path)
    with pytest.raises(DiffError, match="not both"):
        review_diff(
            "--- a/A.java\n+++ b/A.java\n@@ -1 +1 @@\n-a\n+b\n",
            repo_root=tmp_path,
            base="main",
            head="HEAD",
        )
    with pytest.raises(DiffError, match="base and head"):
        review_diff(repo_root=tmp_path, base="main")


def test_diff_context_default_reads_env(monkeypatch):
    monkeypatch.setenv("DIFF_CONTEXT_LINES", "3")
    assert diff_context_default() == 3
    monkeypatch.setenv("DIFF_CONTEXT_LINES", "bad")
    assert diff_context_default() == 0
    monkeypatch.setenv("DIFF_CONTEXT_LINES", "-2")
    assert diff_context_default() == 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


class StubRun:
    def __init__(self, run_dir: Path, file: str = "Foo.java"):
        self.run_dir = run_dir
        self.file = file
        self.requested_model = "deepseek-flash"
        self.response_models = ["deepseek-flash"]
        self.snapshot_date = "2026-12-15"
        self.evidence_count = 1
        self.result = SimpleNamespace(verdicts=[], findings=[])
        self.report = SimpleNamespace(complete=True)
        self.semantic_retry_count = 0


def write_patch(tmp_path: Path) -> Path:
    patch_path = tmp_path / "changes.patch"
    patch_path.write_text(
        "diff --git a/Foo.java b/Foo.java\n"
        "--- a/Foo.java\n"
        "+++ b/Foo.java\n"
        "@@ -1,2 +1,2 @@\n"
        " class Foo {\n"
        "-    int a = 1;\n"
        "+    int a = 2;\n"
        " }\n",
        encoding="utf-8",
    )
    return patch_path


def test_cli_single_file_diff_mode(tmp_path, monkeypatch, capsys):
    patch_path = write_patch(tmp_path)
    captured: dict = {}

    def fake_review_file(target, **kwargs):
        captured["target"] = Path(target)
        captured.update(kwargs)
        return StubRun(tmp_path / "runs" / "r1")

    monkeypatch.setattr(review_module, "review_file", fake_review_file)
    code = main([
        "Foo.java",
        "--diff", str(patch_path),
        "--repo-root", str(tmp_path),
        "--diff-context", "2",
        "--model", "deepseek-flash",
    ])
    assert code == 0
    assert captured["target"] == (tmp_path / "Foo.java").resolve()
    assert captured["diff"].path == "Foo.java"
    assert captured["diff"].added_lines == frozenset({2})
    assert captured["diff_context_lines"] == 2
    assert captured["repo_root"] == tmp_path.resolve()
    assert captured["model"] == "deepseek-flash"
    out = capsys.readouterr().out
    assert "run:" in out and "file: Foo.java" in out


def test_cli_single_file_diff_missing_or_skipped(tmp_path, monkeypatch, capsys):
    patch_path = write_patch(tmp_path)

    def fail_review(*args, **kwargs):
        raise AssertionError("review_file must not be called")

    monkeypatch.setattr(review_module, "review_file", fail_review)
    assert main([
        "Other.java", "--diff", str(patch_path),
        "--repo-root", str(tmp_path),
    ]) == 1
    err = capsys.readouterr().err
    assert "file not found in diff" in err

    deletion = tmp_path / "delete.patch"
    deletion.write_text(
        "diff --git a/Foo.java b/Foo.java\n"
        "--- a/Foo.java\n"
        "+++ b/Foo.java\n"
        "@@ -3,1 +2,0 @@\n"
        "-    int a = 1;\n",
        encoding="utf-8",
    )
    assert main([
        "Foo.java", "--diff", str(deletion),
        "--repo-root", str(tmp_path),
    ]) == 0
    out = capsys.readouterr().out
    assert "no reviewable changed lines" in out


def test_cli_batch_diff_mode(tmp_path, monkeypatch, capsys):
    patch_path = write_patch(tmp_path)
    captured: dict = {}

    def fake_review_diff(diff_text=None, **kwargs):
        captured["diff_text"] = diff_text
        captured.update(kwargs)
        return DiffBatch(
            batch_id="b1",
            manifest_path=tmp_path / "manifest.json",
            files=[
                DiffFileRun(
                    path="A.java", status="reviewed",
                    run_id="r1", findings=2),
                DiffFileRun(
                    path="B.java", status="skipped", reason="deleted"),
                DiffFileRun(
                    path="C.java", status="failed", error="boom"),
            ],
        )

    monkeypatch.setattr(review_module, "review_diff", fake_review_diff)
    code = main([
        "--diff", str(patch_path),
        "--repo-root", str(tmp_path),
        "--diff-context", "1",
    ])
    assert code == 1
    assert "diff --git a/Foo.java" in captured["diff_text"]
    assert captured["repo_root"] == tmp_path.resolve()
    assert captured["base"] is None
    assert captured["head"] is None
    assert captured["diff_context_lines"] == 1
    out, err = capsys.readouterr()
    assert "A.java: reviewed (run r1, findings 2)" in out
    assert "B.java: skipped (deleted)" in out
    assert "C.java: failed (boom)" in err
    assert "diff batch: 3 files, 1 reviewed, 1 skipped, 1 failed" in out
    assert "manifest:" in out


def test_cli_batch_diff_success_exit_zero(tmp_path, monkeypatch, capsys):
    patch_path = write_patch(tmp_path)

    def fake_review_diff(diff_text=None, **kwargs):
        return DiffBatch(
            batch_id="b1",
            manifest_path=tmp_path / "manifest.json",
            files=[
                DiffFileRun(
                    path="A.java", status="reviewed",
                    run_id="r1", findings=0),
                DiffFileRun(
                    path="B.java", status="skipped", reason="not_java"),
            ],
        )

    monkeypatch.setattr(review_module, "review_diff", fake_review_diff)
    assert main([
        "--diff", str(patch_path),
        "--repo-root", str(tmp_path),
    ]) == 0
    out = capsys.readouterr().out
    assert "diff batch: 2 files, 1 reviewed, 1 skipped, 0 failed" in out


def test_cli_diff_from_stdin(tmp_path, monkeypatch, capsys):
    patch_text = (
        "diff --git a/Foo.java b/Foo.java\n"
        "--- a/Foo.java\n"
        "+++ b/Foo.java\n"
        "@@ -1 +1 @@\n"
        "-a\n"
        "+b\n"
    )
    captured: dict = {}

    def fake_review_diff(diff_text=None, **kwargs):
        captured["diff_text"] = diff_text
        return DiffBatch(
            batch_id="b1",
            manifest_path=tmp_path / "manifest.json",
            files=[],
        )

    monkeypatch.setattr(review_module, "review_diff", fake_review_diff)
    monkeypatch.setattr(sys, "stdin", io.StringIO(patch_text))
    assert main([
        "--diff", "-", "--repo-root", str(tmp_path),
    ]) == 0
    assert captured["diff_text"] == patch_text
    out = capsys.readouterr().out
    assert "diff batch: 0 files, 0 reviewed, 0 skipped, 0 failed" in out


def test_cli_argument_validation(capsys):
    cases = [
        (["--diff", "x.patch", "--base", "main", "--head", "HEAD"],
         "--diff cannot be combined"),
        (["--base", "main"], "--base and --head must be given together"),
        ([], "target, --diff or --base/--head is required"),
        (["Foo.java", "--base", "main", "--head", "HEAD"],
         "target cannot be combined with --base/--head"),
        (["--base", "main", "--head", "HEAD", "--tier-b"],
         "--tier-b is only supported"),
    ]
    for argv, expected in cases:
        assert main(argv) == 2, argv
        assert expected in capsys.readouterr().err


def test_cli_legacy_mode_without_diff(tmp_path, monkeypatch, capsys):
    captured: dict = {}

    def fake_review_file(target, **kwargs):
        captured["target"] = target
        captured.update(kwargs)
        return StubRun(tmp_path / "runs" / "r1", file=str(target))

    monkeypatch.setattr(review_module, "review_file", fake_review_file)
    assert main(["Foo.java", "--model", "deepseek-flash"]) == 0
    assert captured["target"] == "Foo.java"
    assert "diff" not in captured
    assert captured["model"] == "deepseek-flash"
    out = capsys.readouterr().out
    assert "run:" in out


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def test_git_diff_integration(tmp_path):
    if shutil.which("git") is None:
        pytest.skip("git not installed")
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "A.java").write_text("class A {\n}\n", encoding="utf-8")
    (repo / "B.java").write_text("class B {\n}\n", encoding="utf-8")
    (repo / "note.txt").write_text("old\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    (repo / "A.java").write_text(
        "class A {\n    int x = 1;\n}\n", encoding="utf-8")
    (repo / "B.java").write_text(
        "class B {\n    int y = 2;\n}\n", encoding="utf-8")
    (repo / "note.txt").write_text("new\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "change")

    parsed = git_diff(repo, base="HEAD~1", head="HEAD")
    files = {item.path: item for item in parsed.files}
    assert set(files) == {"A.java", "B.java"}
    assert files["A.java"].added_lines == frozenset({2})
    assert files["B.java"].added_lines == frozenset({2})
    assert parsed.base_sha and len(parsed.base_sha) == 40
    assert parsed.head_sha and len(parsed.head_sha) == 40
    assert "diff --git a/A.java b/A.java" in parsed.raw_text
    assert "+    int x = 1;" in parsed.raw_text


def test_git_diff_rejects_non_repository(tmp_path):
    if shutil.which("git") is None:
        pytest.skip("git not installed")
    with pytest.raises(DiffError, match="not a git repository"):
        git_diff(tmp_path, base="HEAD~1", head="HEAD")


def test_review_file_diff_remaps_finding_path_for_nested_repo_root(tmp_path):
    repo, target = make_repo(tmp_path / "proj", rel="Demo.java")
    llm = FakeLLM([confirmed_result()])
    diff = DiffFile(path="Demo.java", added_lines=frozenset({3}))
    # Semgrep reports paths relative to its cwd/project root, which may be an
    # ancestor of repo_root; evidence must still resolve against repo_root.
    finding = repo_finding("proj/Demo.java", 3)
    run = review_file(
        target,
        llm=llm,
        scan_fn=lambda path: [finding],
        runs_root=tmp_path / "runs",
        repo_root=repo,
        diff=diff,
    )
    assert run.evidence_count == 1
    assert run.file == "Demo.java"
    assert llm.calls[0]["context"].evidences[0].file == "Demo.java"

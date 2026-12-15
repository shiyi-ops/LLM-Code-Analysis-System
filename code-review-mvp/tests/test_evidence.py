"""Offline tests for the evidence layer (no semgrep, no network)."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.evidence import (Evidence, EvidenceError, build_evidence,
                          extract_snippet, fingerprint_of, group_by_file)
from app.scanner import Finding

SOURCE = """package demo;

public class Demo {
    void a() {
        int x = 1;
    }
}
"""


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    (tmp_path / "Demo.java").write_text(SOURCE, encoding="utf-8")
    return tmp_path


def finding(rule: str = "rules.demo", start: int = 4, end: int = 4,
            path: str | Path = "Demo.java") -> Finding:
    return Finding(rule_id=rule, path=str(path), start_line=start,
                   end_line=end, message=f"{rule} message",
                   severity="WARNING", cwe="CWE-000", raw={})


def test_ids_follow_deterministic_order(project: Path) -> None:
    # Given unsorted findings on two files
    (project / "Other.java").write_text("class O {\n}\n", encoding="utf-8")
    findings = [
        finding(start=4),
        finding(rule="rules.other", start=2, end=2, path="Other.java"),
        finding(rule="rules.a", start=3),
    ]

    evidence = build_evidence(findings, root=project)

    # Then ids are assigned by (file, line) order, not input order
    assert [e.id for e in evidence] == ["EV-0001", "EV-0002", "EV-0003"]
    assert [e.file for e in evidence] == ["Demo.java", "Demo.java", "Other.java"]
    assert [e.start_line for e in evidence] == [3, 4, 2]


def test_snippet_is_exact_source_slice(project: Path) -> None:
    evidence = build_evidence([finding(start=3, end=5)], root=project)

    assert evidence[0].snippet == "public class Demo {\n    void a() {\n        int x = 1;"


def test_fingerprint_is_stable_and_sixteen_hex(project: Path) -> None:
    first = build_evidence([finding()], root=project)[0]
    second = build_evidence([finding()], root=project)[0]

    assert first.fingerprint == second.fingerprint
    assert len(first.fingerprint) == 16
    assert all(c in "0123456789abcdef" for c in first.fingerprint)


def test_fingerprint_ignores_reformatting_but_not_code() -> None:
    a = fingerprint_of("r", "A.java", 1, 1, "int  x = 1;")
    b = fingerprint_of("r", "A.java", 1, 1, "int x = 1;")
    c = fingerprint_of("r", "A.java", 1, 1, "int x = 2;")

    assert a == b
    assert a != c


def test_duplicate_warnings_are_collapsed(project: Path) -> None:
    evidence = build_evidence([finding(), finding()], root=project)

    assert len(evidence) == 1


def test_group_by_file_keeps_order(project: Path) -> None:
    (project / "Other.java").write_text("class O {\n}\n", encoding="utf-8")
    evidence = build_evidence([finding(), finding(start=2, end=2, path="Other.java")],
                              root=project)

    grouped = group_by_file(evidence)

    assert list(grouped) == ["Demo.java", "Other.java"]
    assert [e.id for e in grouped["Demo.java"]] == ["EV-0001"]


def test_roundtrip_through_dict(project: Path) -> None:
    original = build_evidence([finding()], root=project)[0]
    restored = Evidence.from_dict(original.to_dict())

    assert restored == original


def test_out_of_range_snippet_raises(project: Path) -> None:
    with pytest.raises(EvidenceError):
        build_evidence([finding(start=99, end=99)], root=project)


def test_extract_snippet_rejects_inverted_range() -> None:
    with pytest.raises(EvidenceError):
        extract_snippet(SOURCE.splitlines(), 5, 3)

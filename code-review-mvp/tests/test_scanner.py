"""Offline tests for app.scanner: no semgrep binary needed."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.scanner import Finding, ScanError, normalize_rule_id, parse

PAYLOAD = {
    "results": [
        {
            "check_id": "vendor.semgrep-rules.java.lang.security.audit.formatted-sql-string",
            "path": "samples/BuggyService.java",
            "start": {"line": 18, "col": 9},
            "end": {"line": 18, "col": 45},
            "extra": {
                "message": "Detected possible formatted SQL query. Use a parameterized query.",
                "severity": "ERROR",
                "metadata": {"cwe": ["CWE-89: Improper Neutralization of Special Elements"]},
            },
        },
        {
            "check_id": "rules.java-hardcoded-secret",
            "path": "samples/BuggyService.java",
            "start": {"line": 7, "col": 18},
            "end": {"line": 7, "col": 60},
            "extra": {
                "message": "Hard-coded password or secret",
                "severity": "ERROR",
                "metadata": {"cwe": ["CWE-798: Use of Hard-coded Credentials"]},
            },
        },
        {
            "check_id": "rules.java-empty-catch",
            "path": "samples/BuggyService.java",
            "start": {"line": 12, "col": 6},
            "end": {"line": 13, "col": 7},
            "extra": {
                "message": "Empty catch block swallows the exception",
                "severity": "WARNING",
                "metadata": {"cwe": ["CWE-390: Detection of Error Condition Without Action"]},
            },
        },
    ],
    "errors": [],
    "paths": {"scanned": ["samples/BuggyService.java"]},
}


def test_normalize_rule_id_strips_config_path_prefix():
    assert normalize_rule_id(
        "vendor.semgrep-rules.java.lang.security.audit.crypto.use-of-md5"
    ) == "java.lang.security.audit.crypto.use-of-md5"
    assert normalize_rule_id("rules.java-system-out") == "java-system-out"
    # already canonical ids are left untouched
    assert normalize_rule_id("java.lang.security.audit.x") == "java.lang.security.audit.x"


def test_parse_extracts_fields_and_sorts_by_line():
    findings = parse(PAYLOAD)
    assert all(isinstance(f, Finding) for f in findings)
    assert [f.start_line for f in findings] == [7, 12, 18]
    first = findings[0]
    assert first.rule_id == "java-hardcoded-secret"
    assert first.cwe == "CWE-798"
    assert first.severity == "ERROR"
    assert first.path == "samples/BuggyService.java"


def test_parse_keeps_multi_line_span():
    span = next(f for f in parse(PAYLOAD) if f.rule_id == "java-empty-catch")
    assert (span.start_line, span.end_line) == (12, 13)


def test_parse_handles_missing_cwe():
    payload = {"results": [{
        "check_id": "rules.x", "path": "a.java",
        "start": {"line": 1}, "end": {"line": 1},
        "extra": {"message": "m", "severity": "INFO", "metadata": {}},
    }]}
    (finding,) = parse(payload)
    assert finding.cwe is None and finding.severity == "INFO"


def test_parse_on_empty_results_is_empty_list():
    assert parse({"results": [], "errors": []}) == []


def test_scan_error_message_mentions_cert_store():
    from app import scanner

    def boom(*args, **kwargs):
        raise ScanError("semgrep produced no JSON (rc=2) (semgrep cannot read the "
                        "Windows certificate store)")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(scanner, "run_raw", boom)
        with pytest.raises(ScanError, match="certificate store"):
            scanner.scan("samples/BuggyService.java")


def test_build_command_puts_configs_before_json():
    from app.scanner import build_command
    from pathlib import Path

    cmd = build_command("semgrep.exe", Path("x.java"), ("a.yaml", "b.yaml"))
    assert cmd[0] == "semgrep.exe"
    assert cmd[1:5] == ["--config", "a.yaml", "--config", "b.yaml"]
    assert "--error" not in cmd, "findings must not change the exit status"
    assert cmd[-1] == "x.java"


def test_ground_truth_file_matches_observed_findings():
    """The committed annotation must line up with the recorded scan output."""
    from app.config import PROJECT_ROOT

    doc = json.loads((PROJECT_ROOT / "samples/ground_truth/BuggyService.json")
                     .read_text(encoding="utf-8"))
    observed_lines = {o["start_line"] for o in doc["observed"]}
    assert observed_lines == {7, 12, 18, 22, 31, 38}
    by_id = {d["id"]: d for d in doc["defects"]}
    assert len(by_id) == 7
    assert by_id["D5"]["expected_rule_id"] is None
    assert by_id["D5"]["should_detect"] is True
    for defect_id in ("D1", "D2", "D3", "D4", "D6", "D7"):
        assert by_id[defect_id]["expected_rule_id"]


class _FakeProc:
    def __init__(self, returncode: int, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def test_run_raw_retries_the_cert_store_flake(monkeypatch):
    """A single cert-store crash must not surface: retry, then succeed."""
    from app import scanner

    calls: list[int] = []
    good = json.dumps(PAYLOAD)

    def fake_run(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            return _FakeProc(2, "", "Fatal error: CertOpenSystemStore returned NULL")
        return _FakeProc(0, good, "")

    monkeypatch.setattr(scanner.subprocess, "run", fake_run)
    monkeypatch.setattr(scanner, "resolve_binary", lambda explicit=None: "semgrep.exe")
    monkeypatch.setattr(scanner, "project_root", lambda: Path(__file__).resolve().parents[1])
    monkeypatch.setattr(scanner.time, "sleep", lambda _s: None)

    payload = scanner.run_raw("samples/BuggyService.java", attempts=3)
    assert len(payload["results"]) == len(PAYLOAD["results"])
    assert len(calls) == 2


def test_run_raw_gives_up_after_attempts(monkeypatch):
    from app import scanner

    def always_crash(*args, **kwargs):
        return _FakeProc(2, "", "Fatal error: CertOpenSystemStore returned NULL")

    monkeypatch.setattr(scanner.subprocess, "run", always_crash)
    monkeypatch.setattr(scanner, "resolve_binary", lambda explicit=None: "semgrep.exe")
    monkeypatch.setattr(scanner, "project_root", lambda: Path(__file__).resolve().parents[1])
    monkeypatch.setattr(scanner.time, "sleep", lambda _s: None)

    with pytest.raises(ScanError, match="certificate-store"):
        scanner.run_raw("samples/BuggyService.java", attempts=2)


def test_run_raw_does_not_retry_real_errors(monkeypatch):
    from app import scanner

    calls: list[int] = []

    def broken(*args, **kwargs):
        calls.append(1)
        return _FakeProc(2, "", "some other fatal problem")

    monkeypatch.setattr(scanner.subprocess, "run", broken)
    monkeypatch.setattr(scanner, "resolve_binary", lambda explicit=None: "semgrep.exe")
    monkeypatch.setattr(scanner, "project_root", lambda: Path(__file__).resolve().parents[1])

    with pytest.raises(ScanError, match="no JSON"):
        scanner.run_raw("samples/BuggyService.java", attempts=3)
    assert len(calls) == 1


def test_scan_filters_disabled_rules_but_keeps_raw_payload(monkeypatch):
    from app import scanner

    monkeypatch.delenv("DISABLED_RULE_IDS", raising=False)
    monkeypatch.setattr(scanner, "run_raw", lambda *a, **kw: PAYLOAD)
    findings, payload = scanner.scan_with_raw(
        "samples/BuggyService.java",
        disabled_rule_ids=["java-hardcoded-secret", "rules.java-empty-catch"],
    )
    assert [f.rule_id for f in findings] == [
        "java.lang.security.audit.formatted-sql-string"
    ]
    assert len(payload["results"]) == 3

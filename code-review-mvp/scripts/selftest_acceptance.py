"""A1-A8 acceptance self-test runner (live model where required).

Run from the core project with its venv:

    python scripts/selftest_acceptance.py

The script writes one JSON report under ``data/selftests/``.  A8 is exercised by
running the server test suite's replay test (server venv), because the replay
path lives in the server.
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app import evaluate, llm as llm_module, metrics, scanner, tier_b  # noqa: E402
from app.evidence import Evidence, build_context, read_source  # noqa: E402
from app.metrics import (  # noqa: E402
    CSV_COLUMNS,
    METRIC_NAMES,
    Defect,
    MetricCounts,
    Prediction,
    aggregate,
    compute_rates,
    evaluate_sample,
    load_ground_truth,
    match_predictions,
    normalize_cwe,
)
from app.review import PROMPT_VERSION, ReviewError, review_file  # noqa: E402
from app.schemas import B2Result, Finding, ReviewResult, Verdict  # noqa: E402
from app.validator import validate_review  # noqa: E402

WORKSPACE_ROOT = PROJECT_ROOT.parent
BUGGY_SAMPLE = PROJECT_ROOT / "samples" / "BuggyService.java"
BUGGY_GT = PROJECT_ROOT / "samples" / "ground_truth" / "BuggyService.json"
SAMPLE_JSON = PROJECT_ROOT / "samples" / "owasp_sample_300.json"
SELFTEST_DIR = PROJECT_ROOT / "data" / "selftests"
SERVER_DIR = WORKSPACE_ROOT / "LLM-Analysis-server"
SNAPSHOT_DATE = date.today().isoformat()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _evidence_index(run_dir: Path) -> dict[str, Evidence]:
    rows = json.loads((run_dir / "evidence.json").read_text(encoding="utf-8"))
    return {row["id"]: Evidence.from_dict(row) for row in rows}


def _predictions_from_run(run, evidences: dict[str, Evidence]) -> list[Prediction]:
    predictions: list[Prediction] = []
    for finding in run.result.findings:
        cwe: str | None = None
        file_label = run.file
        for evidence_id in finding.evidence_ids:
            evidence = evidences.get(evidence_id)
            if evidence is None:
                continue
            normalized = normalize_cwe(evidence.cwe)
            if normalized is not None:
                cwe = normalized
            if evidence.file:
                file_label = evidence.file
        predictions.append(Prediction(
            cwe=cwe,
            line=finding.line,
            file=file_label,
            title=finding.title,
        ))
    return predictions


def _triples(run, evidences: dict[str, Evidence]) -> set[tuple[str, str, int]]:
    triples: set[tuple[str, str, int]] = set()
    for prediction in _predictions_from_run(run, evidences):
        triples.add((
            str(prediction.file or ""),
            str(prediction.cwe or ""),
            int(prediction.line or 0),
        ))
    return triples


def _jaccard(left: set, right: set) -> float:
    if not left and not right:
        return 1.0
    union = left | right
    return len(left & right) / len(union) if union else 1.0


def _raw_review(run) -> ReviewResult:
    findings = [
        Finding.model_validate(item.model_dump(exclude={"tier"}))
        for item in run.result.findings
    ]
    verdicts = [
        Verdict.model_validate(item.model_dump())
        for item in run.result.verdicts
    ]
    return ReviewResult(
        summary=run.result.summary,
        verdicts=verdicts,
        findings=findings,
    )


def _report_check(passed: bool, **detail: Any) -> dict[str, Any]:
    return {"passed": bool(passed), **detail}


def check_a1_owasp_scan() -> tuple[dict[str, Any], str]:
    """Scan the fixed 300 OWASP sample in one batch and record semgrep version."""
    data = json.loads(SAMPLE_JSON.read_text(encoding="utf-8"))
    samples = data["samples"]
    out_dir = SELFTEST_DIR / "a1_owasp_scan"
    if out_dir.exists():
        shutil.rmtree(out_dir)
    source_dir = out_dir / "src"
    source_dir.mkdir(parents=True)
    missing = 0
    for sample in samples:
        src = Path(data["source_root"]) / sample["file"]
        if not src.is_file():
            missing += 1
            continue
        shutil.copyfile(src, source_dir / f"{sample['sample_id']}.java")
    t0 = time.perf_counter()
    payload = scanner.run_raw(source_dir)
    elapsed = time.perf_counter() - t0
    scanned = payload.get("paths", {}).get("scanned", [])
    scanned_count = len(scanned) if isinstance(scanned, list) else int(scanned or 0)
    findings = scanner.parse(payload)
    version = str(payload.get("version", ""))
    result = _report_check(
        missing == 0 and scanned_count == len(samples),
        sample_count=len(samples),
        missing_files=missing,
        scanned_count=scanned_count,
        finding_count=len(findings),
        semgrep_version=version,
        elapsed_seconds=round(elapsed, 2),
        scan_errors=payload.get("errors") or [],
    )
    return result, version


def check_a1_buggy_A(run, evidences: dict[str, Evidence]) -> dict[str, Any]:
    gt = load_ground_truth(BUGGY_GT)[0]
    match = match_predictions(gt, _predictions_from_run(run, evidences), line_tolerance=2)
    matched_ids = sorted(
        str(gt.defects[i].defect_id or i) for i in match.matched_defects
    )
    required = {"D1", "D2", "D3", "D4", "D6", "D7"}
    return _report_check(
        required.issubset(set(matched_ids)),
        matched_defect_ids=matched_ids,
        required_defect_ids=sorted(required),
        finding_total=len(run.result.findings),
    )


def check_a2(run, evidences: dict[str, Evidence], source_lines: list[str]) -> dict[str, Any]:
    raw = _raw_review(run)
    validated, report = validate_review(raw, list(evidences.values()), len(source_lines))
    verdict_ids = {v.evidence_id for v in run.result.verdicts}
    covered = set(evidences) <= verdict_ids
    unknown = [v.evidence_id for v in run.result.verdicts if v.evidence_id not in evidences]
    confirmed = {
        v.evidence_id for v in run.result.verdicts if v.verdict == "confirmed"
    }
    finding_citations_ok = all(
        f.evidence_ids
        and all(eid in evidences for eid in f.evidence_ids)
        and all(eid in confirmed for eid in f.evidence_ids)
        for f in validated.findings
    )
    answers_ok = all(
        all(
            (ev := evidences.get(eid)) is not None
            and ev.snippet == "\n".join(source_lines[ev.start_line - 1:ev.end_line])
            for eid in f.evidence_ids
        )
        for f in run.result.findings
    )
    quote_ok = all(
        f.quote.replace(" ", "").replace("\n", "").replace("\r", "").replace("\t", "")
        in "".join(ev.snippet for eid in f.evidence_ids if (ev := evidences.get(eid)) is not None)
        .replace(" ", "").replace("\n", "").replace("\r", "").replace("\t", "")
        for f in run.result.findings
    )
    passed = (
        not unknown
        and covered
        and not report.missing_verdict_ids
        and not report.unknown_verdict_ids
        and not report.duplicate_verdict_ids
        and not report.dropped_finding_indices
        and finding_citations_ok
        and answers_ok
        and quote_ok
    )
    return _report_check(
        passed,
        evidence_count=len(evidences),
        verdict_count=len(run.result.verdicts),
        finding_count=len(run.result.findings),
        missing_verdict_ids=report.missing_verdict_ids,
        unknown_verdict_ids=report.unknown_verdict_ids,
        dropped_finding_indices=report.dropped_finding_indices,
        citations_ok=finding_citations_ok,
        snippets_match_source=answers_ok,
        quotes_locate=quote_ok,
    )


def check_a3(run, evidences: dict[str, Evidence], total_lines: int) -> dict[str, Any]:
    base = _raw_review(run)
    if not base.findings:
        return _report_check(False, error="no findings to inject into")
    pattern = (base.findings * 5)[:5]
    base_findings = list(pattern)

    # 5 wrong line numbers (C3): keep line inside the file but >2 from cited evidence.
    def wrong_line(finding: Finding) -> int:
        ev = evidences.get(finding.evidence_ids[0])
        start = ev.start_line if ev is not None else finding.line
        candidate = start + 10
        if candidate > total_lines:
            candidate = max(1, start - 10)
        if candidate == start:
            candidate = min(total_lines, start + 3)
        return candidate

    mutated = [
        f.model_copy(update={"line": wrong_line(f)}) for f in base_findings
    ]
    _, c3_report = validate_review(
        ReviewResult(summary=base.summary, verdicts=base.verdicts, findings=mutated),
        list(evidences.values()),
        total_lines,
    )
    c3_hits = sum(
        1 for item in c3_report.finding_reports
        if any(failure.check == "C3" for failure in item.failures)
    )

    # 5 wrong quotes (C4).
    mutated_q = [
        f.model_copy(update={"quote": f.quote + " /* injected_hallucination */"})
        for f in base_findings
    ]
    _, c4_report = validate_review(
        ReviewResult(summary=base.summary, verdicts=base.verdicts, findings=mutated_q),
        list(evidences.values()),
        total_lines,
    )
    c4_hits = sum(
        1 for item in c4_report.finding_reports
        if any(failure.check == "C4" for failure in item.failures)
    )

    # 5 missing verdicts (C1): remove five verdicts from the complete set.
    removed = [v.evidence_id for v in base.verdicts[:5]]
    kept = base.verdicts[5:]
    _, c1_report = validate_review(
        ReviewResult(summary=base.summary, verdicts=kept, findings=base_findings[:0]),
        list(evidences.values()),
        total_lines,
    )
    c1_hits = sum(1 for eid in removed if eid in set(c1_report.missing_verdict_ids))

    c3_rate = c3_hits / 5
    c4_rate = c4_hits / 5
    c1_rate = c1_hits / 5
    passed = c3_rate >= 0.9 and c4_rate >= 0.9 and c1_rate == 1.0
    return _report_check(
        passed,
        injected=5,
        c3_hits=c3_hits,
        c4_hits=c4_hits,
        c1_hits=c1_hits,
        c3_rate=c3_rate,
        c4_rate=c4_rate,
        c1_rate=c1_rate,
    )


def _sample_files() -> list[Path]:
    data = json.loads(SAMPLE_JSON.read_text(encoding="utf-8"))
    root = Path(data["source_root"])
    return [root / sample["file"] for sample in data["samples"]]


def check_a4() -> dict[str, Any]:
    files = _sample_files()[:20]
    successes = 0
    failures: list[dict[str, str]] = []
    retries = 0
    t0 = time.perf_counter()

    def one(path: Path) -> tuple[bool, int, str | None]:
        try:
            run = review_file(
                path, snapshot_date=SNAPSHOT_DATE, runs_root=SELFTEST_DIR / "a4_runs")
            ReviewResult.model_validate(
                _raw_review(run).model_dump())
            return True, run.semantic_retry_count, None
        except Exception as exc:  # noqa: BLE001 - record every failure
            return False, 0, f"{type(exc).__name__}: {exc}"

    with ThreadPoolExecutor(max_workers=2) as pool:
        for index, (ok, retry_count, error) in enumerate(pool.map(one, files)):
            if ok:
                successes += 1
                retries += retry_count
            else:
                failures.append({"file": str(files[index]), "error": error or ""})
    rate = successes / len(files) if files else 0.0
    return _report_check(
        rate >= 0.95,
        sample_count=len(files),
        success_count=successes,
        success_rate=round(rate, 4),
        semantic_retry_total=retries,
        failures=failures,
        elapsed_seconds=round(time.perf_counter() - t0, 2),
    )


def check_a5(run1, tier_b_run, tier_a_seconds: float, tier_b_seconds: float) -> dict[str, Any]:
    total = tier_a_seconds + tier_b_seconds
    observations = list(tier_b_run.result.observations)
    d5_mentioned = any(
        "369" in (obs.cwe or "")
        or "除零" in (obs.title + obs.reason)
        or "division" in (obs.title + obs.reason).lower()
        or "divide" in (obs.title + obs.reason).lower()
        for obs in observations
    )
    return _report_check(
        tier_a_seconds <= 30.0 and total <= 60.0 and tier_b_run.result is not None,
        tier_a_seconds=round(tier_a_seconds, 2),
        tier_b_seconds=round(tier_b_seconds, 2),
        total_seconds=round(total, 2),
        tier_a_limit_seconds=30,
        total_limit_seconds=60,
        tier_b_observation_count=len(observations),
        d5_mentioned=d5_mentioned,
    )


def check_a6(runs: list[Any]) -> dict[str, Any]:
    if len(runs) < 3:
        return _report_check(False, error="fewer than three runs")
    triple_sets: list[set[tuple[str, str, int]]] = []
    for run in runs[:3]:
        evidences = _evidence_index(run.run_dir)
        triple_sets.append(_triples(run, evidences))
    jaccards = [
        _jaccard(triple_sets[0], triple_sets[1]),
        _jaccard(triple_sets[0], triple_sets[2]),
        _jaccard(triple_sets[1], triple_sets[2]),
    ]
    minimum = min(jaccards)
    return _report_check(
        minimum >= 0.8,
        jaccard_pairwise=[round(value, 4) for value in jaccards],
        min_jaccard=round(minimum, 4),
        triples=[sorted(list(item)) for item in triple_sets],
        run_ids=[run.run_id for run in runs[:3]],
    )


def check_a7(metadata: dict[str, str]) -> dict[str, Any]:
    gt = load_ground_truth(BUGGY_GT)
    output_dir = SELFTEST_DIR / "a7_b3_single"
    if output_dir.exists():
        shutil.rmtree(output_dir)
    batch = evaluate.run_batch(
        gt,
        mode="B3",
        output_dir=output_dir,
        snapshot_date=SNAPSHOT_DATE,
        metadata=metadata,
    )
    csv_path = batch.csv_path
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    aggregate_row = next(row for row in rows if row.get("sample_id") == "__aggregate__")
    sample_rows = [row for row in rows if row.get("sample_id") != "__aggregate__"]
    header = list(rows[0].keys()) if rows else []
    metrics_complete = all(name in header for name in METRIC_NAMES)
    metadata_columns = (
        "model", "prompt_version", "rule_commit", "semgrep_version",
        "tier_b_model", "sample_count", "timestamp",
    )
    metadata_ok = all(str(aggregate_row.get(name, "")).strip() for name in metadata_columns)
    counts = MetricCounts(
        samples_completed=int(aggregate_row.get("sample_count") or 0),
        finding_total=int(aggregate_row.get("finding_total") or 0),
        matched_findings=int(aggregate_row.get("matched_findings") or 0),
        defect_total=int(aggregate_row.get("defect_total") or 0),
        line_hit=int(aggregate_row.get("line_hit") or 0),
        line_applicable=int(aggregate_row.get("line_applicable") or 0),
        raw_total=int(aggregate_row.get("raw_total") or 0),
        raw_failed=int(aggregate_row.get("raw_failed") or 0),
        grounded_total=int(aggregate_row.get("grounded_total") or 0),
        grounded_passed=int(aggregate_row.get("grounded_passed") or 0),
        dismissed_total=int(aggregate_row.get("dismissed_total") or 0),
        dismissed_errors=int(aggregate_row.get("dismissed_errors") or 0),
    )
    recomputed = compute_rates(counts)
    mismatches: list[str] = []
    for name in METRIC_NAMES:
        expected = recomputed[name]
        actual = aggregate_row.get(name, "")
        if expected is None:
            if str(actual).strip() != "":
                mismatches.append(name)
        else:
            if not str(actual).strip() or abs(round(expected, 6) - float(actual)) > 1e-6:
                mismatches.append(name)
    complete = len(batch.completed) == 1 and len(batch.failed) == 0
    return _report_check(
        complete and metrics_complete and metadata_ok and not mismatches and len(sample_rows) == 1,
        completed=len(batch.completed),
        failed=len(batch.failed),
        csv_path=str(csv_path),
        metrics_complete=metrics_complete,
        metadata_complete=metadata_ok,
        metadata={name: aggregate_row.get(name, "") for name in metadata_columns},
        recompute_mismatches=mismatches,
        sample_row_count=len(sample_rows),
        aggregate_metrics={name: aggregate_row.get(name, "") for name in METRIC_NAMES},
    )


def check_a8() -> dict[str, Any]:
    server_python = SERVER_DIR / ".venv" / "Scripts" / "python.exe"
    if not server_python.is_file():
        return _report_check(False, error=f"server python not found: {server_python}")
    proc = subprocess.run(
        [str(server_python), "-m", "pytest", "-q", "tests/test_api.py",
         "-k", "replay", "-p", "no:cacheprovider"],
        cwd=str(SERVER_DIR),
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=240,
    )
    return _report_check(
        proc.returncode == 0,
        returncode=proc.returncode,
        stdout=(proc.stdout or "")[-1500:],
        stderr=(proc.stderr or "")[-1000:],
        note="server replay test loads cached artifacts without running semgrep/LLM",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="A1-A8 acceptance self-test")
    parser.add_argument("--skip-a4", action="store_true")
    parser.add_argument("--skip-a8", action="store_true")
    args = parser.parse_args(argv)

    SELFTEST_DIR.mkdir(parents=True, exist_ok=True)
    model = llm_module.resolve_model(None)
    report: dict[str, Any] = {
        "generated_at": _now(),
        "snapshot_date": SNAPSHOT_DATE,
        "model": model,
        "prompt_version": PROMPT_VERSION,
        "checks": {},
    }
    checks = report["checks"]

    print("[A1] scanning OWASP 300 sample ...", flush=True)
    a1_scan, semgrep_version = check_a1_owasp_scan()
    checks["A1"] = {"owasp_scan": a1_scan}

    print("[A1-A6] live review of BuggyService ...", flush=True)
    source_lines = read_source(BUGGY_SAMPLE)
    t0 = time.perf_counter()
    run1 = review_file(
        BUGGY_SAMPLE, snapshot_date=SNAPSHOT_DATE, runs_root=SELFTEST_DIR / "a6_runs")
    tier_a_seconds = time.perf_counter() - t0
    evidences = _evidence_index(run1.run_dir)
    t1 = time.perf_counter()
    tier_b_run = tier_b.run_tier_b(run1.run_dir)
    tier_b_seconds = time.perf_counter() - t1

    checks["A1"]["buggy_a_level"] = check_a1_buggy_A(run1, evidences)
    checks["A1"]["passed"] = checks["A1"]["owasp_scan"]["passed"] and checks["A1"]["buggy_a_level"]["passed"]
    checks["A2"] = check_a2(run1, evidences, source_lines)
    checks["A3"] = check_a3(run1, evidences, len(source_lines))
    checks["A5"] = check_a5(run1, tier_b_run, tier_a_seconds, tier_b_seconds)

    if args.skip_a4:
        checks["A4"] = _report_check(False, skipped=True)
    else:
        print("[A4] 20-sample live schema success check ...", flush=True)
        checks["A4"] = check_a4()

    print("[A6] two more live runs for generation consistency ...", flush=True)
    runs = [run1]
    for _ in range(2):
        runs.append(review_file(
            BUGGY_SAMPLE, snapshot_date=SNAPSHOT_DATE, runs_root=SELFTEST_DIR / "a6_runs"))
    checks["A6"] = check_a6(runs)

    print("[A7] single-sample B3 batch CSV check ...", flush=True)
    metadata = {
        "rule_commit": scanner.rules_commit() or "",
        "semgrep_version": semgrep_version,
        "tier_b_model": model,
    }
    checks["A7"] = check_a7(metadata)

    if args.skip_a8:
        checks["A8"] = _report_check(False, skipped=True)
    else:
        print("[A8] server replay test ...", flush=True)
        checks["A8"] = check_a8()

    report["passed_count"] = sum(1 for check in checks.values() if check.get("passed"))
    report["all_passed"] = all(check.get("passed") for check in checks.values())
    report["run_ids"] = {
        "a1_a2_a3_a5_first": run1.run_id,
        "a6_three": [run.run_id for run in runs],
    }
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    report_path = SELFTEST_DIR / f"selftest_{stamp}.json"
    _write_json(report_path, report)
    latest = SELFTEST_DIR / "latest.json"
    latest.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"report: {report_path}", flush=True)
    for name in sorted(checks):
        print(f"  {name}: {'PASS' if checks[name].get('passed') else 'FAIL'}", flush=True)
    print(f"all_passed: {report['all_passed']}", flush=True)
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Batch evaluation runner for B1 / B2 / B3 (FR-08, requirement §5.1-5.2).

The runner is deliberately outside the request path:

* B1 = Semgrep raw findings only (no LLM);
* B2 = source-only LLM baseline (no evidence, three non-evidence rules);
* B3 = the full evidence-grounded pipeline, final Tier A findings only.

Per-sample results are written to ``<output>/samples/<sample_id>.json`` before
the CSV is assembled, so an interrupted batch can be resumed (status
``completed`` samples are skipped when the manifest config matches).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from . import b2 as b2_module
from . import llm as llm_module
from .b2 import B2Error
from .llm import LLMError
from .metrics import (
    DEFAULT_LINE_TOLERANCE,
    GroundTruth,
    MatchResult,
    MetricCounts,
    Prediction,
    SampleEvaluation,
    aggregate,
    compute_rates,
    evaluate_sample as score_predictions,
    evidence_matches_defect,
    load_ground_truth,
    normalize_cwe,
    write_metrics_csv,
)
from .prompt import B2_PROMPT_VERSION
from .review import (
    ABLATION_NO_C3C4,
    ABLATION_NO_RETRY,
    ABLATION_NO_VERDICTS,
    PROMPT_VERSION,
    ReviewError,
    prompt_version_for,
    review_file,
)
from .scanner import ScanError, project_root, scan

MODE_B1 = "B1"
MODE_B2 = "B2"
MODE_B3 = "B3"
MODE_B3_NO_VERDICTS = "B3-NV"
MODE_B3_NO_C3C4 = "B3-NC34"
MODE_B3_NO_RETRY = "B3-NR"
B3_ABLATIONS = {
    MODE_B3_NO_VERDICTS: ABLATION_NO_VERDICTS,
    MODE_B3_NO_C3C4: ABLATION_NO_C3C4,
    MODE_B3_NO_RETRY: ABLATION_NO_RETRY,
}
MODES = (MODE_B1, MODE_B2, MODE_B3, *B3_ABLATIONS)


def review_ablation_for(mode: str) -> str | None:
    """Map an evaluation mode to the review-pipeline ablation it uses."""
    return B3_ABLATIONS.get(mode.upper())


def prompt_version_for_mode(mode: str) -> str:
    """Prompt version recorded in metadata for an evaluation mode."""
    mode = mode.upper()
    if mode == MODE_B1:
        return ""
    if mode == MODE_B2:
        return B2_PROMPT_VERSION
    if mode == MODE_B3:
        return PROMPT_VERSION
    if mode in B3_ABLATIONS:
        return prompt_version_for(B3_ABLATIONS[mode])
    raise EvaluationError(f"unknown evaluation mode: {mode}")


class EvaluationError(RuntimeError):
    """Bad evaluation request (unknown mode, missing source, config mismatch)."""


@dataclass
class BatchResult:
    evaluations: list[SampleEvaluation]
    completed: list[SampleEvaluation]
    failed: list[SampleEvaluation]
    output_dir: Path
    csv_path: Path
    manifest: dict[str, Any]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_json(path: Path, payload: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _evaluation_payload(evaluation: SampleEvaluation) -> dict[str, Any]:
    return {
        "sample_id": evaluation.ground_truth.sample_id,
        "file": evaluation.ground_truth.file,
        "is_vulnerable": evaluation.ground_truth.is_vulnerable,
        "mode": evaluation.mode,
        "status": "failed" if evaluation.error else "completed",
        "error": evaluation.error,
        "counts": asdict(evaluation.counts),
        "metrics": evaluation.metrics,
        "details": evaluation.details,
    }


def _evaluation_from_payload(data: Mapping[str, Any]) -> SampleEvaluation:
    counts_data = data.get("counts") or {}
    counts = MetricCounts(**{
        name: int(counts_data.get(name, 0))
        for name in MetricCounts.__dataclass_fields__
    })
    empty_match = MatchResult(
        predictions=(),
        pairs=(),
        matched_predictions=frozenset(),
        matched_defects=frozenset(),
        line_hits=(),
        line_annotated=False,
    )
    return SampleEvaluation(
        ground_truth=GroundTruth(
            sample_id=str(data.get("sample_id", "")),
            file=data.get("file"),
            defects=(),
            is_vulnerable=data.get("is_vulnerable"),
            metadata={"restored": True},
        ),
        counts=counts,
        metrics=dict(data.get("metrics") or {}),
        match=empty_match,
        mode=str(data.get("mode", "")),
        error=data.get("error"),
        details=dict(data.get("details") or {}),
    )


def evaluation_payload(evaluation: SampleEvaluation) -> dict[str, Any]:
    """Public wrapper used by the API service to persist per-sample results."""
    return _evaluation_payload(evaluation)


def evaluation_from_payload(data: Mapping[str, Any]) -> SampleEvaluation:
    """Public wrapper used by the API service to rebuild CSV rows."""
    return _evaluation_from_payload(data)


def default_metadata(
    mode: str, model: str | None, metadata: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Public wrapper resolving CSV metadata (model / prompt version)."""
    return _default_metadata(mode, model, metadata)


def resolve_source(file: str | None, source_root: str | Path | None) -> Path:
    """Resolve a ground-truth ``file`` to an existing source file."""
    if not file:
        raise EvaluationError("ground truth has no file path")
    candidate = Path(file)
    if candidate.is_absolute():
        if candidate.is_file():
            return candidate.resolve()
        raise EvaluationError(f"source file does not exist: {candidate}")
    bases: list[Path] = []
    if source_root is not None:
        bases.append(Path(source_root))
    bases.append(project_root())
    for base in bases:
        resolved = (base / candidate).resolve()
        if resolved.is_file():
            return resolved
    raise EvaluationError(
        f"source file not found: {file} (looked under "
        + ", ".join(str(base) for base in bases) + ")")


def _file_label(source_path: Path, source_root: str | Path | None) -> str:
    bases: list[Path] = []
    if source_root is not None:
        bases.append(Path(source_root))
    bases.append(project_root())
    for base in bases:
        try:
            return source_path.resolve().relative_to(base.resolve()).as_posix()
        except ValueError:
            continue
    return source_path.name


def _failed_evaluation(
    ground_truth: GroundTruth, error: str, mode: str
) -> SampleEvaluation:
    return score_predictions(ground_truth, (), mode=mode, error=error)


def evaluate_one(
    ground_truth: GroundTruth,
    *,
    mode: str,
    source_root: str | Path | None = None,
    model: str | None = None,
    client: Any | None = None,
    snapshot_date: str | None = None,
    runs_root: str | Path | None = None,
    line_tolerance: int = DEFAULT_LINE_TOLERANCE,
    llm: Any | None = None,
    scan_fn: Callable[[Path], Any] | None = None,
) -> SampleEvaluation:
    """Evaluate one sample in one mode (B1 / B2 / B3 and B3 ablations)."""
    mode = mode.upper()
    if mode not in MODES:
        raise EvaluationError(f"unknown evaluation mode: {mode}")
    try:
        source_path = resolve_source(ground_truth.file, source_root)
    except EvaluationError as exc:
        return _failed_evaluation(ground_truth, str(exc), mode)

    try:
        if mode == MODE_B1:
            findings = scan_fn(source_path) if scan_fn is not None else scan(source_path)
            predictions = [
                Prediction(
                    cwe=normalize_cwe(finding.cwe),
                    line=finding.start_line,
                    file=finding.path,
                    title=finding.rule_id,
                )
                for finding in findings
            ]
            details = {
                "mode": MODE_B1,
                "finding_count": len(predictions),
                "rule_ids": [finding.rule_id for finding in findings],
                "note": "B1 无 LLM；raw/grounded 按全部告警通过（0 条时为 N/A）",
            }
            return score_predictions(
                ground_truth,
                predictions,
                line_tolerance=line_tolerance,
                raw_total=len(predictions),
                raw_failed=0,
                grounded_total=len(predictions),
                grounded_passed=len(predictions),
                mode=mode,
                details=details,
            )

        if mode == MODE_B2:
            run = b2_module.run_b2(
                source_path,
                runs_root=runs_root,
                llm=llm,
                model=model,
                client=client,
                snapshot_date=snapshot_date,
            )
            failed_checks = sum(1 for check in run.checks if not check.passed)
            file_label = _file_label(source_path, source_root)
            predictions = [
                Prediction(
                    cwe=normalize_cwe(finding.cwe),
                    line=finding.line,
                    file=file_label,
                    title=finding.title,
                )
                for finding in run.result.findings
            ]
            details = {
                "mode": MODE_B2,
                "run_id": run.run_id,
                "run_dir": str(run.run_dir),
                "prompt_version": B2_PROMPT_VERSION,
                "requested_model": run.requested_model,
                "response_models": list(run.response_models),
                "snapshot_date": run.snapshot_date,
                "hallucination_failed": failed_checks,
                "finding_count": len(predictions),
            }
            return score_predictions(
                ground_truth,
                predictions,
                line_tolerance=line_tolerance,
                raw_total=len(predictions),
                raw_failed=failed_checks,
                grounded_total=len(predictions),
                grounded_passed=len(predictions) - failed_checks,
                mode=mode,
                details=details,
            )

        # B3 — evidence-grounded pipeline; Tier B is intentionally not part of it.
        ablation = review_ablation_for(mode)
        run = review_file(
            source_path,
            llm=llm,
            model=model,
            client=client,
            snapshot_date=snapshot_date,
            runs_root=runs_root,
            scan_fn=scan_fn,
            ablation=ablation,
        )
        evidence_rows = json.loads(
            (run.run_dir / "evidence.json").read_text(encoding="utf-8"))
        evidence_by_id = {row["id"]: row for row in evidence_rows}
        predictions: list[Prediction] = []
        for finding in run.result.findings:
            cwe: str | None = None
            file_label = run.file
            for evidence_id in finding.evidence_ids:
                evidence = evidence_by_id.get(evidence_id)
                if evidence is None:
                    continue
                normalized = normalize_cwe(evidence.get("cwe"))
                if normalized is not None:
                    cwe = normalized
                    file_label = str(evidence.get("file") or run.file)
                    break
            predictions.append(Prediction(
                cwe=cwe,
                line=finding.line,
                file=file_label,
                title=finding.title,
            ))

        report = run.report
        raw_stats = report.raw_hallucination
        grounded_total = len(run.result.verdicts) + len(run.result.findings)
        grounded_passed = max(
            0, grounded_total - len(report.rewritten_finding_indices))

        dismissed_total = 0
        dismissed_errors = 0
        for verdict in run.result.verdicts:
            if verdict.verdict != "dismissed":
                continue
            dismissed_total += 1
            evidence = evidence_by_id.get(verdict.evidence_id)
            if evidence is None:
                continue
            if any(
                evidence_matches_defect(
                    file=evidence.get("file"),
                    line=evidence.get("start_line"),
                    cwe=evidence.get("cwe"),
                    defect=defect,
                    ground_truth_file=ground_truth.file,
                    line_tolerance=line_tolerance,
                )
                for defect in ground_truth.defects
            ):
                dismissed_errors += 1

        details = {
            "mode": mode,
            "ablation": ablation,
            "run_id": run.run_id,
            "run_dir": str(run.run_dir),
            "prompt_version": prompt_version_for(ablation),
            "requested_model": run.requested_model,
            "response_models": list(run.response_models),
            "snapshot_date": run.snapshot_date,
            "semantic_retry_count": run.semantic_retry_count,
            "complete": report.complete,
            "evidence_count": len(evidence_rows),
            "verdict_count": len(run.result.verdicts),
            "finding_count": len(predictions),
            "rewritten_finding_count": len(report.rewritten_finding_indices),
            "raw_total": raw_stats.total_conclusions,
            "raw_failed": raw_stats.failed_conclusions,
            "note": "只统计最终 A 级结论；Tier B 不参与精确率/幻觉率",
        }
        return score_predictions(
            ground_truth,
            predictions,
            line_tolerance=line_tolerance,
            raw_total=raw_stats.total_conclusions,
            raw_failed=raw_stats.failed_conclusions,
            grounded_total=grounded_total,
            grounded_passed=grounded_passed,
            dismissed_total=dismissed_total,
            dismissed_errors=dismissed_errors,
            mode=mode,
            details=details,
        )
    except (ScanError, LLMError, B2Error, ReviewError, EvaluationError, OSError) as exc:
        return _failed_evaluation(ground_truth, str(exc), mode)


def _default_metadata(
    mode: str, model: str | None, metadata: Mapping[str, Any] | None
) -> dict[str, Any]:
    result = dict(metadata or {})
    if not result.get("model"):
        result["model"] = (
            "" if mode == MODE_B1
            else (model or llm_module.resolve_model(None))
        )
    if "prompt_version" not in result:
        result["prompt_version"] = prompt_version_for_mode(mode)
    for key in ("rule_commit", "semgrep_version", "tier_b_model"):
        result.setdefault(key, "")
    result.setdefault("timestamp", _now())
    return result


def _batch_config(
    mode: str,
    ground_truths: Sequence[GroundTruth],
    *,
    source_root: str | Path | None,
    model: str | None,
    line_tolerance: int,
) -> dict[str, Any]:
    sample_ids = "\n".join(gt.sample_id for gt in ground_truths)
    return {
        "mode": mode,
        "sample_ids_hash": hashlib.sha256(sample_ids.encode("utf-8")).hexdigest()[:16],
        "sample_count": len(ground_truths),
        "source_root": str(Path(source_root).resolve()) if source_root else "",
        "model": str(model or ""),
        "line_tolerance": int(line_tolerance),
        "prompt_version": prompt_version_for_mode(mode),
    }


def _new_output_dir(mode: str) -> Path:
    base_dir = project_root() / "data" / "eval_runs"
    base_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    suffix = 0
    while True:
        candidate = base_dir / (
            f"{stamp}-{mode.lower()}" if suffix == 0
            else f"{stamp}-{mode.lower()}-{suffix}"
        )
        try:
            candidate.mkdir(parents=False, exist_ok=False)
            return candidate
        except FileExistsError:
            suffix += 1


def _safe_name(sample_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", sample_id) or "sample"


def run_batch(
    ground_truths: Sequence[GroundTruth],
    *,
    mode: str,
    source_root: str | Path | None = None,
    output_dir: str | Path | None = None,
    runs_root: str | Path | None = None,
    model: str | None = None,
    client: Any | None = None,
    snapshot_date: str | None = None,
    line_tolerance: int = DEFAULT_LINE_TOLERANCE,
    concurrency: int = 2,
    resume: bool = False,
    metadata: Mapping[str, Any] | None = None,
    evaluator: Callable[[GroundTruth], SampleEvaluation] | None = None,
) -> BatchResult:
    """Run one mode over a batch of samples, persisting per-sample results."""
    mode = mode.upper()
    if mode not in MODES:
        raise EvaluationError(f"unknown evaluation mode: {mode}")
    samples = list(ground_truths)
    if not samples:
        raise EvaluationError("no ground-truth samples to evaluate")
    if resume and output_dir is None:
        raise EvaluationError("resume requires an explicit output_dir")

    out_dir = Path(output_dir) if output_dir is not None else _new_output_dir(mode)
    out_dir.mkdir(parents=True, exist_ok=True)
    samples_dir = out_dir / "samples"
    samples_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_dir / "run.json"
    config = _batch_config(
        mode,
        samples,
        source_root=source_root,
        model=model,
        line_tolerance=line_tolerance,
    )

    manifest: dict[str, Any]
    if resume and manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("config") != config:
            raise EvaluationError(
                "resume config mismatch: run.json differs from current mode / "
                "samples / source_root / model / line_tolerance")
    else:
        if manifest_path.exists() and not resume:
            raise EvaluationError(
                f"output directory already contains a run: {out_dir} "
                "(pass resume=True to continue)")
        manifest = {
            "config": config,
            "started_at": _now(),
            "updated_at": _now(),
            "ground_truth_count": len(samples),
        }
        _write_json(manifest_path, manifest)

    restored: dict[str, SampleEvaluation] = {}
    if resume:
        for path in sorted(samples_dir.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("status") != "completed":
                    continue
                restored[str(data["sample_id"])] = _evaluation_from_payload(data)
            except (OSError, ValueError, KeyError):
                continue

    results: dict[str, SampleEvaluation] = {}
    pending: list[GroundTruth] = []
    for ground_truth in samples:
        existing = restored.get(ground_truth.sample_id)
        if existing is not None and existing.error is None:
            results[ground_truth.sample_id] = existing
        else:
            pending.append(ground_truth)

    def run_one(ground_truth: GroundTruth) -> SampleEvaluation:
        if evaluator is not None:
            evaluation = evaluator(ground_truth)
            if not evaluation.mode:
                evaluation.mode = mode
            return evaluation
        return evaluate_one(
            ground_truth,
            mode=mode,
            source_root=source_root,
            model=model,
            client=client,
            snapshot_date=snapshot_date,
            runs_root=runs_root,
            line_tolerance=line_tolerance,
        )

    def execute(ground_truth: GroundTruth) -> SampleEvaluation:
        try:
            evaluation = run_one(ground_truth)
        except Exception as exc:  # noqa: BLE001 - one bad sample must not kill the batch
            evaluation = _failed_evaluation(
                ground_truth, f"{type(exc).__name__}: {exc}", mode)
        payload = _evaluation_payload(evaluation)
        _write_json(samples_dir / f"{_safe_name(ground_truth.sample_id)}.json", payload)
        return evaluation

    workers = max(1, min(int(concurrency), len(pending) or 1))
    if pending and workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(execute, gt) for gt in pending]
            for future in as_completed(futures):
                evaluation = future.result()
                results[evaluation.ground_truth.sample_id] = evaluation
    else:
        for ground_truth in pending:
            evaluation = execute(ground_truth)
            results[evaluation.ground_truth.sample_id] = evaluation

    evaluations = [results[gt.sample_id] for gt in samples]
    completed = [item for item in evaluations if not item.error]
    failed = [item for item in evaluations if item.error]

    meta = _default_metadata(mode, model, metadata)
    csv_path = write_metrics_csv(
        out_dir / "metrics.csv",
        completed,
        metadata=meta,
        errors=[(item.ground_truth.sample_id, item.error or "") for item in failed],
    )
    manifest["updated_at"] = _now()
    manifest["completed_count"] = len(completed)
    manifest["failed_count"] = len(failed)
    manifest["metadata"] = meta
    manifest["csv"] = str(csv_path)
    _write_json(manifest_path, manifest)

    return BatchResult(
        evaluations=evaluations,
        completed=completed,
        failed=failed,
        output_dir=out_dir,
        csv_path=csv_path,
        manifest=manifest,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.evaluate",
        description=(
            "Batch evaluation runner: B1 (Semgrep) / B2 (LLM only) / B3 (full) "
            "/ B3-NV (no verdicts) / B3-NC34 (no C3-C4) / B3-NR (no retry)."
        ),
    )
    parser.add_argument("--mode", choices=MODES, required=True)
    parser.add_argument("--ground-truth", required=True,
                        help="BuggyService JSON or OWASP expectedresults CSV")
    parser.add_argument("--source-root", default=None,
                        help="base directory for relative GT file paths (e.g. owasp-bench)")
    parser.add_argument("--output", default=None, help="eval run output directory")
    parser.add_argument("--model", default=None, help="requested model id")
    parser.add_argument("--snapshot-date", default=None)
    parser.add_argument("--line-tolerance", type=int, default=DEFAULT_LINE_TOLERANCE)
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--sample-id", action="append", default=[],
                        help="restrict to a sample id (repeatable)")
    parser.add_argument("--rule-commit", default=None)
    parser.add_argument("--semgrep-version", default=None)
    parser.add_argument("--tier-b-model", default=None)
    args = parser.parse_args(argv)

    gt_path = Path(args.ground_truth)
    try:
        if gt_path.suffix.lower() == ".json":
            ground_truths = load_ground_truth(gt_path)
            if args.sample_id:
                wanted = set(args.sample_id)
                ground_truths = [gt for gt in ground_truths if gt.sample_id in wanted]
            if args.limit is not None:
                ground_truths = ground_truths[:args.limit]
        else:
            ground_truths = load_ground_truth(
                gt_path,
                sample_ids=args.sample_id or None,
                limit=args.limit,
            )
        metadata: dict[str, Any] = {}
        if args.rule_commit is not None:
            metadata["rule_commit"] = args.rule_commit
        if args.semgrep_version is not None:
            metadata["semgrep_version"] = args.semgrep_version
        if args.tier_b_model is not None:
            metadata["tier_b_model"] = args.tier_b_model
        batch = run_batch(
            ground_truths,
            mode=args.mode,
            source_root=args.source_root,
            output_dir=args.output,
            model=args.model,
            snapshot_date=args.snapshot_date,
            line_tolerance=args.line_tolerance,
            concurrency=args.concurrency,
            resume=args.resume,
            metadata=metadata,
        )
    except (EvaluationError, ScanError, LLMError, B2Error, ReviewError, OSError, ValueError) as exc:
        print(f"evaluation failed: {exc}", file=sys.stderr)
        return 1

    rates = compute_rates(aggregate(batch.completed))
    print(f"mode: {args.mode}  completed: {len(batch.completed)}  "
          f"failed: {len(batch.failed)}")
    print(f"csv: {batch.csv_path}")
    for name, value in rates.items():
        rendered = "N/A" if value is None else f"{value:.4f}"
        print(f"  {name}: {rendered}")
    return 0


__all__ = [
    "B3_ABLATIONS",
    "BatchResult",
    "EvaluationError",
    "MODE_B1",
    "MODE_B2",
    "MODE_B3",
    "MODE_B3_NO_C3C4",
    "MODE_B3_NO_RETRY",
    "MODE_B3_NO_VERDICTS",
    "MODES",
    "default_metadata",
    "evaluate_one",
    "evaluation_from_payload",
    "evaluation_payload",
    "main",
    "prompt_version_for_mode",
    "review_ablation_for",
    "resolve_source",
    "run_batch",
]


if __name__ == "__main__":
    raise SystemExit(main())

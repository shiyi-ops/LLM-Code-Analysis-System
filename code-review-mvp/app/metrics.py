"""Evaluation metrics and ground-truth loading (FR-08 / requirement §5.2).

The module is pure (no network, no DB, no LLM) so every number in a thesis CSV
can be recomputed from the stored per-sample counts.

Matching protocol
-----------------
* A prediction is matched to a ground-truth defect one-to-one when the file,
  CWE and line (``±`` ``line_tolerance``, default 2) agree.  If the ground truth
  has no line annotation (OWASP Benchmark's ``expectedresults`` CSV has none),
  only file + CWE are compared.
* ``line_hit_rate`` is computed over predictions that have ground-truth line
  annotations available: a prediction hits when its line is within the
  tolerance of *any* defect line in the same file (regardless of CWE).  When a
  dataset carries no line numbers the value is undefined (``None``) rather than
  a misleading zero.
* Undefined ratios (zero denominator / not applicable) are ``None`` and are
  written as empty cells in CSV.
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

DEFAULT_LINE_TOLERANCE = 2

METRIC_NAMES: tuple[str, ...] = (
    "precision",
    "recall",
    "f1",
    "line_hit_rate",
    "raw_hallucination_rate",
    "grounded_rate",
    "residual_hallucination_rate",
    "dismissal_error_rate",
)

CSV_COLUMNS: tuple[str, ...] = (
    "sample_id",
    "file",
    "is_vulnerable",
    "finding_total",
    "matched_findings",
    "defect_total",
    "line_hit",
    "line_applicable",
    "raw_total",
    "raw_failed",
    "grounded_total",
    "grounded_passed",
    "dismissed_total",
    "dismissed_errors",
    "precision",
    "recall",
    "f1",
    "line_hit_rate",
    "raw_hallucination_rate",
    "grounded_rate",
    "residual_hallucination_rate",
    "dismissal_error_rate",
    "model",
    "prompt_version",
    "rule_commit",
    "semgrep_version",
    "tier_b_model",
    "sample_count",
    "timestamp",
    "error",
)


def normalize_cwe(value: object) -> str | None:
    """Normalise ``89`` / ``cwe-89`` / ``CWE-89: ...`` to ``CWE-89``."""
    if value is None:
        return None
    text = str(value).strip().upper()
    if not text:
        return None
    text = text.split(":", 1)[0].strip()
    if text.startswith("CWE"):
        text = text[3:].lstrip("-_: ")
    digits = "".join(ch for ch in text if ch.isdigit())
    if not digits:
        return None
    return f"CWE-{int(digits)}"


def normalize_file(value: object) -> str:
    if value is None:
        return ""
    text = str(value).strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text


def same_file(left: str | None, right: str | None) -> bool:
    """Compare files; fall back to basename so relative/absolute paths match."""
    if left is None or right is None:
        return True
    a, b = normalize_file(left), normalize_file(right)
    if a == b:
        return True
    if a and b and Path(a).name == Path(b).name:
        return True
    return False


def _line_matches(prediction_line: int | None, defect_line: int | None,
                  tolerance: int) -> bool:
    if defect_line is None:
        return True
    if prediction_line is None:
        return False
    return abs(int(prediction_line) - int(defect_line)) <= tolerance


@dataclass(frozen=True)
class Defect:
    cwe: str | None
    line: int | None = None
    file: str | None = None
    severity: str | None = None
    title: str = ""
    defect_id: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)


@dataclass(frozen=True)
class Prediction:
    cwe: str | None
    line: int | None
    file: str | None = None
    title: str = ""
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)


@dataclass(frozen=True)
class GroundTruth:
    sample_id: str
    file: str | None
    defects: tuple[Defect, ...]
    is_vulnerable: bool | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @property
    def line_annotated(self) -> bool:
        """True when at least one defect carries a line number."""

        return any(d.line is not None for d in self.defects)


@dataclass
class MetricCounts:
    samples_completed: int = 0
    samples_failed: int = 0
    finding_total: int = 0
    matched_findings: int = 0
    defect_total: int = 0
    line_hit: int = 0
    line_applicable: int = 0
    raw_total: int = 0
    raw_failed: int = 0
    grounded_total: int = 0
    grounded_passed: int = 0
    dismissed_total: int = 0
    dismissed_errors: int = 0

    def add(self, other: "MetricCounts") -> None:
        for name in (
            "samples_completed", "samples_failed", "finding_total",
            "matched_findings", "defect_total", "line_hit", "line_applicable",
            "raw_total", "raw_failed", "grounded_total", "grounded_passed",
            "dismissed_total", "dismissed_errors",
        ):
            setattr(self, name, getattr(self, name) + getattr(other, name))


@dataclass(frozen=True)
class MatchResult:
    predictions: tuple[Prediction, ...]
    pairs: tuple[tuple[int, int], ...]  # (prediction index, defect index)
    matched_predictions: frozenset[int]
    matched_defects: frozenset[int]
    line_hits: tuple[bool, ...]
    line_annotated: bool


@dataclass
class SampleEvaluation:
    ground_truth: GroundTruth
    counts: MetricCounts
    metrics: dict[str, float | None]
    match: MatchResult
    mode: str = ""
    error: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def metric_row(self) -> dict[str, Any]:
        counts = self.counts
        row: dict[str, Any] = {
            "sample_id": self.ground_truth.sample_id,
            "file": self.ground_truth.file or "",
            "is_vulnerable": (
                "" if self.ground_truth.is_vulnerable is None
                else str(self.ground_truth.is_vulnerable).lower()
            ),
            "finding_total": counts.finding_total,
            "matched_findings": counts.matched_findings,
            "defect_total": counts.defect_total,
            "line_hit": counts.line_hit,
            "line_applicable": counts.line_applicable,
            "raw_total": counts.raw_total,
            "raw_failed": counts.raw_failed,
            "grounded_total": counts.grounded_total,
            "grounded_passed": counts.grounded_passed,
            "dismissed_total": counts.dismissed_total,
            "dismissed_errors": counts.dismissed_errors,
            "error": self.error or "",
        }
        for name in METRIC_NAMES:
            value = self.metrics.get(name)
            row[name] = "" if value is None else round(float(value), 6)
        return row


def match_predictions(
    ground_truth: GroundTruth,
    predictions: Sequence[Prediction],
    *,
    line_tolerance: int = DEFAULT_LINE_TOLERANCE,
) -> MatchResult:
    """One-to-one greedy matching of predictions to ground-truth defects."""

    used: set[int] = set()
    pairs: list[tuple[int, int]] = []
    matched_predictions: set[int] = set()
    for index, prediction in enumerate(predictions):
        pred_cwe = normalize_cwe(prediction.cwe)
        if pred_cwe is None:
            continue
        for position, defect in enumerate(ground_truth.defects):
            if position in used:
                continue
            if normalize_cwe(defect.cwe) != pred_cwe:
                continue
            if not same_file(prediction.file, defect.file or ground_truth.file):
                continue
            if not _line_matches(prediction.line, defect.line, line_tolerance):
                continue
            used.add(position)
            matched_predictions.add(index)
            pairs.append((index, position))
            break

    line_annotated = ground_truth.line_annotated
    line_hits: list[bool] = []
    for prediction in predictions:
        hit = False
        if line_annotated and prediction.line is not None:
            for defect in ground_truth.defects:
                if defect.line is None:
                    continue
                if not same_file(prediction.file, defect.file or ground_truth.file):
                    continue
                if abs(int(prediction.line) - int(defect.line)) <= line_tolerance:
                    hit = True
                    break
        line_hits.append(hit)

    return MatchResult(
        predictions=tuple(predictions),
        pairs=tuple(pairs),
        matched_predictions=frozenset(matched_predictions),
        matched_defects=frozenset(used),
        line_hits=tuple(line_hits),
        line_annotated=line_annotated,
    )


def compute_rates(counts: MetricCounts) -> dict[str, float | None]:
    precision = (
        counts.matched_findings / counts.finding_total
        if counts.finding_total else None
    )
    recall = (
        counts.matched_findings / counts.defect_total
        if counts.defect_total else None
    )
    f1: float | None
    if precision is None or recall is None:
        f1 = None
    elif precision + recall == 0:
        f1 = 0.0
    else:
        f1 = 2 * precision * recall / (precision + recall)
    return {
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "line_hit_rate": (
            counts.line_hit / counts.line_applicable
            if counts.line_applicable else None
        ),
        "raw_hallucination_rate": (
            counts.raw_failed / counts.raw_total
            if counts.raw_total else None
        ),
        "grounded_rate": (
            counts.grounded_passed / counts.grounded_total
            if counts.grounded_total else None
        ),
        "residual_hallucination_rate": (
            1.0 - precision if precision is not None else None
        ),
        "dismissal_error_rate": (
            counts.dismissed_errors / counts.dismissed_total
            if counts.dismissed_total else None
        ),
    }


def evaluate_sample(
    ground_truth: GroundTruth,
    predictions: Sequence[Prediction],
    *,
    line_tolerance: int = DEFAULT_LINE_TOLERANCE,
    raw_total: int = 0,
    raw_failed: int = 0,
    grounded_total: int = 0,
    grounded_passed: int = 0,
    dismissed_total: int = 0,
    dismissed_errors: int = 0,
    mode: str = "",
    details: Mapping[str, Any] | None = None,
    error: str | None = None,
) -> SampleEvaluation:
    match = match_predictions(
        ground_truth, predictions, line_tolerance=line_tolerance)
    counts = MetricCounts(
        samples_completed=0 if error else 1,
        samples_failed=1 if error else 0,
        finding_total=len(predictions),
        matched_findings=len(match.pairs),
        defect_total=len(ground_truth.defects),
        line_hit=sum(1 for hit in match.line_hits if hit),
        line_applicable=(
            len(predictions) if match.line_annotated else 0
        ),
        raw_total=raw_total,
        raw_failed=raw_failed,
        grounded_total=grounded_total,
        grounded_passed=grounded_passed,
        dismissed_total=dismissed_total,
        dismissed_errors=dismissed_errors,
    )
    return SampleEvaluation(
        ground_truth=ground_truth,
        counts=counts,
        metrics={} if error else compute_rates(counts),
        match=match,
        mode=mode,
        error=error,
        details=dict(details or {}),
    )


def aggregate(evaluations: Iterable[SampleEvaluation]) -> MetricCounts:
    total = MetricCounts()
    for evaluation in evaluations:
        total.add(evaluation.counts)
    return total


def evidence_matches_defect(
    *,
    file: str | None,
    line: int | None,
    cwe: str | None,
    defect: Defect,
    ground_truth_file: str | None = None,
    line_tolerance: int = DEFAULT_LINE_TOLERANCE,
) -> bool:
    """Whether a static-analysis evidence item points at a true-positive defect."""

    if normalize_cwe(cwe) != normalize_cwe(defect.cwe):
        return False
    if not same_file(file, defect.file or ground_truth_file):
        return False
    return _line_matches(line, defect.line, line_tolerance)


def _buggy_ground_truth(data: Mapping[str, Any]) -> GroundTruth:
    sample = normalize_file(data.get("sample") or data.get("file") or "")
    if not sample:
        raise ValueError("ground truth JSON is missing 'sample'")
    defects: list[Defect] = []
    for item in data.get("defects") or []:
        if not isinstance(item, Mapping):
            continue
        defects.append(Defect(
            cwe=normalize_cwe(item.get("cwe")),
            line=int(item["line"]) if item.get("line") is not None else None,
            file=sample,
            severity=str(item.get("severity")) if item.get("severity") else None,
            title=str(item.get("title") or ""),
            defect_id=str(item.get("id")) if item.get("id") is not None else None,
            raw=dict(item),
        ))
    metadata = {
        "schema_version": data.get("schema_version"),
        "matching_policy": data.get("matching_policy"),
        "toolchain": data.get("toolchain"),
        "summary": data.get("summary"),
    }
    return GroundTruth(
        sample_id=Path(sample).stem,
        file=sample,
        defects=tuple(defects),
        is_vulnerable=True,
        metadata=metadata,
    )


def load_buggy_service_ground_truth(path: str | Path) -> GroundTruth:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, Mapping):
        raise ValueError("ground truth JSON must be an object")
    return _buggy_ground_truth(data)


def load_owasp_ground_truth(
    csv_path: str | Path,
    *,
    sample_root: str = "src/main/java/org/owasp/benchmark/testcode",
    sample_ids: Iterable[str] | None = None,
    limit: int | None = None,
) -> list[GroundTruth]:
    """Parse OWASP Benchmark ``expectedresults-*.csv`` into ground truths."""

    wanted = set(sample_ids) if sample_ids is not None else None
    results: list[GroundTruth] = []
    path = Path(csv_path)
    with path.open("r", encoding="utf-8", newline="") as handle:
        rows = [
            row for row in csv.reader(handle)
            if row and not row[0].lstrip().startswith("#")
        ]
    for row in rows:
        if len(row) < 4:
            continue
        sample_id = row[0].strip()
        if wanted is not None and sample_id not in wanted:
            continue
        category = row[1].strip()
        is_vulnerable = row[2].strip().lower() in {"true", "1", "yes"}
        cwe = normalize_cwe(row[3])
        file = normalize_file(f"{sample_root}/{sample_id}.java")
        defects: list[Defect] = []
        if is_vulnerable and cwe:
            defects.append(Defect(
                cwe=cwe,
                line=None,
                file=file,
                severity=None,
                title=category,
                defect_id=f"{category}:{cwe}",
                raw={"category": category, "cwe": cwe},
            ))
        results.append(GroundTruth(
            sample_id=sample_id,
            file=file,
            defects=tuple(defects),
            is_vulnerable=is_vulnerable,
            metadata={"category": category, "cwe": cwe, "source": str(path)},
        ))
        if limit is not None and len(results) >= limit:
            break
    return results


def load_ground_truth(path: str | Path, *, format_hint: str | None = None,
                      **kwargs: Any) -> list[GroundTruth]:
    """Load either the BuggyService JSON or the OWASP expected-results CSV."""

    path = Path(path)
    hint = (format_hint or path.suffix.lstrip(".")).lower()
    if hint == "csv":
        return load_owasp_ground_truth(path, **kwargs)
    if hint == "json":
        return [load_buggy_service_ground_truth(path)]
    raise ValueError(f"unsupported ground truth format: {path.suffix}")


def _csv_value(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value).lower()
    return value


def write_metrics_csv(
    path: str | Path,
    evaluations: Sequence[SampleEvaluation],
    *,
    metadata: Mapping[str, Any] | None = None,
    errors: Sequence[tuple[str, str]] | None = None,
) -> Path:
    """Write per-sample counts/ratios plus an aggregate row."""

    meta = dict(metadata or {})
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    total = aggregate(evaluations)
    aggregate_metrics = compute_rates(total)
    aggregate_row = {
        "sample_id": "__aggregate__",
        "file": "",
        "is_vulnerable": "",
        "finding_total": total.finding_total,
        "matched_findings": total.matched_findings,
        "defect_total": total.defect_total,
        "line_hit": total.line_hit,
        "line_applicable": total.line_applicable,
        "raw_total": total.raw_total,
        "raw_failed": total.raw_failed,
        "grounded_total": total.grounded_total,
        "grounded_passed": total.grounded_passed,
        "dismissed_total": total.dismissed_total,
        "dismissed_errors": total.dismissed_errors,
        "precision": _csv_value(
            None if aggregate_metrics["precision"] is None
            else round(aggregate_metrics["precision"], 6)),
        "recall": _csv_value(
            None if aggregate_metrics["recall"] is None
            else round(aggregate_metrics["recall"], 6)),
        "f1": _csv_value(
            None if aggregate_metrics["f1"] is None
            else round(aggregate_metrics["f1"], 6)),
        "line_hit_rate": _csv_value(
            None if aggregate_metrics["line_hit_rate"] is None
            else round(aggregate_metrics["line_hit_rate"], 6)),
        "raw_hallucination_rate": _csv_value(
            None if aggregate_metrics["raw_hallucination_rate"] is None
            else round(aggregate_metrics["raw_hallucination_rate"], 6)),
        "grounded_rate": _csv_value(
            None if aggregate_metrics["grounded_rate"] is None
            else round(aggregate_metrics["grounded_rate"], 6)),
        "residual_hallucination_rate": _csv_value(
            None if aggregate_metrics["residual_hallucination_rate"] is None
            else round(aggregate_metrics["residual_hallucination_rate"], 6)),
        "dismissal_error_rate": _csv_value(
            None if aggregate_metrics["dismissal_error_rate"] is None
            else round(aggregate_metrics["dismissal_error_rate"], 6)),
        "error": "",
    }
    rows: list[dict[str, Any]] = []
    for evaluation in evaluations:
        row = evaluation.metric_row()
        rows.append(row)
    for sample_id, error in errors or []:
        rows.append({"sample_id": sample_id, "error": error})
    for row in rows:
        for key in CSV_COLUMNS:
            row[key] = _csv_value(row.get(key))
    for key in ("model", "prompt_version", "rule_commit", "semgrep_version",
                "tier_b_model", "timestamp", "error"):
        aggregate_row.setdefault(key, "")
    for key in ("model", "prompt_version", "rule_commit", "semgrep_version",
                "tier_b_model", "sample_count", "timestamp"):
        aggregate_row[key] = _csv_value(meta.get(key, aggregate_row.get(key)))
    aggregate_row["sample_count"] = total.samples_completed
    for row in rows:
        for key in ("model", "prompt_version", "rule_commit", "semgrep_version",
                    "tier_b_model", "sample_count", "timestamp"):
            row.setdefault(key, "")
            row[key] = _csv_value(meta.get(key, row[key]))
    rows.append(aggregate_row)
    with target.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(CSV_COLUMNS))
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in CSV_COLUMNS})
    return target


__all__ = [
    "CSV_COLUMNS",
    "DEFAULT_LINE_TOLERANCE",
    "Defect",
    "GroundTruth",
    "METRIC_NAMES",
    "MatchResult",
    "MetricCounts",
    "Prediction",
    "SampleEvaluation",
    "aggregate",
    "compute_rates",
    "evaluate_sample",
    "evidence_matches_defect",
    "load_buggy_service_ground_truth",
    "load_ground_truth",
    "load_owasp_ground_truth",
    "match_predictions",
    "normalize_cwe",
    "normalize_file",
    "same_file",
    "write_metrics_csv",
]

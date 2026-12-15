"""M2 review orchestrator and CLI.

The loop is deliberately small and synchronous:

    scan -> evidence -> context -> prompt -> LLM -> validate
          -> at most one semantic retry -> artifacts

It owns no database and no frontend state.  Every run is written to
``data/runs/<run-id>/`` (or ``runs_root``) so the same result can be audited
offline.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import llm as llm_module
from .evidence import (
    Context,
    Evidence,
    EvidenceError,
    build_context,
    build_evidence,
    to_json,
)
from .llm import LLMError, LLMReview, AttemptRecord, resolve_model
from .prompt import build_prompt
from .scanner import Finding, ScanError, normalize_path, project_root
from .scanner import scan as scan_file
from .schemas import ReviewResult, ValidatedReviewResult, ValidationReport
from .validator import validate_review

PROMPT_VERSION = "m2-v1"


class ReviewError(RuntimeError):
    """The review pipeline failed before it could produce a result."""


@dataclass
class LLMCallRecord:
    """One model call (initial or semantic retry), including all attempts."""

    call: int
    stage: str
    requested_model: str
    status: str
    attempts: list[AttemptRecord]
    result: ReviewResult | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "call": self.call,
            "stage": self.stage,
            "requested_model": self.requested_model,
            "status": self.status,
            "error": self.error,
            "result": self.result.model_dump() if self.result is not None else None,
            "attempts": [_attempt_dict(item) for item in self.attempts],
        }


@dataclass
class RunResult:
    """Return value of ``review_file``; the artifacts mirror these fields."""

    run_id: str
    run_dir: Path
    file: str
    evidence_count: int
    result: ValidatedReviewResult
    report: ValidationReport
    llm_calls: list[LLMCallRecord]
    requested_model: str
    response_models: list[str]
    snapshot_date: str
    semantic_retry_count: int
    initial_feedback: str | None = None
    initial_report: ValidationReport | None = None


def _attempt_dict(item: Any) -> dict[str, Any]:
    if hasattr(item, "to_dict"):
        return item.to_dict()
    if isinstance(item, dict):
        return item
    return {
        "stage": getattr(item, "stage", None),
        "attempt": getattr(item, "attempt", None),
        "ok": getattr(item, "ok", None),
        "error": getattr(item, "error", None),
        "response_model": getattr(item, "response_model", None),
        "response": getattr(item, "response", None),
    }


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _new_run_id(runs_root: Path) -> str:
    base = datetime.now().strftime("%Y%m%d-%H%M%S")
    candidate = base
    suffix = 1
    while (runs_root / candidate).exists():
        suffix += 1
        candidate = f"{base}-{suffix}"
    return candidate


def _response_models(calls: list[LLMCallRecord]) -> list[str]:
    models: list[str] = []
    for call in calls:
        for attempt in call.attempts:
            model = getattr(attempt, "response_model", None)
            if isinstance(attempt, dict):
                model = attempt.get("response_model")
            if model and model not in models:
                models.append(str(model))
    return models


def review_file(
    target: str | Path,
    *,
    llm: Any | None = None,
    model: str | None = None,
    client: Any | None = None,
    snapshot_date: str | None = None,
    runs_root: str | Path | None = None,
    scan_fn: Callable[[Path], list[Finding]] | None = None,
) -> RunResult:
    """Scan, review and validate one file, writing all run artifacts.

    ``llm`` / ``scan_fn`` are injection seams for offline tests; production
    passes neither and uses semgrep + the DeepSeek adapter.
    """
    root = project_root()
    target_path = Path(target)
    if not target_path.is_absolute():
        target_path = root / target_path
    target_path = target_path.resolve()
    if not target_path.is_file():
        raise ReviewError(f"target file does not exist: {target_path}")

    try:
        file_code = target_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ReviewError(f"source is not UTF-8: {target_path}") from exc

    file_name = normalize_path(target_path)
    source_lines = file_code.splitlines()

    scan_call = scan_fn if scan_fn is not None else scan_file
    findings = scan_call(target_path)
    evidences = build_evidence(
        findings, root=root, sources={file_name: source_lines})
    context = build_context(file_name, file_code, evidences)

    runs_base = (
        Path(runs_root) if runs_root is not None else root / "data" / "runs"
    )
    runs_base.mkdir(parents=True, exist_ok=True)
    run_id = _new_run_id(runs_base)
    run_dir = runs_base / run_id
    run_dir.mkdir(parents=True, exist_ok=False)

    # Artifacts that exist before/while the model is called: even a failed
    # call leaves behind the evidence, prompt and any received attempts.
    (run_dir / "evidence.json").write_text(to_json(evidences), encoding="utf-8")
    (run_dir / "prompt.txt").write_text(
        build_prompt(context), encoding="utf-8")

    llm_calls: list[LLMCallRecord] = []

    def write_llm_calls() -> None:
        _write_json(
            run_dir / "llm_response.json",
            [call.to_dict() for call in llm_calls],
        )

    def invoke(
        stage: str,
        *,
        feedback: str | None = None,
        previous: ReviewResult | None = None,
    ) -> LLMReview:
        try:
            if llm is not None:
                response = llm.review_with_attempts(
                    context,
                    feedback=feedback,
                    previous=previous,
                    stage=stage,
                )
                requested = response.requested_model
            else:
                requested = resolve_model(model)
                response = llm_module.review_with_attempts(
                    context,
                    feedback=feedback,
                    previous=previous,
                    model=model,
                    client=client,
                    snapshot_date=snapshot_date,
                    stage=stage,
                )
        except LLMError as exc:
            requested_on_error = (
                resolve_model(model) if llm is None else (model or "")
            )
            llm_calls.append(LLMCallRecord(
                call=len(llm_calls) + 1,
                stage=stage,
                requested_model=requested_on_error,
                status="error",
                attempts=list(exc.attempts),
                error=str(exc),
            ))
            write_llm_calls()
            raise
        llm_calls.append(LLMCallRecord(
            call=len(llm_calls) + 1,
            stage=stage,
            requested_model=response.requested_model,
            status="ok",
            attempts=list(response.attempts),
            result=response.result,
        ))
        write_llm_calls()
        return response

    initial_response = invoke("initial")
    first_result = initial_response.result
    initial_validated, initial_report = validate_review(
        first_result, evidences, context.total_lines)

    final_validated = initial_validated
    final_report = initial_report
    final_response = initial_response
    semantic_retry_count = 0
    initial_feedback: str | None = None

    if initial_report.needs_retry:
        initial_feedback = initial_report.retry_feedback
        (run_dir / "prompt_retry.txt").write_text(
            build_prompt(
                context,
                feedback=initial_report.retry_feedback,
                previous=first_result,
            ),
            encoding="utf-8",
        )
        retry_response = invoke(
            "semantic_retry",
            feedback=initial_report.retry_feedback,
            previous=first_result,
        )
        semantic_retry_count = 1
        final_response = retry_response
        final_validated, final_report = validate_review(
            retry_response.result, evidences, context.total_lines)

    requested_model = final_response.requested_model
    response_models = _response_models(llm_calls)
    snapshot = final_response.snapshot_date
    generated_at = datetime.now(timezone.utc).isoformat()

    meta = {
        "run_id": run_id,
        "file": file_name,
        "source_path": str(target_path),
        "total_lines": context.total_lines,
        "evidence_count": len(evidences),
        "evidence_ids": [ev.id for ev in evidences],
        "prompt_version": PROMPT_VERSION,
        "requested_model": requested_model,
        "response_models": response_models,
        "snapshot_date": snapshot,
        "generated_at": generated_at,
    }
    _write_json(run_dir / "meta.json", meta)

    result_payload = {
        "run_id": run_id,
        "file": file_name,
        "review_result": final_validated.model_dump(),
        "validation_report": final_report.model_dump(),
        "initial_validation_report": (
            initial_report.model_dump() if semantic_retry_count else None
        ),
        "retries": {
            "semantic_retried": semantic_retry_count > 0,
            "semantic_retry_count": semantic_retry_count,
            "initial_needs_retry": initial_report.needs_retry,
            "initial_feedback": initial_feedback,
            "schema_attempts": sum(len(call.attempts) for call in llm_calls),
        },
        "requested_model": requested_model,
        "response_models": response_models,
        "snapshot_date": snapshot,
    }
    _write_json(run_dir / "result.json", result_payload)

    return RunResult(
        run_id=run_id,
        run_dir=run_dir,
        file=file_name,
        evidence_count=len(evidences),
        result=final_validated,
        report=final_report,
        llm_calls=llm_calls,
        requested_model=requested_model,
        response_models=response_models,
        snapshot_date=snapshot,
        semantic_retry_count=semantic_retry_count,
        initial_feedback=initial_feedback,
        initial_report=initial_report if semantic_retry_count else None,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.review",
        description="Semgrep evidence + DeepSeek evidence-grounded review (M2).",
    )
    parser.add_argument("target", help="Java file or directory to review")
    parser.add_argument(
        "--model",
        default=None,
        help="requested model id (default: DEEPSEEK_MODEL or deepseek-flash)",
    )
    parser.add_argument(
        "--runs-root",
        default=None,
        help="directory for run artifacts (default: data/runs)",
    )
    args = parser.parse_args(argv)

    try:
        run = review_file(
            args.target,
            model=args.model,
            runs_root=args.runs_root,
        )
    except (ReviewError, ScanError, EvidenceError, LLMError) as exc:
        print(f"review failed: {exc}", file=sys.stderr)
        return 1

    print(f"run: {run.run_dir}")
    print(f"file: {run.file}")
    print(f"model: {run.requested_model} "
          f"(response: {', '.join(run.response_models) or '-'})")
    print(f"snapshot: {run.snapshot_date}")
    print(f"evidence: {run.evidence_count}")
    print(f"verdicts: {len(run.result.verdicts)}  "
          f"findings: {len(run.result.findings)}")
    print(f"complete: {run.report.complete}  "
          f"semantic_retry: {run.semantic_retry_count}")
    print(f"result: {run.run_dir / 'result.json'}")
    return 0


__all__ = [
    "LLMCallRecord",
    "PROMPT_VERSION",
    "ReviewError",
    "RunResult",
    "main",
    "review_file",
]


if __name__ == "__main__":
    raise SystemExit(main())

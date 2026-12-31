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
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import llm as llm_module
from .diff_review import (
    DIFF_MAX_BYTES,
    DiffBatch,
    DiffError,
    DiffFile,
    DiffFileRun,
    diff_context_default,
    dropped_summary,
    filter_findings,
    git_diff,
    parse_unified_diff,
)
from .evidence import (
    Context,
    Evidence,
    EvidenceError,
    build_context,
    build_evidence,
    to_json,
)
from .llm import LLMError, LLMReview, LLMReviewNoVerdicts, AttemptRecord, resolve_model
from .prompt import build_prompt
from .scanner import Finding, ScanError, project_root
from .scanner import (
    effective_disabled_rule_ids,
    parse_disabled_rule_ids,
    rules_commit,
    scan as scan_file,
    scan_with_raw,
)
from .schemas import (
    ReviewResult,
    ReviewResultNoVerdicts,
    ValidatedReviewResult,
    ValidationReport,
)
from .tier_b import token_usage_sum
from .validator import validate_review

PROMPT_VERSION = "m2-v1"
PROMPT_VERSION_NO_VERDICTS = "m2-v1-noverdicts"
ABLATION_NO_VERDICTS = "no_verdicts"
ABLATION_NO_C3C4 = "no_c3c4"
ABLATION_NO_RETRY = "no_retry"
ABLATIONS = (ABLATION_NO_VERDICTS, ABLATION_NO_C3C4, ABLATION_NO_RETRY)


def prompt_version_for(ablation: str | None) -> str:
    """Prompt version recorded in artifacts/CSV for this ablation."""
    return (
        PROMPT_VERSION_NO_VERDICTS
        if ablation == ABLATION_NO_VERDICTS
        else PROMPT_VERSION
    )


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
    ablation: str | None = None
    diff_path: Path | None = None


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


def _new_run_dir(runs_root: Path) -> tuple[str, Path]:
    """Create a unique run directory atomically (safe under concurrency)."""
    base = datetime.now().strftime("%Y%m%d-%H%M%S")
    suffix = 0
    while True:
        candidate = base if suffix == 0 else f"{base}-{suffix}"
        run_dir = runs_root / candidate
        try:
            run_dir.mkdir(parents=False, exist_ok=False)
            return candidate, run_dir
        except FileExistsError:
            suffix += 1
        except FileNotFoundError:
            runs_root.mkdir(parents=True, exist_ok=True)


def _display_name(target_path: Path, root: Path) -> str:
    """Return the file path relative to ``root`` (the review's repo root)."""
    candidate = Path(target_path)
    if not candidate.is_absolute():
        return candidate.as_posix()
    resolved = candidate.resolve()
    for base in (root.resolve(), project_root().resolve()):
        try:
            return resolved.relative_to(base).as_posix()
        except ValueError:
            continue
    return resolved.as_posix()


def _ranges(numbers: Iterable[int]) -> list[list[int]]:
    """Compress line numbers into inclusive ``[start, end]`` ranges."""
    ordered = sorted(set(numbers))
    ranges: list[list[int]] = []
    start: int | None = None
    prev: int | None = None
    for number in ordered:
        if start is None:
            start = prev = number
        elif number == prev + 1:
            prev = number
        else:
            ranges.append([start, prev])
            start = prev = number
    if start is not None and prev is not None:
        ranges.append([start, prev])
    return ranges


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
    disabled_rule_ids: Iterable[str] | str | None = None,
    ablation: str | None = None,
    diff: DiffFile | None = None,
    diff_context_lines: int | None = None,
    repo_root: str | Path | None = None,
) -> RunResult:
    """Scan, review and validate one file, writing all run artifacts.

    ``llm`` / ``scan_fn`` are injection seams for offline tests; production
    passes neither and uses semgrep + the DeepSeek adapter.
    """
    root = Path(repo_root).resolve() if repo_root is not None else project_root()
    if ablation is not None:
        ablation = ablation.strip().lower()
        if ablation not in ABLATIONS:
            raise ReviewError(
                f"unknown ablation: {ablation} (expected one of {', '.join(ABLATIONS)})")
    verdicts_enabled = ablation != ABLATION_NO_VERDICTS
    c3c4_enabled = ablation != ABLATION_NO_C3C4
    semantic_retry_enabled = ablation != ABLATION_NO_RETRY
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

    file_name = _display_name(target_path, root)
    source_lines = file_code.splitlines()

    scan_call = scan_fn if scan_fn is not None else scan_file
    effective_disabled = effective_disabled_rule_ids(disabled_rule_ids)
    raw_payload: dict | None = None
    if scan_fn is not None:
        findings = scan_call(target_path)
        if effective_disabled:
            findings = [
                item for item in findings
                if item.rule_id not in effective_disabled
            ]
    else:
        findings, raw_payload = scan_with_raw(
            target_path, disabled_rule_ids=disabled_rule_ids)
    raw_finding_count = len(findings)
    dropped_findings: list[Finding] = []
    diff_ctx = 0
    if diff is not None:
        diff_ctx = (
            max(0, int(diff_context_lines))
            if diff_context_lines is not None
            else diff_context_default()
        )
        findings, dropped_findings = filter_findings(
            findings, diff, diff_ctx)
    if findings:
        findings = [
            item if item.path == file_name else replace(item, path=file_name)
            for item in findings
        ]
    evidences = build_evidence(
        findings, root=root, sources={file_name: source_lines})
    context = build_context(file_name, file_code, evidences)

    runs_base = (
        Path(runs_root) if runs_root is not None else root / "data" / "runs"
    )
    runs_base.mkdir(parents=True, exist_ok=True)
    run_id, run_dir = _new_run_dir(runs_base)

    # Artifacts that exist before/while the model is called: even a failed
    # call leaves behind the evidence, prompt and any received attempts.
    raw_dir: Path | None = None
    raw_path: Path | None = None
    if raw_payload is not None:
        raw_text = json.dumps(raw_payload, ensure_ascii=False, indent=2)
        (run_dir / "semgrep_raw.json").write_text(raw_text, encoding="utf-8")
        raw_dir = runs_base.parent / "raw"
        raw_dir.mkdir(parents=True, exist_ok=True)
        raw_path = raw_dir / f"{run_id}.json"
        raw_path.write_text(raw_text, encoding="utf-8")
    (run_dir / "evidence.json").write_text(to_json(evidences), encoding="utf-8")
    if diff is not None:
        _write_json(run_dir / "diff.json", {
            "file": file_name,
            "old_path": diff.old_path,
            "status": diff.status,
            "added_lines": sorted(diff.added_lines),
            "removed_lines": sorted(diff.removed_lines),
            "hunks": [
                {
                    "old_start": hunk.old_start,
                    "old_count": hunk.old_count,
                    "new_start": hunk.new_start,
                    "new_count": hunk.new_count,
                }
                for hunk in diff.hunks
            ],
            "context_lines": diff_ctx,
            "raw_finding_count": raw_finding_count,
            "kept_finding_count": len(findings),
            "dropped_finding_count": len(dropped_findings),
            "dropped_findings": dropped_summary(dropped_findings),
        })
    (run_dir / "prompt.txt").write_text(
        build_prompt(context, verdicts_enabled=verdicts_enabled), encoding="utf-8")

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
    ) -> tuple[LLMReview | LLMReviewNoVerdicts, ReviewResult]:
        try:
            if not verdicts_enabled:
                if llm is not None:
                    method = getattr(llm, "review_no_verdicts_with_attempts", None)
                    if method is None:
                        raise ReviewError(
                            "injected LLM does not support the no_verdicts ablation")
                    response = method(
                        context,
                        feedback=feedback,
                        previous=previous,
                        stage=stage,
                    )
                    requested = response.requested_model
                else:
                    requested = resolve_model(model)
                    response = llm_module.review_no_verdicts_with_attempts(
                        context,
                        feedback=feedback,
                        previous=previous,
                        model=model,
                        client=client,
                        snapshot_date=snapshot_date,
                        stage=stage,
                    )
                raw_result = response.result
                call_result = ReviewResult(
                    summary=raw_result.summary,
                    verdicts=[],
                    findings=list(raw_result.findings),
                )
            elif llm is not None:
                response = llm.review_with_attempts(
                    context,
                    feedback=feedback,
                    previous=previous,
                    stage=stage,
                )
                requested = response.requested_model
                call_result = response.result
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
                call_result = response.result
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
            result=call_result,
        ))
        write_llm_calls()
        return response, call_result

    initial_response, first_result = invoke("initial")
    initial_validated, initial_report = validate_review(
        first_result, evidences, context.total_lines,
        require_verdicts=verdicts_enabled,
        c3c4_enabled=c3c4_enabled,
    )

    final_validated = initial_validated
    final_report = initial_report
    final_response = initial_response
    semantic_retry_count = 0
    initial_feedback: str | None = None

    if initial_report.needs_retry and semantic_retry_enabled:
        initial_feedback = initial_report.retry_feedback
        (run_dir / "prompt_retry.txt").write_text(
            build_prompt(
                context,
                feedback=initial_report.retry_feedback,
                previous=first_result,
                verdicts_enabled=verdicts_enabled,
            ),
            encoding="utf-8",
        )
        retry_response, retry_result = invoke(
            "semantic_retry",
            feedback=initial_report.retry_feedback,
            previous=first_result,
        )
        semantic_retry_count = 1
        final_response = retry_response
        final_validated, final_report = validate_review(
            retry_result, evidences, context.total_lines,
            require_verdicts=verdicts_enabled,
            c3c4_enabled=c3c4_enabled,
        )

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
        "prompt_version": prompt_version_for(ablation),
        "ablation": ablation,
        "verdicts_enabled": verdicts_enabled,
        "c3c4_enabled": c3c4_enabled,
        "semantic_retry_enabled": semantic_retry_enabled,
        "requested_model": requested_model,
        "response_models": response_models,
        "snapshot_date": snapshot,
        "generated_at": generated_at,
        "semgrep_version": (
            str(raw_payload.get("version"))
            if isinstance(raw_payload, dict) and raw_payload.get("version")
            else None
        ),
        "rule_commit": rules_commit(),
        "raw_output_path": str(raw_path) if raw_path is not None else None,
        "disabled_rule_ids": sorted(effective_disabled),
        "diff": None if diff is None else {
            "path": diff.path,
            "status": diff.status,
            "added_line_count": len(diff.added_lines),
            "added_ranges": _ranges(diff.added_lines),
            "context_lines": diff_ctx,
            "raw_finding_count": raw_finding_count,
            "kept_finding_count": len(findings),
            "dropped_finding_count": len(dropped_findings),
        },
        "prompt_source": {
            "windowed": bool(context.prompt_windows),
            "kept_lines": (
                sum(len(lines) for _, lines in context.prompt_windows)
                if context.prompt_windows else context.total_lines
            ),
            "omitted_lines": (
                context.total_lines - sum(
                    len(lines) for _, lines in context.prompt_windows)
                if context.prompt_windows else 0
            ),
        },
        "token_usage": token_usage_sum(
            [attempt for call in llm_calls for attempt in call.attempts]
        ),
    }
    _write_json(run_dir / "meta.json", meta)

    result_payload = {
        "run_id": run_id,
        "file": file_name,
        "prompt_version": prompt_version_for(ablation),
        "ablation": ablation,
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
        ablation=ablation,
        diff_path=run_dir / "diff.json" if diff is not None else None,
    )


def _diff_source_text(diff_text: str) -> str:
    if len(diff_text.encode("utf-8")) > DIFF_MAX_BYTES:
        raise DiffError(
            f"diff is larger than {DIFF_MAX_BYTES} bytes")
    return diff_text


def _read_diff_source(path: str) -> str:
    """Read a diff from ``path`` (``-`` means stdin), enforcing the size cap."""
    if path == "-":
        return _diff_source_text(sys.stdin.read())
    diff_path = Path(path)
    if not diff_path.is_file():
        raise DiffError(f"diff file does not exist: {diff_path}")
    try:
        if diff_path.stat().st_size > DIFF_MAX_BYTES:
            raise DiffError(
                f"diff is larger than {DIFF_MAX_BYTES} bytes")
        return _diff_source_text(
            diff_path.read_text(encoding="utf-8", errors="replace"))
    except OSError as exc:
        raise DiffError(f"cannot read diff file {diff_path}: {exc}") from exc


def review_diff(
    diff_text: str | None = None,
    *,
    repo_root: str | Path | None = None,
    base: str | None = None,
    head: str | None = None,
    runs_root: str | Path | None = None,
    diff_context_lines: int | None = None,
    **review_kwargs: Any,
) -> DiffBatch:
    """Review every reviewable Java file in a diff.

    Either ``diff_text`` (a unified patch) or ``base`` + ``head`` (git
    revisions in ``repo_root``) must be provided.  Deleted, binary, non-Java
    and no-``+``-line files are skipped; per-file failures are recorded in the
    manifest and never abort the rest of the batch.
    """
    root = Path(repo_root).resolve() if repo_root is not None else project_root()
    if diff_text is not None and (base is not None or head is not None):
        raise DiffError("pass either diff_text or base/head, not both")
    if diff_text is None:
        if not (base and head):
            raise DiffError(
                "either diff_text or both base and head are required")
        parsed = git_diff(root, base=base, head=head)
    else:
        parsed = parse_unified_diff(_diff_source_text(diff_text))

    try:
        runs_base = (
            Path(runs_root) if runs_root is not None
            else root / "data" / "runs"
        )
        runs_base.mkdir(parents=True, exist_ok=True)
        batches_dir = runs_base / "diff-batches"
        batches_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ReviewError(f"cannot create runs directory: {exc}") from exc

    ctx = (
        max(0, int(diff_context_lines))
        if diff_context_lines is not None
        else diff_context_default()
    )

    base_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    suffix = 0
    while True:
        batch_id = base_id if suffix == 0 else f"{base_id}-{suffix}"
        manifest_path = batches_dir / f"{batch_id}.json"
        if not manifest_path.exists():
            break
        suffix += 1

    file_runs: list[DiffFileRun] = []
    for df in parsed.files:
        rel = df.path
        if df.status == "deleted":
            file_runs.append(DiffFileRun(
                path=rel, status="skipped", reason="deleted"))
            continue
        if df.is_binary:
            file_runs.append(DiffFileRun(
                path=rel, status="skipped", reason="binary"))
            continue
        if Path(rel).suffix.lower() != ".java":
            file_runs.append(DiffFileRun(
                path=rel, status="skipped", reason="not_java"))
            continue
        if not df.has_added_lines:
            file_runs.append(DiffFileRun(
                path=rel, status="skipped", reason="no_added_lines"))
            continue
        try:
            target = (root / rel).resolve()
            target.relative_to(root)
        except ValueError:
            file_runs.append(DiffFileRun(
                path=rel, status="failed", reason="invalid_path",
                error=f"path escapes repository root: {rel}"))
            continue
        except OSError as exc:
            file_runs.append(DiffFileRun(
                path=rel, status="failed", reason="invalid_path",
                error=f"cannot resolve path {rel}: {exc}"))
            continue
        if not target.is_file():
            file_runs.append(DiffFileRun(
                path=rel, status="failed", reason="missing_file",
                error=f"target file does not exist: {rel}"))
            continue
        try:
            run = review_file(
                target,
                diff=df,
                diff_context_lines=ctx,
                repo_root=root,
                runs_root=runs_base,
                **review_kwargs,
            )
        except Exception as exc:  # noqa: BLE001 - one bad file must not abort a batch
            file_runs.append(DiffFileRun(
                path=rel, status="failed",
                error=f"{type(exc).__name__}: {exc}"))
        else:
            file_runs.append(DiffFileRun(
                path=rel,
                status="reviewed",
                run=run,
                run_id=run.run_id,
                findings=len(run.result.findings),
            ))

    reviewed = sum(1 for item in file_runs if item.status == "reviewed")
    skipped = sum(1 for item in file_runs if item.status == "skipped")
    failed = sum(1 for item in file_runs if item.status == "failed")
    manifest = {
        "batch_id": batch_id,
        "base_sha": parsed.base_sha,
        "head_sha": parsed.head_sha,
        "diff_context_lines": ctx,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "summary": {
            "total": len(file_runs),
            "reviewed": reviewed,
            "skipped": skipped,
            "failed": failed,
        },
        "files": [
            {
                "path": item.path,
                "status": item.status,
                "reason": item.reason,
                "run_id": item.run_id,
                "findings": item.findings,
                "error": item.error,
            }
            for item in file_runs
        ],
    }
    _write_json(manifest_path, manifest)
    return DiffBatch(
        batch_id=batch_id,
        manifest_path=manifest_path,
        files=file_runs,
        base_sha=parsed.base_sha,
        head_sha=parsed.head_sha,
        diff_context_lines=ctx,
    )


def _print_run_summary(run: RunResult) -> None:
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.review",
        description="Semgrep evidence + DeepSeek evidence-grounded review (M2).",
    )
    parser.add_argument(
        "target", nargs="?",
        help="Java file to review (omit in batch diff mode)",
    )
    parser.add_argument(
        "--diff",
        default=None,
        metavar="PATCH",
        help="unified diff file, or '-' for stdin",
    )
    parser.add_argument(
        "--base",
        default=None,
        help="base revision for git diff (requires --head)",
    )
    parser.add_argument(
        "--head",
        default=None,
        help="head revision for git diff (requires --base)",
    )
    parser.add_argument(
        "--repo-root",
        default=None,
        help="repository root (default: core project root)",
    )
    parser.add_argument(
        "--diff-context",
        type=int,
        default=None,
        help="line tolerance around changed lines "
             "(default: DIFF_CONTEXT_LINES=0)",
    )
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
    parser.add_argument(
        "--tier-b",
        action="store_true",
        help="also run the independent, evidence-free Tier B call",
    )
    parser.add_argument(
        "--disabled-rules",
        default=None,
        help="comma-separated rule ids to disable (adds to DISABLED_RULE_IDS)",
    )
    parser.add_argument(
        "--ablation",
        choices=ABLATIONS,
        default=None,
        help="ablation variant: no_verdicts / no_c3c4 / no_retry",
    )
    args = parser.parse_args(argv)

    if args.diff is not None and (args.base is not None or args.head is not None):
        print("--diff cannot be combined with --base/--head", file=sys.stderr)
        return 2
    if (args.base is None) != (args.head is None):
        print("--base and --head must be given together", file=sys.stderr)
        return 2
    if args.target is None and args.diff is None and args.base is None:
        print("target, --diff or --base/--head is required", file=sys.stderr)
        return 2
    if args.target is not None and args.base is not None:
        print(
            "target cannot be combined with --base/--head; "
            "use --diff PATCH for a single file",
            file=sys.stderr,
        )
        return 2
    if args.tier_b and (args.diff is not None and args.target is None
                        or args.base is not None):
        print("--tier-b is only supported in single-file mode",
              file=sys.stderr)
        return 2

    root = (
        Path(args.repo_root).resolve()
        if args.repo_root is not None
        else project_root()
    )
    disabled = (
        parse_disabled_rule_ids(args.disabled_rules)
        if args.disabled_rules else None
    )

    if args.diff is not None or args.base is not None:
        if args.target is not None:
            return _run_single_diff(args, root, disabled)
        return _run_batch_diff(args, root, disabled)

    try:
        run = review_file(
            args.target,
            model=args.model,
            runs_root=args.runs_root,
            disabled_rule_ids=(
                parse_disabled_rule_ids(args.disabled_rules)
                if args.disabled_rules else None
            ),
            ablation=args.ablation,
        )
    except (ReviewError, ScanError, EvidenceError, LLMError) as exc:
        print(f"review failed: {exc}", file=sys.stderr)
        return 1

    _print_run_summary(run)
    if args.tier_b:
        from .tier_b import TierBError, run_tier_b

        try:
            tier_b = run_tier_b(run.run_dir)
        except TierBError as exc:
            print(f"tier B failed: {exc}", file=sys.stderr)
            return 1
        print(f"tier B observations: {len(tier_b.result.observations)}")
        print(f"tier B result: {tier_b.run_dir / 'tier_b.json'}")
    return 0


def _run_single_diff(
    args: argparse.Namespace,
    root: Path,
    disabled: Iterable[str] | None,
) -> int:
    """Single-file diff mode: ``target`` + ``--diff PATCH``."""
    try:
        parsed = parse_unified_diff(_read_diff_source(args.diff))
    except DiffError as exc:
        print(f"diff failed: {exc}", file=sys.stderr)
        return 1
    target = Path(args.target)
    if target.is_absolute():
        try:
            key = target.resolve().relative_to(root).as_posix()
        except ValueError:
            key = target.as_posix()
    else:
        key = Path(args.target).as_posix()
        while key.startswith("./"):
            key = key[2:]
    diff_file = next(
        (item for item in parsed.files
         if item.path == key or (item.old_path or "") == key),
        None,
    )
    if diff_file is None:
        print(f"file not found in diff: {key}", file=sys.stderr)
        return 1
    if diff_file.status in ("deleted", "binary") or not diff_file.has_added_lines:
        reason = (
            diff_file.status
            if diff_file.status in ("deleted", "binary")
            else "no_added_lines"
        )
        print(f"no reviewable changed lines: {key} ({reason})")
        return 0
    target_path = target if target.is_absolute() else root / target
    try:
        run = review_file(
            target_path,
            model=args.model,
            runs_root=args.runs_root,
            disabled_rule_ids=disabled,
            ablation=args.ablation,
            diff=diff_file,
            diff_context_lines=args.diff_context,
            repo_root=root,
        )
    except (ReviewError, ScanError, EvidenceError, LLMError, DiffError) as exc:
        print(f"review failed: {exc}", file=sys.stderr)
        return 1
    _print_run_summary(run)
    if args.tier_b:
        from .tier_b import TierBError, run_tier_b

        try:
            tier_b = run_tier_b(run.run_dir)
        except TierBError as exc:
            print(f"tier B failed: {exc}", file=sys.stderr)
            return 1
        print(f"tier B observations: {len(tier_b.result.observations)}")
        print(f"tier B result: {tier_b.run_dir / 'tier_b.json'}")
    return 0


def _run_batch_diff(
    args: argparse.Namespace,
    root: Path,
    disabled: Iterable[str] | None,
) -> int:
    """Batch diff mode: ``--diff PATCH`` or ``--base/--head`` without target."""
    try:
        batch = review_diff(
            diff_text=(
                _read_diff_source(args.diff)
                if args.diff is not None else None
            ),
            repo_root=root,
            base=args.base,
            head=args.head,
            runs_root=args.runs_root,
            diff_context_lines=args.diff_context,
            model=args.model,
            disabled_rule_ids=disabled,
            ablation=args.ablation,
        )
    except (DiffError, ReviewError, ScanError, EvidenceError, LLMError) as exc:
        print(f"review failed: {exc}", file=sys.stderr)
        return 1
    for item in batch.files:
        if item.status == "reviewed":
            print(f"{item.path}: reviewed "
                  f"(run {item.run_id}, findings {item.findings})")
        elif item.status == "skipped":
            print(f"{item.path}: skipped ({item.reason})")
        else:
            print(f"{item.path}: failed ({item.error})", file=sys.stderr)
    reviewed = sum(1 for item in batch.files if item.status == "reviewed")
    skipped = sum(1 for item in batch.files if item.status == "skipped")
    failed = sum(1 for item in batch.files if item.status == "failed")
    print(f"diff batch: {len(batch.files)} files, {reviewed} reviewed, "
          f"{skipped} skipped, {failed} failed")
    print(f"manifest: {batch.manifest_path}")
    return 1 if failed else 0


__all__ = [
    "ABLATIONS",
    "ABLATION_NO_C3C4",
    "ABLATION_NO_RETRY",
    "ABLATION_NO_VERDICTS",
    "DiffBatch",
    "DiffError",
    "DiffFile",
    "LLMCallRecord",
    "PROMPT_VERSION",
    "PROMPT_VERSION_NO_VERDICTS",
    "ReviewError",
    "RunResult",
    "main",
    "prompt_version_for",
    "review_diff",
    "review_file",
]


if __name__ == "__main__":
    raise SystemExit(main())

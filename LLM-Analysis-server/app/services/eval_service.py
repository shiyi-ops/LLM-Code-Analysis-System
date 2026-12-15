"""Batch evaluation service (FR-08 / requirement §5.1-5.2).

Each ``EvalRun`` expands its ground truth into one ``EvalSample`` row.  The
runner keeps completed rows and can resume pending/failed samples after a
restart.  B1/B2/B3 all reuse the pure metric engine in ``code-review-mvp``.
"""

from __future__ import annotations

import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from uuid import uuid4

from loguru import logger
from sqlalchemy import func
from sqlmodel import Session, select

from app.core.config import PROJECT_ROOT, settings
from app.core.database import engine
from app.models.eval import EvalRun, EvalSample
from app.models.review import utcnow
from app.schemas.review import EvalRunCreate, EvalRunRead, EvalSampleRead
from app.services.core_bridge import (
    core_eval_default_metadata,
    core_eval_from_payload,
    core_eval_payload,
    core_eval_rates,
    load_core_ground_truths,
    run_core_eval_sample,
    write_core_eval_csv,
)

EVAL_MODES = ("B1", "B2", "B3")


def _resolve_input(value: str, *, must_dir: bool = False) -> Path:
    candidate = Path(value).expanduser()
    if candidate.is_absolute():
        candidates = [candidate]
    else:
        candidates = [settings.core_root / candidate, PROJECT_ROOT / candidate]
    for item in candidates:
        resolved = item.resolve()
        if must_dir and resolved.is_dir():
            return resolved
        if not must_dir and resolved.is_file():
            return resolved
    kind = "目录" if must_dir else "文件"
    raise FileNotFoundError(f"{kind}不存在：{value}")


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def create_eval_run(payload: EvalRunCreate) -> EvalRun:
    """Validate a request, persist the run + sample rows, return the run."""
    mode = (payload.mode or "B3").upper()
    if mode not in EVAL_MODES:
        raise ValueError(f"mode 必须为 {' / '.join(EVAL_MODES)}")
    if not payload.ground_truth_path:
        raise ValueError("ground_truth_path 必填（BuggyService JSON 或 OWASP CSV）")
    ground_truth_path = _resolve_input(payload.ground_truth_path)
    if ground_truth_path.suffix.lower() not in (".json", ".csv"):
        raise ValueError("ground_truth_path 仅支持 .json 或 .csv")
    source_root = (
        _resolve_input(payload.source_root, must_dir=True)
        if payload.source_root
        else None
    )

    ground_truths = load_core_ground_truths(
        ground_truth_path,
        sample_ids=payload.sample_ids or None,
        limit=payload.limit,
    )
    if not ground_truths:
        raise ValueError("没有找到可评测的样本")
    seen: set[str] = set()
    for item in ground_truths:
        if item.sample_id in seen:
            raise ValueError(f"ground truth 存在重复 sample_id：{item.sample_id}")
        seen.add(item.sample_id)

    run_id = uuid4().hex
    output_dir = settings.data_dir / "eval_runs" / run_id
    output_dir.mkdir(parents=True, exist_ok=False)
    snapshot = output_dir / f"ground_truth{ground_truth_path.suffix.lower()}"
    shutil.copyfile(ground_truth_path, snapshot)

    metadata = core_eval_default_metadata(
        mode,
        payload.model,
        {
            "rule_commit": payload.rule_commit or "",
            "semgrep_version": payload.semgrep_version or "",
            "tier_b_model": payload.tier_b_model or "",
        },
    )
    metadata["snapshot_date"] = payload.snapshot_date or ""
    metadata["ground_truth_source"] = str(ground_truth_path)
    metadata["ground_truth_snapshot"] = str(snapshot)

    run = EvalRun(
        id=run_id,
        status="pending",
        task_id=payload.task_id,
        ground_truth_path=str(ground_truth_path),
        mode=mode,
        source_root=str(source_root) if source_root else None,
        model=metadata.get("model") or None,
        snapshot_date=payload.snapshot_date or None,
        prompt_version=metadata.get("prompt_version") or None,
        rule_commit=payload.rule_commit or "",
        semgrep_version=payload.semgrep_version or "",
        tier_b_model=payload.tier_b_model or "",
        line_tolerance=payload.line_tolerance,
        concurrency=payload.concurrency,
        total_samples=len(ground_truths),
        output_dir=str(output_dir),
        metadata_json=metadata,
    )
    samples = [
        EvalSample(
            eval_id=run_id,
            sample_id=item.sample_id,
            file=item.file,
            status="pending",
        )
        for item in ground_truths
    ]
    with Session(engine) as session:
        session.add(run)
        session.add_all(samples)
        session.commit()
        session.refresh(run)
    return run


def mark_interrupted_eval_runs() -> None:
    """Fail interrupted runs/samples, leaving completed samples resumable."""
    with Session(engine) as session:
        runs = session.exec(
            select(EvalRun).where(EvalRun.status.in_(["pending", "running"]))
        ).all()
        if not runs:
            return
        now = utcnow()
        for run in runs:
            run.status = "failed"
            run.error = "服务重启，评测任务已中断，可点击“继续评测”断点续跑"
            run.finished_at = now
            samples = session.exec(
                select(EvalSample).where(
                    EvalSample.eval_id == run.id,
                    EvalSample.status.in_(["pending", "running"]),
                )
            ).all()
            for sample in samples:
                sample.status = "failed"
                sample.error = sample.error or "服务重启，样本评测中断"
                sample.finished_at = now
                session.add(sample)
            session.add(run)
        session.commit()
        logger.warning("已将 {} 个中断的评测任务标记为 failed（已完成样本保留）", len(runs))


def _get_sample(eval_id: str, sample_id: str) -> EvalSample | None:
    with Session(engine) as session:
        return session.exec(
            select(EvalSample).where(
                EvalSample.eval_id == eval_id,
                EvalSample.sample_id == sample_id,
            )
        ).one_or_none()


def _mark_sample_running(eval_id: str, sample_id: str) -> None:
    with Session(engine) as session:
        sample = session.exec(
            select(EvalSample).where(
                EvalSample.eval_id == eval_id,
                EvalSample.sample_id == sample_id,
            )
        ).one_or_none()
        if sample is None:
            return
        sample.status = "running"
        sample.started_at = utcnow()
        sample.error = None
        sample.finished_at = None
        session.add(sample)
        session.commit()


def _save_sample_result(
    eval_id: str,
    sample_id: str,
    *,
    status: str,
    error: str | None,
    counts: dict[str, Any] | None,
    metrics: dict[str, Any] | None,
    details: dict[str, Any] | None,
) -> None:
    with Session(engine) as session:
        sample = session.exec(
            select(EvalSample).where(
                EvalSample.eval_id == eval_id,
                EvalSample.sample_id == sample_id,
            )
        ).one_or_none()
        if sample is None:
            return
        sample.status = status
        sample.error = error
        sample.counts_json = counts
        sample.metrics_json = metrics
        sample.details_json = details
        sample.finished_at = utcnow()
        session.add(sample)
        session.commit()


def _evaluate_sample_worker(gt: Any, run_config: dict[str, Any]) -> None:
    eval_id = str(run_config["id"])
    _mark_sample_running(eval_id, gt.sample_id)
    try:
        evaluation = run_core_eval_sample(
            gt,
            mode=run_config["mode"],
            source_root=run_config["source_root"],
            model=run_config["model"] or None,
            snapshot_date=run_config["snapshot_date"],
            runs_root=Path(run_config["output_dir"]) / "runs",
            line_tolerance=run_config["line_tolerance"],
        )
        payload = core_eval_payload(evaluation)
        status = "completed" if payload.get("status") == "completed" else "failed"
        error = payload.get("error")
        counts = payload.get("counts")
        metrics = payload.get("metrics")
        details = payload.get("details")
    except Exception as exc:  # noqa: BLE001 - one sample must not kill the batch
        logger.exception("评测样本 {} 失败", gt.sample_id)
        status = "failed"
        error = f"{type(exc).__name__}: {exc}"
        counts = None
        metrics = None
        details = None
    _save_sample_result(
        eval_id,
        gt.sample_id,
        status=status,
        error=error,
        counts=counts if isinstance(counts, dict) else None,
        metrics=metrics if isinstance(metrics, dict) else None,
        details=details if isinstance(details, dict) else None,
    )


def _finalize_run(eval_id: str, run_config: dict[str, Any]) -> None:
    with Session(engine) as session:
        run = session.get(EvalRun, eval_id)
        if run is None:
            return
        samples = session.exec(
            select(EvalSample)
            .where(EvalSample.eval_id == eval_id)
            .order_by(EvalSample.id)
        ).all()
        completed_evals = []
        failed_rows: list[EvalSample] = []
        for sample in samples:
            if sample.status != "completed":
                failed_rows.append(sample)
                continue
            completed_evals.append(core_eval_from_payload({
                "sample_id": sample.sample_id,
                "file": sample.file,
                "mode": run.mode,
                "error": None,
                "counts": sample.counts_json or {},
                "metrics": sample.metrics_json or {},
                "details": sample.details_json or {},
            }))

        metadata = dict(run.metadata_json or {})
        metadata["ground_truth_source"] = metadata.get("ground_truth_source", run.ground_truth_path)
        csv_path = Path(run.output_dir or "") / "metrics.csv"
        errors = [(s.sample_id, s.error or "未完成") for s in failed_rows]
        write_core_eval_csv(csv_path, completed_evals, metadata=metadata, errors=errors)
        rates = core_eval_rates(completed_evals)

        run.metrics_json = rates
        run.csv_path = str(csv_path)
        run.finished_at = utcnow()
        if completed_evals:
            run.status = "completed"
            run.error = (
                f"{len(failed_rows)} 个样本失败，详见样本列表"
                if failed_rows
                else None
            )
        else:
            run.status = "failed"
            first_error = failed_rows[0].error if failed_rows else None
            run.error = "全部样本失败：" + (first_error or "未知错误")
        session.add(run)
        session.commit()
        session.refresh(run)

        _write_json(Path(run.output_dir or "") / "run.json", {
            "id": run.id,
            "status": run.status,
            "config": {
                "mode": run.mode,
                "ground_truth_path": run.ground_truth_path,
                "source_root": run.source_root,
                "model": run.model,
                "snapshot_date": run.snapshot_date,
                "prompt_version": run.prompt_version,
                "rule_commit": run.rule_commit,
                "semgrep_version": run.semgrep_version,
                "tier_b_model": run.tier_b_model,
                "line_tolerance": run.line_tolerance,
                "sample_count": run.total_samples,
            },
            "completed_count": len(completed_evals),
            "failed_count": len(failed_rows),
            "error": run.error,
            "metrics": rates,
            "metadata": metadata,
            "csv": str(csv_path),
            "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            "samples": [
                {
                    "sample_id": s.sample_id,
                    "status": s.status,
                    "error": s.error,
                    "metrics": s.metrics_json,
                    "counts": s.counts_json,
                    "details": s.details_json,
                }
                for s in samples
            ],
        })


def run_eval_task(eval_id: str) -> None:
    """Background runner: evaluate pending/failed samples, skip completed."""
    with Session(engine) as session:
        run = session.get(EvalRun, eval_id)
        if run is None:
            logger.warning("评测任务不存在：{}", eval_id)
            return
        if run.status == "running":
            logger.info("评测任务 {} 已在运行，跳过重复执行", eval_id)
            return
        run.status = "running"
        run.started_at = run.started_at or utcnow()
        run.error = None
        run.finished_at = None
        session.add(run)
        session.commit()
        session.refresh(run)

        metadata = dict(run.metadata_json or {})
        snapshot_value = metadata.get("ground_truth_snapshot") or run.ground_truth_path
        run_config = {
            "id": run.id,
            "mode": run.mode or "B3",
            "source_root": run.source_root,
            "model": run.model,
            "snapshot_date": run.snapshot_date,
            "ground_truth_path": snapshot_value,
            "output_dir": run.output_dir,
            "line_tolerance": run.line_tolerance or 2,
            "concurrency": max(1, min(int(run.concurrency or 2), 2)),
        }

    with Session(engine) as session:
        pending_rows = session.exec(
            select(EvalSample)
            .where(
                EvalSample.eval_id == eval_id,
                EvalSample.status != "completed",
            )
            .order_by(EvalSample.id)
        ).all()
        pending_ids = [row.sample_id for row in pending_rows]

    if pending_ids:
        try:
            all_ground_truths = load_core_ground_truths(run_config["ground_truth_path"])
        except Exception as exc:  # noqa: BLE001
            logger.exception("评测任务 {} 读取 ground truth 失败", eval_id)
            with Session(engine) as session:
                run = session.get(EvalRun, eval_id)
                if run is not None:
                    run.status = "failed"
                    run.error = f"读取 ground truth 失败：{exc}"
                    run.finished_at = utcnow()
                    session.add(run)
                    session.commit()
            return
        gt_map = {gt.sample_id: gt for gt in all_ground_truths}
        missing = [sample_id for sample_id in pending_ids if sample_id not in gt_map]
        for sample_id in missing:
            _save_sample_result(
                eval_id,
                sample_id,
                status="failed",
                error="ground truth 中缺少该样本",
                counts=None,
                metrics=None,
                details=None,
            )
        runnable = [gt_map[sample_id] for sample_id in pending_ids if sample_id in gt_map]
        workers = max(1, min(int(run_config["concurrency"]), len(runnable) or 1))
        if runnable:
            if workers > 1:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futures = [
                        pool.submit(_evaluate_sample_worker, gt, run_config)
                        for gt in runnable
                    ]
                    for future in futures:
                        future.result()
            else:
                for gt in runnable:
                    _evaluate_sample_worker(gt, run_config)

    _finalize_run(eval_id, run_config)


def _sample_counts(session: Session, eval_id: str) -> tuple[int, int]:
    completed = session.exec(
        select(func.count(EvalSample.id)).where(
            EvalSample.eval_id == eval_id,
            EvalSample.status == "completed",
        )
    ).one()
    failed = session.exec(
        select(func.count(EvalSample.id)).where(
            EvalSample.eval_id == eval_id,
            EvalSample.status == "failed",
        )
    ).one()
    return int(completed), int(failed)


def build_run_read(session: Session, run: EvalRun) -> EvalRunRead:
    completed, failed = _sample_counts(session, run.id)
    csv_path = Path(run.csv_path) if run.csv_path else None
    return EvalRunRead(
        id=run.id,
        status=run.status,
        task_id=run.task_id,
        ground_truth_path=run.ground_truth_path,
        mode=run.mode or "B3",
        source_root=run.source_root,
        model=run.model,
        snapshot_date=run.snapshot_date,
        prompt_version=run.prompt_version,
        rule_commit=run.rule_commit,
        semgrep_version=run.semgrep_version,
        tier_b_model=run.tier_b_model,
        line_tolerance=run.line_tolerance or 2,
        concurrency=run.concurrency or 2,
        total_samples=run.total_samples or 0,
        completed_samples=completed,
        failed_samples=failed,
        csv_available=bool(csv_path and csv_path.is_file()),
        metrics=run.metrics_json,
        error=run.error,
        created_at=run.created_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
    )


def list_eval_runs(
    session: Session,
    *,
    status: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[EvalRun], int]:
    statement = select(EvalRun)
    count_statement = select(func.count(EvalRun.id))
    if status:
        statement = statement.where(EvalRun.status == status)
        count_statement = count_statement.where(EvalRun.status == status)
    total = session.exec(count_statement).one()
    items = session.exec(
        statement.order_by(EvalRun.created_at.desc()).offset(offset).limit(limit)
    ).all()
    return list(items), int(total)


def list_eval_samples(
    session: Session,
    eval_id: str,
    *,
    status: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[EvalSampleRead], int]:
    statement = select(EvalSample).where(EvalSample.eval_id == eval_id)
    count_statement = select(func.count(EvalSample.id)).where(
        EvalSample.eval_id == eval_id
    )
    if status:
        statement = statement.where(EvalSample.status == status)
        count_statement = count_statement.where(EvalSample.status == status)
    total = session.exec(count_statement).one()
    rows = session.exec(
        statement.order_by(EvalSample.id).offset(offset).limit(limit)
    ).all()
    items = [
        EvalSampleRead(
            id=row.id or 0,
            sample_id=row.sample_id,
            file=row.file,
            status=row.status,
            error=row.error,
            metrics=row.metrics_json,
            counts=row.counts_json,
            created_at=row.created_at,
            started_at=row.started_at,
            finished_at=row.finished_at,
        )
        for row in rows
    ]
    return items, int(total)


def get_eval(session: Session, eval_id: str) -> EvalRun | None:
    return session.get(EvalRun, eval_id)


def get_csv_path(session: Session, eval_id: str) -> Path:
    run = session.get(EvalRun, eval_id)
    if run is None:
        raise FileNotFoundError("评测任务不存在")
    if not run.csv_path:
        raise FileNotFoundError("评测尚未生成 CSV")
    target = Path(run.csv_path).resolve()
    if not target.is_file():
        raise FileNotFoundError("CSV 文件不存在")
    return target

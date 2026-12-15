"""Review task lifecycle: persist tasks, run the core, read artifacts."""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

from loguru import logger
from sqlalchemy import func
from sqlmodel import Session, select

from app.core.config import settings
from app.core.database import engine
from app.models.review import ReviewTask, utcnow
from app.schemas.review import (
    EvidenceOut,
    ReviewResultOut,
    ReviewTaskDetail,
    ValidationReportOut,
)
from app.services.core_bridge import run_core_review

ARTIFACT_NAMES = {
    "evidence.json",
    "prompt.txt",
    "prompt_retry.txt",
    "llm_response.json",
    "meta.json",
    "result.json",
}

_review_semaphore = threading.BoundedSemaphore(max(1, settings.max_concurrent_reviews))


def _read_json(path: Path) -> object | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logger.exception("无法读取 JSON 产物：{}", path)
        return None


def update_task_fields(task_id: str, **fields) -> ReviewTask | None:
    with Session(engine) as session:
        task = session.get(ReviewTask, task_id)
        if task is None:
            return None
        for key, value in fields.items():
            setattr(task, key, value)
        session.add(task)
        session.commit()
        session.refresh(task)
        return task


def mark_interrupted_tasks() -> None:
    """Fail tasks that were queued/running when the server last stopped."""
    with Session(engine) as session:
        statement = select(ReviewTask).where(ReviewTask.status.in_(["pending", "running"]))
        tasks = session.exec(statement).all()
        if not tasks:
            return
        now = utcnow()
        for task in tasks:
            task.status = "failed"
            task.error = "服务重启，任务已中断，请重新提交"
            task.finished_at = now
            session.add(task)
        session.commit()
        logger.warning("已将 {} 个中断的审查任务标记为 failed", len(tasks))


def create_path_task(path_value: str) -> ReviewTask:
    candidate = Path(path_value).expanduser()
    if not candidate.is_absolute():
        candidate = settings.core_root / candidate
    candidate = candidate.resolve()
    if not candidate.is_file():
        raise FileNotFoundError(f"文件不存在：{candidate}")

    task = ReviewTask(
        filename=candidate.name,
        source_kind="path",
        source_path=str(candidate),
    )
    with Session(engine) as session:
        session.add(task)
        session.commit()
        session.refresh(task)
    return task


def create_upload_task(filename: str, content: bytes) -> ReviewTask:
    safe_name = Path(filename).name
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", safe_name) or "upload.java"
    task = ReviewTask(filename=safe_name, source_kind="upload")
    target_dir = settings.upload_dir / task.id
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / safe_name
    target.write_bytes(content)
    task.source_path = str(target)
    with Session(engine) as session:
        session.add(task)
        session.commit()
        session.refresh(task)
    return task


def run_review_task(task_id: str) -> None:
    """Execute one review in the background (called by FastAPI BackgroundTasks)."""
    with Session(engine) as session:
        task = session.get(ReviewTask, task_id)
        if task is None:
            logger.warning("审查任务不存在：{}", task_id)
            return
        target = task.source_path

    with _review_semaphore:
        update_task_fields(task_id, status="running", started_at=utcnow(), error=None)
        started = time.perf_counter()
        try:
            run_result = run_core_review(target)
            run_dir = Path(run_result.run_dir)
            payload = _read_json(run_dir / "result.json")
            payload = payload if isinstance(payload, dict) else {}
            meta = _read_json(run_dir / "meta.json")
            evidence = _read_json(run_dir / "evidence.json")
            evidence = evidence if isinstance(evidence, list) else []
            result = payload.get("review_result")
            result = result if isinstance(result, dict) else {}
            findings = result.get("findings")
            finding_count = len(findings) if isinstance(findings, list) else 0

            update_task_fields(
                task_id,
                status="completed",
                model=payload.get("requested_model") or getattr(run_result, "requested_model", None),
                run_id=getattr(run_result, "run_id", None),
                run_dir=str(run_dir),
                evidence_count=len(evidence),
                finding_count=finding_count,
                result_json=result,
                validation_json=payload.get("validation_report"),
                meta_json=meta if isinstance(meta, dict) else None,
                duration_ms=int((time.perf_counter() - started) * 1000),
                finished_at=utcnow(),
            )
            logger.info("审查任务 {} 完成，发现 {} 条", task_id, finding_count)
        except Exception as exc:  # noqa: BLE001 - task must never crash the worker
            logger.exception("审查任务 {} 失败", task_id)
            update_task_fields(
                task_id,
                status="failed",
                error=str(exc) or exc.__class__.__name__,
                duration_ms=int((time.perf_counter() - started) * 1000),
                finished_at=utcnow(),
            )


def read_evidence(task: ReviewTask) -> list[dict]:
    if not task.run_dir:
        return []
    data = _read_json(Path(task.run_dir) / "evidence.json")
    return data if isinstance(data, list) else []


def read_source(task: ReviewTask) -> str:
    path = Path(task.source_path)
    if not path.is_file():
        raise FileNotFoundError(f"源文件已不存在：{path}")
    return path.read_text(encoding="utf-8", errors="replace")


def list_artifacts(task: ReviewTask) -> list[str]:
    if not task.run_dir:
        return []
    run_dir = Path(task.run_dir)
    if not run_dir.is_dir():
        return []
    return sorted(
        item.name for item in run_dir.iterdir() if item.is_file() and item.name in ARTIFACT_NAMES
    )


def get_artifact_path(task: ReviewTask, name: str) -> Path:
    if name not in ARTIFACT_NAMES:
        raise FileNotFoundError(name)
    if not task.run_dir:
        raise FileNotFoundError(name)
    run_dir = Path(task.run_dir).resolve()
    target = (run_dir / name).resolve()
    if target.parent != run_dir or not target.is_file():
        raise FileNotFoundError(name)
    return target


def build_detail(task: ReviewTask) -> ReviewTaskDetail:
    detail = ReviewTaskDetail.model_validate(task, from_attributes=True)
    if task.result_json:
        try:
            detail.result = ReviewResultOut.model_validate(task.result_json)
        except Exception:  # noqa: BLE001
            logger.exception("解析审查结果失败：{}", task.id)
    if task.validation_json:
        try:
            detail.validation = ValidationReportOut.model_validate(task.validation_json)
        except Exception:  # noqa: BLE001
            logger.exception("解析校验报告失败：{}", task.id)
    detail.meta = task.meta_json
    try:
        detail.evidence = [EvidenceOut.model_validate(item) for item in read_evidence(task)]
    except Exception:  # noqa: BLE001
        logger.exception("解析证据池失败：{}", task.id)
    detail.artifacts = list_artifacts(task)
    return detail


def list_reviews(
    session: Session,
    *,
    status: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[ReviewTask], int]:
    statement = select(ReviewTask)
    count_statement = select(func.count(ReviewTask.id))
    if status:
        statement = statement.where(ReviewTask.status == status)
        count_statement = count_statement.where(ReviewTask.status == status)
    total = session.exec(count_statement).one()
    items = session.exec(
        statement.order_by(ReviewTask.created_at.desc()).offset(offset).limit(limit)
    ).all()
    return list(items), int(total)

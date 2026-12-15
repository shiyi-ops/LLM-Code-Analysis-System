from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, status
from fastapi.responses import FileResponse
from sqlmodel import Session

from app.api.deps import SessionDep
from app.models.eval import EvalRun
from app.schemas.review import (
    EvalRunCreate,
    EvalRunList,
    EvalRunRead,
    EvalSampleList,
)
from app.services import eval_service

router = APIRouter(prefix="/eval", tags=["eval"])


@router.post("/run", response_model=EvalRunRead, status_code=status.HTTP_202_ACCEPTED)
def run_eval(
    payload: EvalRunCreate | None,
    background_tasks: BackgroundTasks,
    session: SessionDep,
) -> EvalRunRead:
    if payload is None:
        raise HTTPException(status_code=400, detail="请求体不能为空")
    try:
        run = eval_service.create_eval_run(payload)
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    background_tasks.add_task(eval_service.run_eval_task, run.id)
    return eval_service.build_run_read(session, run)


@router.get("/runs", response_model=EvalRunList)
def list_eval_runs(
    session: SessionDep,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    status_filter: str | None = Query(default=None, alias="status"),
) -> EvalRunList:
    runs, total = eval_service.list_eval_runs(
        session, status=status_filter, limit=limit, offset=offset
    )
    return EvalRunList(
        items=[eval_service.build_run_read(session, run) for run in runs],
        total=total,
    )


@router.get("/{eval_id}", response_model=EvalRunRead)
def get_eval(eval_id: str, session: SessionDep) -> EvalRunRead:
    run = eval_service.get_eval(session, eval_id)
    if run is None:
        raise HTTPException(status_code=404, detail="评测任务不存在")
    return eval_service.build_run_read(session, run)


@router.get("/{eval_id}/samples", response_model=EvalSampleList)
def list_eval_samples(
    eval_id: str,
    session: SessionDep,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    status_filter: str | None = Query(default=None, alias="status"),
) -> EvalSampleList:
    if eval_service.get_eval(session, eval_id) is None:
        raise HTTPException(status_code=404, detail="评测任务不存在")
    items, total = eval_service.list_eval_samples(
        session,
        eval_id,
        status=status_filter,
        limit=limit,
        offset=offset,
    )
    return EvalSampleList(items=items, total=total)


@router.get("/{eval_id}/metrics")
def get_eval_metrics(eval_id: str, session: SessionDep) -> dict:
    run = eval_service.get_eval(session, eval_id)
    if run is None:
        raise HTTPException(status_code=404, detail="评测任务不存在")
    read = eval_service.build_run_read(session, run)
    return {
        "eval_id": read.id,
        "mode": read.mode,
        "status": read.status,
        "total_samples": read.total_samples,
        "completed_samples": read.completed_samples,
        "failed_samples": read.failed_samples,
        "metrics": read.metrics,
        "error": read.error,
    }


@router.get("/{eval_id}/csv")
def download_eval_csv(eval_id: str, session: SessionDep) -> FileResponse:
    if eval_service.get_eval(session, eval_id) is None:
        raise HTTPException(status_code=404, detail="评测任务不存在")
    try:
        target = eval_service.get_csv_path(session, eval_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return FileResponse(
        target,
        filename=f"eval-{eval_id[:8]}-metrics.csv",
        media_type="text/csv; charset=utf-8",
    )


@router.post("/{eval_id}/resume", response_model=EvalRunRead)
def resume_eval(
    eval_id: str,
    background_tasks: BackgroundTasks,
    session: SessionDep,
) -> EvalRunRead:
    run: EvalRun | None = session.get(EvalRun, eval_id)
    if run is None:
        raise HTTPException(status_code=404, detail="评测任务不存在")
    if run.status in ("pending", "running"):
        raise HTTPException(status_code=409, detail="评测任务正在运行")
    run.status = "pending"
    run.error = None
    run.finished_at = None
    session.add(run)
    session.commit()
    session.refresh(run)
    background_tasks.add_task(eval_service.run_eval_task, eval_id)
    return eval_service.build_run_read(session, run)

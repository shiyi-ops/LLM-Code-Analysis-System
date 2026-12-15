from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.api.deps import SessionDep
from app.schemas.review import EvalRunCreate, EvalRunRead
from app.services import eval_service

router = APIRouter(prefix="/eval", tags=["eval"])

_NOT_READY = (
    "评测指标引擎尚未接入：当前为框架占位，已预留评测路由与 EvalRun 模型。"
    "请参考需求文档第 5.2 节实现八项指标。"
)


@router.post("/run")
def run_eval(payload: EvalRunCreate | None = None) -> None:
    raise HTTPException(status_code=501, detail=_NOT_READY)


@router.get("/{eval_id}", response_model=EvalRunRead)
def get_eval(eval_id: str, session: SessionDep) -> EvalRunRead:
    run = eval_service.get_eval(session, eval_id)
    if run is None:
        raise HTTPException(status_code=404, detail="评测任务不存在")
    return EvalRunRead(
        id=run.id,
        status=run.status,
        task_id=run.task_id,
        ground_truth_path=run.ground_truth_path,
        metrics=run.metrics_json,
        error=run.error,
        created_at=run.created_at,
        finished_at=run.finished_at,
    )


@router.get("/{eval_id}/metrics")
def get_eval_metrics(eval_id: str) -> None:
    raise HTTPException(status_code=501, detail=_NOT_READY)

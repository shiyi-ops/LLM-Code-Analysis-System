from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, PlainTextResponse
from sqlmodel import Session
from starlette.datastructures import UploadFile as StarletteUploadFile

from app.api.deps import SessionDep
from app.core.config import settings
from app.models.review import ReviewTask
from app.schemas.review import (
    ReviewCreated,
    ReviewList,
    ReviewTaskDetail,
    ReviewTaskSummary,
)
from app.services import review_service

router = APIRouter(prefix="/review", tags=["review"])
history_router = APIRouter(prefix="/reviews", tags=["review"])
evidence_router = APIRouter(prefix="/evidence", tags=["review"])


@router.post("", response_model=ReviewCreated, status_code=status.HTTP_202_ACCEPTED)
async def create_review(
    request: Request,
    background_tasks: BackgroundTasks,
    session: SessionDep,
) -> ReviewCreated:
    """Submit a review via multipart upload (``file``) or JSON ``{"path": ...}``."""
    content_type = request.headers.get("content-type", "")
    file_obj: StarletteUploadFile | None = None
    path_value: str | None = None
    filename: str | None = None

    if content_type.startswith("multipart/form-data"):
        form = await request.form()
        raw_file = form.get("file")
        raw_path = form.get("path")
        if isinstance(raw_file, StarletteUploadFile):
            file_obj = raw_file
            filename = raw_file.filename
        if raw_path:
            path_value = str(raw_path).strip() or None
    elif content_type.startswith("application/json"):
        try:
            payload = await request.json()
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail="请求体不是合法的 JSON") from exc
        if isinstance(payload, dict):
            raw_path = payload.get("path") or payload.get("file_path")
            if isinstance(raw_path, str):
                path_value = raw_path.strip() or None
    else:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="请求需为 multipart/form-data 或 application/json",
        )

    if file_obj is not None and path_value:
        raise HTTPException(status_code=400, detail="file 与 path 只能提供一个")
    if file_obj is None and not path_value:
        raise HTTPException(status_code=400, detail="请上传 Java 文件或提供 path")

    if file_obj is not None:
        name = filename or "upload.java"
        if Path(name).suffix.lower() != ".java":
            raise HTTPException(status_code=400, detail="仅支持 .java 文件")
        limit = settings.max_upload_mb * 1024 * 1024
        content = await file_obj.read(limit + 1)
        if not content:
            raise HTTPException(status_code=400, detail="文件内容为空")
        if len(content) > limit:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"文件超过 {settings.max_upload_mb} MB 限制",
            )
        task = review_service.create_upload_task(name, content)
    else:
        assert path_value is not None
        if not path_value.lower().endswith(".java"):
            raise HTTPException(status_code=400, detail="仅支持 .java 文件")
        try:
            task = review_service.create_path_task(path_value)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    background_tasks.add_task(review_service.run_review_task, task.id)
    return ReviewCreated(task_id=task.id, status=task.status, filename=task.filename)


@router.get("/{task_id}", response_model=ReviewTaskDetail)
def get_review(task_id: str, session: SessionDep) -> ReviewTaskDetail:
    task = session.get(ReviewTask, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="审查任务不存在")
    return review_service.build_detail(task)


@router.get("/{task_id}/source", response_class=PlainTextResponse)
def get_review_source(task_id: str, session: SessionDep) -> PlainTextResponse:
    task = session.get(ReviewTask, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="审查任务不存在")
    try:
        source = review_service.read_source(task)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return PlainTextResponse(source, media_type="text/plain; charset=utf-8")


@router.get("/{task_id}/artifacts/{name}")
def get_review_artifact(task_id: str, name: str, session: SessionDep) -> FileResponse:
    task = session.get(ReviewTask, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="审查任务不存在")
    try:
        target = review_service.get_artifact_path(task, name)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="产物不存在") from exc
    return FileResponse(target, filename=target.name)


@history_router.get("", response_model=ReviewList)
def list_reviews(
    session: SessionDep,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    status_filter: str | None = Query(default=None, alias="status"),
) -> ReviewList:
    items, total = review_service.list_reviews(
        session, status=status_filter, limit=limit, offset=offset
    )
    return ReviewList(
        items=[ReviewTaskSummary.model_validate(item) for item in items],
        total=total,
    )


@evidence_router.get("/{task_id}")
def get_evidence(task_id: str, session: SessionDep) -> list[dict]:
    task = session.get(ReviewTask, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="审查任务不存在")
    return review_service.read_evidence(task)

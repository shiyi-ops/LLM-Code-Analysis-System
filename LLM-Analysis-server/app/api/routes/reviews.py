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
    ReviewReplayCreate,
    ReviewTaskDetail,
    ReviewTaskSummary,
)
from app.services import review_service
from app.services.core_bridge import load_core

router = APIRouter(prefix="/review", tags=["review"])
history_router = APIRouter(prefix="/reviews", tags=["review"])
evidence_router = APIRouter(prefix="/evidence", tags=["review"])


def _clean_optional_str(value: object, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field} 必须是字符串")
    return value.strip() or None


def _parse_diff_context(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("diff_context_lines 必须是非负整数")
    if isinstance(value, int):
        context = value
    elif isinstance(value, float):
        if not value.is_integer():
            raise ValueError("diff_context_lines 必须是非负整数")
        context = int(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            context = int(text)
        except ValueError as exc:
            raise ValueError("diff_context_lines 必须是非负整数") from exc
    else:
        raise ValueError("diff_context_lines 必须是非负整数")
    if context < 0:
        raise ValueError("diff_context_lines 必须是非负整数")
    return context


def _core_diff_error() -> type[Exception] | None:
    try:
        return load_core().diff_review.DiffError
    except Exception:  # noqa: BLE001
        return None


@router.post("", response_model=ReviewCreated, status_code=status.HTTP_202_ACCEPTED)
async def create_review(
    request: Request,
    background_tasks: BackgroundTasks,
    session: SessionDep,
) -> ReviewCreated:
    """Submit a review via multipart upload (``file``) or JSON ``{"path": ...}``.

    Diff review adds ``diff``/``diff_text`` or ``base``+``head`` (with optional
    ``repo_root``, ``diff_context_lines`` and a single-file ``path`` target).
    """
    content_type = request.headers.get("content-type", "")
    file_obj: StarletteUploadFile | None = None
    path_value: str | None = None
    filename: str | None = None
    raw_disabled: object = None
    raw_repo_root: object = None
    raw_base: object = None
    raw_head: object = None
    raw_context: object = None
    diff_upload: StarletteUploadFile | None = None
    raw_diff_text: object = None
    diff_text_provided = False

    if content_type.startswith("multipart/form-data"):
        form = await request.form()
        raw_file = form.get("file")
        raw_path = form.get("path")
        raw_disabled = form.get("disabled_rule_ids")
        if isinstance(raw_file, StarletteUploadFile):
            file_obj = raw_file
            filename = raw_file.filename
        if raw_path:
            path_value = str(raw_path).strip() or None
        raw_diff = form.get("diff")
        if isinstance(raw_diff, StarletteUploadFile):
            diff_upload = raw_diff
        elif isinstance(raw_diff, str) and raw_diff.strip():
            raw_diff_text = raw_diff
            diff_text_provided = True
        raw_diff_text_field = form.get("diff_text")
        if isinstance(raw_diff_text_field, str) and raw_diff_text_field.strip():
            if diff_text_provided:
                raise HTTPException(status_code=400, detail="diff 与 diff_text 只能提供一个")
            raw_diff_text = raw_diff_text_field
            diff_text_provided = True
        if diff_upload is not None and diff_text_provided:
            raise HTTPException(status_code=400, detail="diff 与 diff_text 只能提供一个")
        raw_repo_root = form.get("repo_root")
        raw_base = form.get("base")
        raw_head = form.get("head")
        raw_context = form.get("diff_context_lines")
    elif content_type.startswith("application/json"):
        try:
            payload = await request.json()
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail="请求体不是合法的 JSON") from exc
        if isinstance(payload, dict):
            raw_path = payload.get("path") or payload.get("file_path")
            if isinstance(raw_path, str):
                path_value = raw_path.strip() or None
            raw_disabled = payload.get("disabled_rule_ids")
            raw_repo_root = payload.get("repo_root")
            raw_base = payload.get("base")
            raw_head = payload.get("head")
            raw_context = payload.get("diff_context_lines")
            raw_diff_text = payload.get("diff_text")
            if raw_diff_text is not None:
                diff_text_provided = True
    else:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="请求需为 multipart/form-data 或 application/json",
        )

    try:
        repo_root = _clean_optional_str(raw_repo_root, "repo_root")
        base = _clean_optional_str(raw_base, "base")
        head = _clean_optional_str(raw_head, "head")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    diff_text: str | None = None
    if diff_text_provided:
        if not isinstance(raw_diff_text, str):
            raise HTTPException(status_code=400, detail="diff_text 必须是字符串")
        diff_text = raw_diff_text

    if (base is None) != (head is None):
        raise HTTPException(status_code=400, detail="base 与 head 必须同时提供")
    has_diff_source = diff_text is not None or diff_upload is not None
    if base is not None and has_diff_source:
        raise HTTPException(status_code=400, detail="diff 与 base/head 只能提供一种")
    diff_mode = has_diff_source or base is not None

    if file_obj is not None and path_value:
        raise HTTPException(status_code=400, detail="file 与 path 只能提供一个")
    if file_obj is not None and diff_mode:
        raise HTTPException(status_code=400, detail="暂不支持同时上传 Java 文件与 diff")
    if repo_root is not None and not diff_mode:
        raise HTTPException(status_code=400, detail="repo_root 仅用于 diff 模式")
    if not diff_mode and file_obj is None and not path_value:
        raise HTTPException(status_code=400, detail="请上传 Java 文件或提供 path")

    try:
        disabled_rule_ids = review_service.normalize_disabled_rule_ids(raw_disabled)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        diff_context_lines = _parse_diff_context(raw_context)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    entries: list[dict[str, object]] = []
    if diff_mode:
        diff_limit = settings.max_diff_mb * 1024 * 1024
        if diff_upload is not None:
            diff_content = await diff_upload.read(diff_limit + 1)
            if not diff_content:
                raise HTTPException(status_code=400, detail="diff 文件内容为空")
            if len(diff_content) > diff_limit:
                raise HTTPException(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    detail=f"diff 超过 {settings.max_diff_mb} MB 限制",
                )
            try:
                diff_text = diff_content.decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise HTTPException(
                    status_code=400, detail="diff 文件必须是 UTF-8 编码"
                ) from exc
        if diff_text is not None:
            if not diff_text.strip():
                raise HTTPException(status_code=400, detail="diff 内容为空")
            if len(diff_text.encode("utf-8")) > diff_limit:
                raise HTTPException(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    detail=f"diff 超过 {settings.max_diff_mb} MB 限制",
                )
        try:
            created_tasks, entries = review_service.create_diff_tasks(
                diff_text=diff_text,
                repo_root=repo_root,
                base=base,
                head=head,
                target=path_value,
                diff_context_lines=diff_context_lines,
                disabled_rule_ids=disabled_rule_ids,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            diff_error = _core_diff_error()
            if diff_error is not None and isinstance(exc, diff_error):
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            raise
        if not created_tasks:
            raise HTTPException(status_code=400, detail="diff 中没有可审查的 .java 文件")
        tasks = created_tasks
    elif file_obj is not None:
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
        task = review_service.create_upload_task(
            name, content, disabled_rule_ids=disabled_rule_ids)
        tasks = [task]
    else:
        assert path_value is not None
        try:
            tasks = review_service.create_path_tasks(
                path_value, disabled_rule_ids=disabled_rule_ids)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    for task in tasks:
        background_tasks.add_task(review_service.run_review_task, task.id)
        background_tasks.add_task(review_service.run_tier_b_task, task.id)
    first = tasks[0]
    return ReviewCreated(
        task_id=first.id,
        status=first.status,
        filename=first.filename,
        batch_id=first.batch_id,
        task_ids=[task.id for task in tasks],
        total=len(tasks),
        entries=entries,
    )


@router.post("/replay", response_model=ReviewTaskDetail, status_code=status.HTTP_201_CREATED)
def replay_review(payload: ReviewReplayCreate, session: SessionDep) -> ReviewTaskDetail:
    """Create a completed review task from cached run artifacts (A8 replay)."""
    try:
        task = review_service.create_replay_task(
            run_id=payload.run_id, run_dir=payload.run_dir)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return review_service.build_detail(task)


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


@router.get("/{task_id}/patch", response_class=PlainTextResponse)
def get_review_patch(task_id: str, session: SessionDep) -> PlainTextResponse:
    task = session.get(ReviewTask, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="审查任务不存在")
    try:
        patch = review_service.read_patch(task)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return PlainTextResponse(patch, media_type="text/plain; charset=utf-8")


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
    batch_id: str | None = Query(default=None),
) -> ReviewList:
    items, total = review_service.list_reviews(
        session, status=status_filter, batch_id=batch_id, limit=limit, offset=offset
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

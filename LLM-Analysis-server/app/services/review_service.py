"""Review task lifecycle: persist tasks, run the core, read artifacts."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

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
from app.services.core_bridge import (
    diff_file_from_dict,
    diff_file_to_dict,
    parse_core_diff,
    run_core_git_diff,
    run_core_review,
    run_core_tier_b,
)

ARTIFACT_NAMES = {
    "evidence.json",
    "prompt.txt",
    "prompt_retry.txt",
    "llm_response.json",
    "meta.json",
    "result.json",
    "diff.json",
    "semgrep_raw.json",
    "tier_b.json",
    "tier_b_prompt.txt",
    "tier_b_response.json",
}

SKIP_DIRS = {
    ".git",
    ".github",
    ".idea",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    "target",
    "build",
    "out",
    "dist",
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
        statement = select(ReviewTask).where(
            (ReviewTask.status.in_(["pending", "running"]))
            | (ReviewTask.tier_b_status.in_(["pending", "running"]))
        )
        tasks = session.exec(statement).all()
        if not tasks:
            return
        now = utcnow()
        for task in tasks:
            if task.status in ("pending", "running"):
                task.status = "failed"
                task.error = "服务重启，任务已中断，请重新提交"
                task.finished_at = now
            if task.tier_b_status in ("pending", "running"):
                task.tier_b_status = "failed"
                task.tier_b_error = "服务重启，Tier B 已中断，请重新提交"
                task.tier_b_finished_at = now
            session.add(task)
        session.commit()
        logger.warning("已将 {} 个中断的审查任务标记为 failed", len(tasks))


def normalize_disabled_rule_ids(value: object) -> list[str]:
    """Normalize a request-level rule switch into a sorted unique list."""
    if value is None:
        return []
    if isinstance(value, str):
        parts = value.split(",")
    elif isinstance(value, (list, tuple, set)):
        parts = list(value)
    else:
        raise ValueError("disabled_rule_ids 必须是字符串数组")
    result: set[str] = set()
    for part in parts:
        text = str(part).strip()
        if text:
            result.add(text)
    return sorted(result)


def _resolve_path(path_value: str) -> Path:
    candidate = Path(path_value).expanduser()
    if not candidate.is_absolute():
        candidate = settings.core_root / candidate
    return candidate.resolve()


def _collect_java_files(directory: Path) -> list[Path]:
    files: list[Path] = []
    for root, dirs, names in os.walk(directory):
        dirs[:] = sorted(
            name for name in dirs
            if name not in SKIP_DIRS and not name.startswith(".")
        )
        for name in sorted(names):
            if name.lower().endswith(".java"):
                files.append((Path(root) / name).resolve())
    return files


def create_path_task(
    path_value: str,
    *,
    disabled_rule_ids: list[str] | None = None,
) -> ReviewTask:
    candidate = _resolve_path(path_value)
    if not candidate.is_file():
        raise FileNotFoundError(f"文件不存在：{candidate}")

    task = ReviewTask(
        filename=candidate.name,
        source_kind="path",
        source_path=str(candidate),
        disabled_rule_ids=normalize_disabled_rule_ids(disabled_rule_ids) or None,
    )
    with Session(engine) as session:
        session.add(task)
        session.commit()
        session.refresh(task)
    return task


def create_path_tasks(
    path_value: str,
    *,
    disabled_rule_ids: list[str] | None = None,
) -> list[ReviewTask]:
    """Create one task per .java file; a directory becomes a batch (FR-01)."""
    candidate = _resolve_path(path_value)
    if not candidate.exists():
        raise FileNotFoundError(f"路径不存在：{candidate}")
    disabled = normalize_disabled_rule_ids(disabled_rule_ids) or None
    if candidate.is_dir():
        files = _collect_java_files(candidate)
        if not files:
            raise ValueError(f"目录下没有 .java 文件：{candidate}")
        if len(files) > settings.batch_max_files:
            raise ValueError(
                f"目录下 .java 文件超过上限 {settings.batch_max_files} 个"
                f"（共 {len(files)} 个），请缩小目录或改用批量评测"
            )
        batch_id = uuid4().hex
        tasks = [
            ReviewTask(
                filename=item.name,
                source_kind="path",
                source_path=str(item),
                batch_id=batch_id,
                disabled_rule_ids=disabled,
            )
            for item in files
        ]
    else:
        if candidate.suffix.lower() != ".java":
            raise ValueError("仅支持 .java 文件或目录")
        tasks = [
            ReviewTask(
                filename=candidate.name,
                source_kind="path",
                source_path=str(candidate),
                disabled_rule_ids=disabled,
            )
        ]
    with Session(engine) as session:
        session.add_all(tasks)
        session.commit()
        for task in tasks:
            session.refresh(task)
    return tasks


def create_upload_task(
    filename: str,
    content: bytes,
    *,
    disabled_rule_ids: list[str] | None = None,
) -> ReviewTask:
    safe_name = Path(filename).name
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", safe_name) or "upload.java"
    task = ReviewTask(
        filename=safe_name,
        source_kind="upload",
        disabled_rule_ids=normalize_disabled_rule_ids(disabled_rule_ids) or None,
    )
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


def _save_tasks(tasks: list[ReviewTask]) -> None:
    if not tasks:
        return
    with Session(engine) as session:
        session.add_all(tasks)
        session.commit()
        for task in tasks:
            session.refresh(task)


def _resolve_diff_repo_root(repo_root: str | Path | None) -> Path:
    if repo_root is None:
        root = settings.core_root
    else:
        candidate = Path(repo_root).expanduser()
        if not candidate.is_absolute():
            candidate = settings.core_root / candidate
        root = candidate
    root = root.resolve()
    allowlist = settings.repo_root_allowlist
    if allowlist and not any(
        root == allowed or allowed in root.parents for allowed in allowlist
    ):
        raise PermissionError(f"repo_root 不在允许的仓库目录白名单中：{root}")
    if not root.exists():
        raise FileNotFoundError(f"仓库根目录不存在：{root}")
    if not root.is_dir():
        raise ValueError(f"repo_root 不是目录：{root}")
    return root


def _normalize_diff_context(value: int | None) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("diff_context_lines 必须是非负整数")
    if isinstance(value, float) and not value.is_integer():
        raise ValueError("diff_context_lines 必须是非负整数")
    try:
        context = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("diff_context_lines 必须是非负整数") from exc
    if context < 0:
        raise ValueError("diff_context_lines 必须是非负整数")
    return context


def _diff_target_key(target: str, root: Path) -> str:
    """Derive the parsed-diff lookup key the same way the core CLI does."""
    raw = Path(target).expanduser()
    if raw.is_absolute():
        try:
            return raw.resolve().relative_to(root).as_posix()
        except ValueError:
            return raw.as_posix()
    key = raw.as_posix()
    while key.startswith("./"):
        key = key[2:]
    return key


def _write_diff_patch(patch_id: str, diff_text: str) -> Path:
    diff_dir = Path(settings.diff_dir or (settings.data_dir / "diffs"))
    diff_dir.mkdir(parents=True, exist_ok=True)
    patch_path = diff_dir / f"{patch_id}.patch"
    patch_path.write_text(diff_text, encoding="utf-8")
    return patch_path


def _diff_entry(
    rel_path: str,
    status: str,
    *,
    reason: str | None = None,
    task_id: str | None = None,
    error: str | None = None,
) -> dict[str, object]:
    return {
        "path": rel_path,
        "status": status,
        "reason": reason,
        "task_id": task_id,
        "error": error,
    }


def create_diff_tasks(
    *,
    diff_text: str | None = None,
    repo_root: str | Path | None = None,
    base: str | None = None,
    head: str | None = None,
    target: str | None = None,
    diff_context_lines: int | None = None,
    disabled_rule_ids: list[str] | None = None,
) -> tuple[list[ReviewTask], list[dict[str, object]]]:
    """Create review tasks for the reviewable ``.java`` files in a diff.

    Either ``diff_text`` (a unified patch) or both ``base`` and ``head`` (git
    revisions in ``repo_root``) must be provided.  ``target`` switches to the
    single-file diff mode used by the core CLI.  Returns ``(tasks, entries)``
    where ``entries`` is an ordered per-file summary for the API response.
    """
    if diff_text is not None and (base is not None or head is not None):
        raise ValueError("diff_text 与 base/head 只能提供一种")
    if diff_text is None and not (base and head):
        raise ValueError("需要提供 diff 文本，或同时提供 base 和 head")
    if diff_text is not None and not isinstance(diff_text, str):
        raise ValueError("diff_text 必须是字符串")

    root = _resolve_diff_repo_root(repo_root)
    context = _normalize_diff_context(diff_context_lines)
    disabled = normalize_disabled_rule_ids(disabled_rule_ids) or None

    if diff_text is not None:
        parsed = parse_core_diff(diff_text)
    else:
        parsed = run_core_git_diff(root, base=base, head=head)
    patch_text = (
        diff_text if diff_text is not None
        else str(getattr(parsed, "raw_text", "") or "")
    )

    root_text = str(root)
    base_value = base if diff_text is None else None
    head_value = head if diff_text is None else None

    def make_task(
        diff_file: Any,
        source_path: Path,
        task_batch_id: str | None,
        patch_path: Path | None,
    ) -> ReviewTask:
        return ReviewTask(
            filename=Path(diff_file.path).name,
            source_kind="path",
            source_path=str(source_path),
            batch_id=task_batch_id,
            disabled_rule_ids=disabled,
            review_mode="diff",
            repo_root=root_text,
            diff_context_lines=context,
            diff_patch_path=str(patch_path) if patch_path is not None else None,
            diff_base=base_value,
            diff_head=head_value,
            diff_json=diff_file_to_dict(diff_file),
        )

    if target is not None:
        target_text = str(target).strip()
        if not target_text:
            raise ValueError("diff 模式下的 path 不能为空")
        raw_target = Path(target_text).expanduser()
        target_path = (
            raw_target if raw_target.is_absolute() else root / raw_target
        ).resolve()
        if target_path.is_dir():
            raise ValueError("diff 模式下 path 仅支持单个 .java 文件")
        key = _diff_target_key(target_text, root)
        diff_file = next(
            (
                item for item in parsed.files
                if item.path == key or (item.old_path or "") == key
            ),
            None,
        )
        if diff_file is None:
            raise ValueError(f"file not found in diff: {key}")
        if diff_file.status in ("deleted", "binary"):
            return [], [_diff_entry(
                diff_file.path, "skipped", reason=diff_file.status)]
        if Path(diff_file.path).suffix.lower() != ".java":
            return [], [_diff_entry(
                diff_file.path, "skipped", reason="not_java")]
        if not diff_file.has_added_lines:
            return [], [_diff_entry(
                diff_file.path, "skipped", reason="no_added_lines")]
        if not target_path.is_file():
            raise FileNotFoundError(f"目标文件不存在：{target_path}")
        patch_path = (
            _write_diff_patch(uuid4().hex, patch_text)
            if patch_text else None
        )
        task = make_task(diff_file, target_path, None, patch_path)
        _save_tasks([task])
        return [task], [
            _diff_entry(diff_file.path, "reviewed", task_id=task.id)
        ]

    entries: list[dict[str, object]] = []
    candidates: list[tuple[Any, Path]] = []
    for diff_file in parsed.files:
        rel = diff_file.path
        if diff_file.status == "deleted":
            entries.append(_diff_entry(rel, "skipped", reason="deleted"))
            continue
        if diff_file.is_binary:
            entries.append(_diff_entry(rel, "skipped", reason="binary"))
            continue
        if Path(rel).suffix.lower() != ".java":
            entries.append(_diff_entry(rel, "skipped", reason="not_java"))
            continue
        if not diff_file.has_added_lines:
            entries.append(_diff_entry(rel, "skipped", reason="no_added_lines"))
            continue
        try:
            target_path = (root / rel).resolve()
            target_path.relative_to(root)
        except ValueError:
            entries.append(_diff_entry(
                rel, "failed", reason="invalid_path",
                error=f"path escapes repository root: {rel}",
            ))
            continue
        except OSError as exc:
            entries.append(_diff_entry(
                rel, "failed", reason="invalid_path",
                error=f"cannot resolve path {rel}: {exc}",
            ))
            continue
        if not target_path.is_file():
            entries.append(_diff_entry(
                rel, "failed", reason="missing_file",
                error=f"target file does not exist: {rel}",
            ))
            continue
        entries.append(_diff_entry(rel, "reviewed"))
        candidates.append((diff_file, target_path))

    if not candidates:
        return [], entries

    batch_id = uuid4().hex
    patch_path = (
        _write_diff_patch(batch_id, patch_text)
        if patch_text else None
    )
    tasks = [
        make_task(diff_file, target_path, batch_id, patch_path)
        for diff_file, target_path in candidates
    ]
    _save_tasks(tasks)
    task_iter = iter(tasks)
    for entry in entries:
        if entry["status"] == "reviewed":
            entry["task_id"] = next(task_iter).id
    return tasks, entries


def _replay_run_dir(run_id: str | None, run_dir: str | None) -> Path:
    """Resolve a cached run directory (no scan / model call, A8 replay)."""
    if bool(run_id) == bool(run_dir):
        raise ValueError("run_id 与 run_dir 必须且只能提供一个")
    if run_dir:
        candidate = Path(run_dir).expanduser()
        if candidate.is_absolute():
            resolved = candidate
        else:
            options = [settings.core_root / candidate, settings.core_root.parent / candidate]
            resolved = next((item for item in options if item.is_dir()), options[0])
    else:
        assert run_id is not None
        clean_id = run_id.strip()
        if not clean_id or any(ch in clean_id for ch in ("/", "\\", "..")):
            raise ValueError("run_id 不合法")
        options = [
            settings.core_root / "data" / "runs" / clean_id,
            settings.data_dir / "runs" / clean_id,
        ]
        resolved = next((item for item in options if item.is_dir()), options[0])
    resolved = resolved.resolve()
    if not resolved.is_dir():
        raise FileNotFoundError(f"缓存运行目录不存在：{resolved}")
    missing = [
        name for name in ("result.json", "evidence.json", "meta.json")
        if not (resolved / name).is_file()
    ]
    if missing:
        raise FileNotFoundError(
            f"缓存产物不完整，缺少：{', '.join(missing)}（{resolved}）"
        )
    return resolved


def _replay_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"缓存产物无法解析：{path.name}") from exc


def create_replay_task(
    *, run_id: str | None = None, run_dir: str | None = None
) -> ReviewTask:
    """Create a completed task from cached core artifacts (A8, offline replay)."""
    cache_dir = _replay_run_dir(run_id, run_dir)
    payload = _replay_json(cache_dir / "result.json")
    evidence = _replay_json(cache_dir / "evidence.json")
    meta = _replay_json(cache_dir / "meta.json")
    if not isinstance(payload, dict) or not isinstance(payload.get("review_result"), dict):
        raise ValueError("result.json 缺少 review_result")
    if not isinstance(evidence, list):
        raise ValueError("evidence.json 格式不正确")
    if not isinstance(meta, dict):
        raise ValueError("meta.json 格式不正确")

    review_result = payload["review_result"]
    findings = review_result.get("findings")
    finding_count = len(findings) if isinstance(findings, list) else 0
    source_path = str(meta.get("source_path") or "")
    filename = Path(str(meta.get("file") or source_path or cache_dir.name)).name
    diff_meta = meta.get("diff")
    review_mode = "diff" if isinstance(diff_meta, dict) else "file"
    replay_context_lines: int | None = None
    if isinstance(diff_meta, dict):
        raw_context = diff_meta.get("context_lines")
        if isinstance(raw_context, int) and not isinstance(raw_context, bool):
            replay_context_lines = max(0, raw_context)

    tier_b_status: str | None = None
    tier_b_payload: dict | None = None
    tier_b_model: str | None = None
    tier_b_duration: int | None = None
    tier_b_error: str | None = None
    tier_b_path = cache_dir / "tier_b.json"
    if tier_b_path.is_file():
        loaded = _replay_json(tier_b_path)
        if isinstance(loaded, dict):
            tier_b_payload = loaded
            raw_status = str(loaded.get("status") or "completed")
            tier_b_status = "completed" if raw_status == "completed" else "failed"
            tier_b_model = loaded.get("requested_model")
            elapsed = loaded.get("elapsed_ms")
            tier_b_duration = int(elapsed) if isinstance(elapsed, (int, float)) else None
            tier_b_error = loaded.get("error")

    now = utcnow()
    task = ReviewTask(
        filename=filename,
        source_kind="replay",
        source_path=source_path,
        replay=True,
        status="completed",
        review_mode=review_mode,
        diff_context_lines=replay_context_lines,
        model=payload.get("requested_model"),
        run_id=str(meta.get("run_id") or cache_dir.name),
        run_dir=str(cache_dir),
        evidence_count=len(evidence),
        finding_count=finding_count,
        duration_ms=0,
        result_json=review_result,
        validation_json=(
            payload.get("validation_report")
            if isinstance(payload.get("validation_report"), dict) else None
        ),
        meta_json=meta,
        tier_b_status=tier_b_status,
        tier_b_model=tier_b_model,
        tier_b_json=tier_b_payload,
        tier_b_error=tier_b_error,
        tier_b_duration_ms=tier_b_duration,
        tier_b_finished_at=(now if tier_b_payload is not None else None),
        started_at=now,
        finished_at=now,
    )
    with Session(engine) as session:
        session.add(task)
        session.commit()
        session.refresh(task)
    logger.info("已从缓存回放审查任务 {}（run_dir={}）", task.id, cache_dir)
    return task


def run_review_task(task_id: str) -> None:
    """Execute one review in the background (called by FastAPI BackgroundTasks)."""
    with Session(engine) as session:
        task = session.get(ReviewTask, task_id)
        if task is None:
            logger.warning("审查任务不存在：{}", task_id)
            return
        target = task.source_path
        disabled_rule_ids = task.disabled_rule_ids
        review_mode = task.review_mode or "file"
        diff_context_lines = task.diff_context_lines
        diff_payload = task.diff_json if review_mode == "diff" else None
        repo_root = task.repo_root if review_mode == "diff" else None

    with _review_semaphore:
        update_task_fields(task_id, status="running", started_at=utcnow(), error=None)
        started = time.perf_counter()
        try:
            diff_file = None
            if review_mode == "diff":
                if not isinstance(diff_payload, dict):
                    raise ValueError("diff 任务缺少 diff_json，无法按 diff 模式运行")
                diff_file = diff_file_from_dict(diff_payload)
            run_result = run_core_review(
                target,
                disabled_rule_ids=disabled_rule_ids,
                diff=diff_file,
                diff_context_lines=diff_context_lines,
                repo_root=repo_root,
            )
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


def run_tier_b_task(task_id: str) -> None:
    """Run the independent Tier B call after Tier A has completed."""
    with Session(engine) as session:
        task = session.get(ReviewTask, task_id)
        if task is None:
            logger.warning("审查任务不存在：{}", task_id)
            return
        status = task.status
        run_dir = task.run_dir

    if status != "completed" or not run_dir:
        update_task_fields(
            task_id,
            tier_b_status="failed",
            tier_b_error="Tier A 未完成，未执行 Tier B",
            tier_b_finished_at=utcnow(),
        )
        return

    with _review_semaphore:
        update_task_fields(
            task_id,
            tier_b_status="running",
            tier_b_started_at=utcnow(),
            tier_b_error=None,
        )
        started = time.perf_counter()
        try:
            tier_b_result = run_core_tier_b(run_dir)
            result_dir = Path(getattr(tier_b_result, "run_dir", run_dir))
            payload = _read_json(result_dir / "tier_b.json")
            payload = payload if isinstance(payload, dict) else {}
            update_task_fields(
                task_id,
                tier_b_status="completed",
                tier_b_model=getattr(tier_b_result, "requested_model", None),
                tier_b_json=payload,
                tier_b_duration_ms=int((time.perf_counter() - started) * 1000),
                tier_b_finished_at=utcnow(),
            )
            observations = payload.get("observations")
            logger.info(
                "Tier B 任务 {} 完成，补充观察 {} 条",
                task_id,
                len(observations) if isinstance(observations, list) else 0,
            )
        except Exception as exc:  # noqa: BLE001 - task must never crash the worker
            logger.exception("Tier B 任务 {} 失败", task_id)
            update_task_fields(
                task_id,
                tier_b_status="failed",
                tier_b_error=str(exc) or exc.__class__.__name__,
                tier_b_duration_ms=int((time.perf_counter() - started) * 1000),
                tier_b_finished_at=utcnow(),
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


def read_patch(task: ReviewTask) -> str:
    """Return the raw unified diff text of a diff-mode task."""
    if (task.review_mode or "file") != "diff":
        raise ValueError("该任务不是 diff 审查模式")
    if task.diff_patch_path:
        path = Path(task.diff_patch_path)
        if path.is_file():
            return path.read_text(encoding="utf-8", errors="replace")
    if task.repo_root and task.diff_base and task.diff_head:
        try:
            parsed = run_core_git_diff(
                Path(task.repo_root), base=task.diff_base, head=task.diff_head
            )
        except Exception as exc:  # noqa: BLE001
            raise FileNotFoundError(f"补丁原文已不存在，且无法重新生成：{exc}") from exc
        raw_text = str(getattr(parsed, "raw_text", "") or "")
        if raw_text.strip():
            return raw_text
    raise FileNotFoundError("补丁原文已不存在")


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
    detail.tier_b = task.tier_b_json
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
    batch_id: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[ReviewTask], int]:
    statement = select(ReviewTask)
    count_statement = select(func.count(ReviewTask.id))
    if status:
        statement = statement.where(ReviewTask.status == status)
        count_statement = count_statement.where(ReviewTask.status == status)
    if batch_id:
        statement = statement.where(ReviewTask.batch_id == batch_id)
        count_statement = count_statement.where(ReviewTask.batch_id == batch_id)
    total = session.exec(count_statement).one()
    items = session.exec(
        statement.order_by(ReviewTask.created_at.desc()).offset(offset).limit(limit)
    ).all()
    return list(items), int(total)

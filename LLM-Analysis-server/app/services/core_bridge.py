"""Bridge that loads the existing ``code-review-mvp`` package as a library.

Both the server and ``code-review-mvp`` use a top-level package named ``app``.
To avoid an import collision, the core package directory is loaded under the
alias ``llm_analysis_core_app`` via importlib; its internal relative imports
keep working unchanged.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
import threading
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import ModuleType
from typing import Any

from app.core.config import settings

CORE_ALIAS = "llm_analysis_core_app"


class CoreBridgeError(RuntimeError):
    """Raised when the review core cannot be loaded."""


@dataclass(frozen=True)
class CoreModules:
    review: ModuleType
    diff_review: ModuleType
    schemas: ModuleType
    evidence: ModuleType
    tier_b: ModuleType
    evaluate: ModuleType
    metrics: ModuleType


_load_lock = threading.Lock()


@lru_cache(maxsize=1)
def _load_core() -> CoreModules:
    core_app_dir = settings.core_root / "app"
    if not (core_app_dir / "review.py").is_file():
        raise CoreBridgeError(
            f"未找到审查核心：{core_app_dir}，请检查 LLM_ANALYSIS_CORE_ROOT 配置"
        )

    if CORE_ALIAS not in sys.modules:
        init_file = core_app_dir / "__init__.py"
        spec = importlib.util.spec_from_file_location(
            CORE_ALIAS,
            init_file,
            submodule_search_locations=[str(core_app_dir)],
        )
        if spec is None or spec.loader is None:
            raise CoreBridgeError(f"无法创建审查核心模块：{init_file}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[CORE_ALIAS] = module
        try:
            spec.loader.exec_module(module)
        except Exception as exc:  # pragma: no cover - import failure path
            sys.modules.pop(CORE_ALIAS, None)
            raise CoreBridgeError(f"加载审查核心失败：{exc}") from exc

    try:
        review = importlib.import_module(f"{CORE_ALIAS}.review")
        diff_review = importlib.import_module(f"{CORE_ALIAS}.diff_review")
        schemas = importlib.import_module(f"{CORE_ALIAS}.schemas")
        evidence = importlib.import_module(f"{CORE_ALIAS}.evidence")
        tier_b = importlib.import_module(f"{CORE_ALIAS}.tier_b")
        evaluate = importlib.import_module(f"{CORE_ALIAS}.evaluate")
        metrics = importlib.import_module(f"{CORE_ALIAS}.metrics")
    except Exception as exc:  # pragma: no cover - import failure path
        raise CoreBridgeError(f"加载审查核心模块失败：{exc}") from exc

    return CoreModules(
        review=review,
        diff_review=diff_review,
        schemas=schemas,
        evidence=evidence,
        tier_b=tier_b,
        evaluate=evaluate,
        metrics=metrics,
    )


def load_core() -> CoreModules:
    with _load_lock:
        return _load_core()


def run_core_review(
    target: str | Path,
    *,
    disabled_rule_ids: list[str] | None = None,
    diff: Any | None = None,
    diff_context_lines: int | None = None,
    repo_root: str | Path | None = None,
) -> Any:
    """Run the M2 pipeline from code-review-mvp on one Java file.

    ``diff``/``diff_context_lines``/``repo_root`` are forwarded to
    ``review_file`` so a task can run in diff-filtered mode.  When ``diff`` is
    ``None`` the core keeps its original full-file behaviour.
    """
    core = load_core()
    return core.review.review_file(
        target,
        runs_root=str(settings.runs_dir),
        disabled_rule_ids=disabled_rule_ids or None,
        diff=diff,
        diff_context_lines=diff_context_lines,
        repo_root=repo_root,
    )


def parse_core_diff(diff_text: str) -> Any:
    """Parse a unified diff with the core parser, enforcing its size cap."""
    if not isinstance(diff_text, str):
        raise ValueError("diff_text 必须是字符串")
    core = load_core()
    if len(diff_text.encode("utf-8")) > core.diff_review.DIFF_MAX_BYTES:
        raise core.diff_review.DiffError(
            f"diff is larger than {core.diff_review.DIFF_MAX_BYTES} bytes"
        )
    return core.diff_review.parse_unified_diff(diff_text)


def run_core_git_diff(
    repo_root: str | Path,
    *,
    base: str,
    head: str,
) -> Any:
    """Compute a parsed ``base...head`` diff for ``repo_root`` via git."""
    core = load_core()
    return core.diff_review.git_diff(
        Path(repo_root).resolve(),
        base=base,
        head=head,
    )


def diff_file_to_dict(diff_file: Any) -> dict[str, Any]:
    """Serialize a core ``DiffFile`` into a JSON-friendly dict."""
    return {
        "path": diff_file.path,
        "old_path": diff_file.old_path,
        "status": diff_file.status,
        "is_binary": bool(diff_file.is_binary),
        "added_lines": sorted(int(line) for line in diff_file.added_lines),
        "removed_lines": sorted(int(line) for line in diff_file.removed_lines),
        "had_changes": bool(diff_file.had_changes),
        "hunks": [
            {
                "old_start": hunk.old_start,
                "old_count": hunk.old_count,
                "new_start": hunk.new_start,
                "new_count": hunk.new_count,
            }
            for hunk in diff_file.hunks
        ],
    }


def diff_file_from_dict(data: dict[str, Any]) -> Any:
    """Rebuild a core ``DiffFile`` from the output of ``diff_file_to_dict``."""
    if not isinstance(data, dict):
        raise ValueError("diff 数据必须是对象")
    path = data.get("path")
    if not isinstance(path, str) or not path:
        raise ValueError("diff 数据缺少 path")
    core = load_core()
    valid_status = {"added", "modified", "renamed", "deleted", "copied", "binary"}
    status = str(data.get("status") or "modified")
    if status not in valid_status:
        raise ValueError(f"diff status 不合法：{status}")
    old_path = data.get("old_path")
    if old_path is not None and not isinstance(old_path, str):
        raise ValueError("diff old_path 必须是字符串")
    try:
        added_lines = frozenset(int(line) for line in data.get("added_lines") or [])
        removed_lines = frozenset(
            int(line) for line in data.get("removed_lines") or []
        )
        hunks = tuple(
            core.diff_review.Hunk(
                old_start=int(item["old_start"]),
                old_count=int(item["old_count"]),
                new_start=int(item["new_start"]),
                new_count=int(item["new_count"]),
            )
            for item in data.get("hunks") or []
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"diff 数据格式不正确：{exc}") from exc
    return core.diff_review.DiffFile(
        path=path,
        old_path=old_path,
        status=status,  # type: ignore[arg-type]
        is_binary=bool(data.get("is_binary", False)),
        added_lines=added_lines,
        removed_lines=removed_lines,
        hunks=hunks,
        had_changes=bool(data.get("had_changes", True)),
    )


def run_core_tier_b(run_dir: str | Path) -> Any:
    """Run Tier B for an existing Tier A run directory."""
    core = load_core()
    return core.tier_b.run_tier_b(run_dir)


def load_core_ground_truths(
    ground_truth_path: str | Path,
    *,
    sample_ids: list[str] | None = None,
    limit: int | None = None,
) -> list[Any]:
    """Load BuggyService JSON or OWASP expected-results CSV ground truths."""
    core = load_core()
    path = Path(ground_truth_path)
    if path.suffix.lower() == ".json":
        ground_truths = core.metrics.load_ground_truth(path)
        if sample_ids:
            wanted = set(sample_ids)
            ground_truths = [gt for gt in ground_truths if gt.sample_id in wanted]
        if limit is not None:
            ground_truths = ground_truths[: max(0, limit)]
        return ground_truths
    return core.metrics.load_ground_truth(
        path,
        sample_ids=sample_ids or None,
        limit=limit,
    )


def run_core_eval_sample(
    ground_truth: Any,
    *,
    mode: str,
    source_root: str | Path | None = None,
    model: str | None = None,
    snapshot_date: str | None = None,
    runs_root: str | Path | None = None,
    line_tolerance: int = 2,
) -> Any:
    """Evaluate one loaded ground-truth sample in B1 / B2 / B3."""
    core = load_core()
    return core.evaluate.evaluate_one(
        ground_truth,
        mode=mode,
        source_root=source_root,
        model=model,
        snapshot_date=snapshot_date,
        runs_root=runs_root,
        line_tolerance=line_tolerance,
    )


def core_eval_payload(evaluation: Any) -> dict[str, Any]:
    return load_core().evaluate.evaluation_payload(evaluation)


def core_eval_from_payload(data: dict[str, Any]) -> Any:
    return load_core().evaluate.evaluation_from_payload(data)


def core_eval_default_metadata(
    mode: str, model: str | None, metadata: dict[str, Any] | None = None
) -> dict[str, Any]:
    return load_core().evaluate.default_metadata(mode, model, metadata)


def write_core_eval_csv(
    path: str | Path,
    completed: list[Any],
    *,
    metadata: dict[str, Any] | None = None,
    errors: list[tuple[str, str]] | None = None,
) -> Path:
    core = load_core()
    return core.metrics.write_metrics_csv(
        path,
        completed,
        metadata=metadata,
        errors=errors,
    )


def core_eval_rates(completed: list[Any]) -> dict[str, float | None]:
    core = load_core()
    total = core.metrics.aggregate(completed)
    return core.metrics.compute_rates(total)

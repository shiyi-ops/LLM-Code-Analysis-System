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
        schemas = importlib.import_module(f"{CORE_ALIAS}.schemas")
        evidence = importlib.import_module(f"{CORE_ALIAS}.evidence")
        tier_b = importlib.import_module(f"{CORE_ALIAS}.tier_b")
        evaluate = importlib.import_module(f"{CORE_ALIAS}.evaluate")
        metrics = importlib.import_module(f"{CORE_ALIAS}.metrics")
    except Exception as exc:  # pragma: no cover - import failure path
        raise CoreBridgeError(f"加载审查核心模块失败：{exc}") from exc

    return CoreModules(
        review=review,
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
) -> Any:
    """Run the M2 pipeline from code-review-mvp on one Java file."""
    core = load_core()
    return core.review.review_file(
        target,
        runs_root=str(settings.runs_dir),
        disabled_rule_ids=disabled_rule_ids or None,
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

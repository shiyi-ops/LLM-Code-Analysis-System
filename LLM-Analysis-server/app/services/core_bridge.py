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
    except Exception as exc:  # pragma: no cover - import failure path
        raise CoreBridgeError(f"加载审查核心模块失败：{exc}") from exc

    return CoreModules(review=review, schemas=schemas, evidence=evidence)


def load_core() -> CoreModules:
    with _load_lock:
        return _load_core()


def run_core_review(target: str | Path) -> Any:
    """Run the M2 pipeline from code-review-mvp on one Java file."""
    core = load_core()
    return core.review.review_file(target, runs_root=str(settings.runs_dir))

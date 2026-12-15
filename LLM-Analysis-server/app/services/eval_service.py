"""Evaluation service placeholder.

The API routes and the ``EvalRun`` table are reserved for the batch evaluation
feature (FR-08: eight metrics + CSV export). The metric engine is intentionally
not implemented in this scaffold; see ``app/services/eval_service.py`` as the
extension point and the requirements document section 5.2 for definitions.
"""

from __future__ import annotations

from app.models.eval import EvalRun


def run_eval(eval_id: str) -> None:  # pragma: no cover - placeholder
    raise NotImplementedError(
        "评测指标引擎尚未接入：请在 compute_metrics() 中实现八项指标并更新 EvalRun.metrics_json"
    )


def compute_metrics(task_id: str, ground_truth_path: str | None = None) -> dict:
    raise NotImplementedError(
        "评测指标引擎尚未接入。可参考 doc/选题一-需求规格说明书与MVP方案.docx 第 5.2 节指标定义。"
    )


def get_eval(session, eval_id: str) -> EvalRun | None:  # type: ignore[no-untyped-def]
    return session.get(EvalRun, eval_id)

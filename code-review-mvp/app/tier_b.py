"""Tier B independent, evidence-free supplementary review.

The call deliberately sees only the source file.  Its output schema
(``TierBResult``) has no line/evidence fields, so Tier B findings can never be
positioned or cited as grounded conclusions.  Results are written next to the
Tier A artifacts (``tier_b.json`` / ``tier_b_response.json`` /
``tier_b_prompt.txt``) and are recorded separately from Tier A metrics.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import llm as llm_module
from .llm import AttemptRecord, LLMError, resolve_model
from .prompt import TIER_B_PROMPT_VERSION, build_tier_b_prompt
from .schemas import TierBResult


class TierBError(RuntimeError):
    """Tier B failed; Tier A artifacts remain valid and untouched."""

    def __init__(self, message: str, attempts: list[AttemptRecord] | None = None):
        super().__init__(message)
        self.attempts = attempts or []


@dataclass
class TierBRunResult:
    run_id: str
    run_dir: Path
    file: str
    result: TierBResult
    attempts: list[AttemptRecord]
    requested_model: str
    response_models: list[str]
    snapshot_date: str
    elapsed_ms: int
    prompt_version: str = TIER_B_PROMPT_VERSION


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _read_meta(run_dir: Path) -> dict[str, Any]:
    meta_path = run_dir / "meta.json"
    if not meta_path.is_file():
        return {}
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def token_usage_sum(attempts: list[Any]) -> dict[str, int] | None:
    """Sum prompt/completion/total token usage across attempts, if available."""
    totals = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    found = False
    for item in attempts:
        usage = item.get("usage") if isinstance(item, dict) else getattr(item, "usage", None)
        if not isinstance(usage, dict):
            continue
        found = True
        for key in totals:
            value = usage.get(key)
            if isinstance(value, (int, float)):
                totals[key] += int(value)
    return totals if found else None


def _response_models(attempts: list[AttemptRecord]) -> list[str]:
    models: list[str] = []
    for attempt in attempts:
        model = getattr(attempt, "response_model", None)
        if model and model not in models:
            models.append(str(model))
    return models


def _merge_meta(run_dir: Path, tier_b_meta: dict[str, Any]) -> None:
    meta = _read_meta(run_dir)
    meta["tier_b"] = tier_b_meta
    _write_json(run_dir / "meta.json", meta)


def run_tier_b(
    run_dir: str | Path,
    *,
    source_path: str | Path | None = None,
    file_name: str | None = None,
    llm: Any | None = None,
    model: str | None = None,
    client: Any | None = None,
    snapshot_date: str | None = None,
    max_chars: int | None = None,
) -> TierBRunResult:
    """Run the independent Tier B call and store its artifacts in ``run_dir``."""
    run_path = Path(run_dir)
    if not run_path.is_dir():
        raise TierBError(f"run directory does not exist: {run_path}")
    meta = _read_meta(run_path)
    run_id = str(meta.get("run_id") or run_path.name)

    raw_source = str(source_path) if source_path is not None else meta.get("source_path")
    if not raw_source:
        raise TierBError("cannot locate source file for Tier B")
    resolved = Path(raw_source)
    if not resolved.is_absolute():
        resolved = Path.cwd() / resolved
    if not resolved.is_file():
        raise TierBError(f"source file does not exist: {resolved}")

    actual_file = str(file_name or meta.get("file") or resolved.name)
    try:
        file_code = resolved.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise TierBError(f"source is not UTF-8: {resolved}") from exc

    prompt = build_tier_b_prompt(actual_file, file_code, max_chars=max_chars)
    (run_path / "tier_b_prompt.txt").write_text(prompt, encoding="utf-8")

    try:
        if llm is not None:
            response = llm.review_tier_b_with_attempts(actual_file, file_code)
        else:
            response = llm_module.review_tier_b_with_attempts(
                actual_file,
                file_code,
                model=model,
                client=client,
                snapshot_date=snapshot_date,
                max_chars=max_chars,
            )
    except LLMError as exc:
        error_payload = {
            "status": "error",
            "error": str(exc),
            "requested_model": resolve_model(model) if llm is None else (model or ""),
            "attempts": [item.to_dict() for item in exc.attempts],
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }
        _write_json(run_path / "tier_b_response.json", error_payload)
        _merge_meta(run_path, {"status": "failed", "error": str(exc)})
        raise TierBError(f"Tier B 调用失败：{exc}", exc.attempts) from exc

    attempts = list(response.attempts)
    usage = token_usage_sum(attempts)
    response_models = _response_models(attempts)
    generated_at = datetime.now(timezone.utc).isoformat()
    _write_json(
        run_path / "tier_b_response.json",
        {
            "status": "completed",
            "requested_model": response.requested_model,
            "snapshot_date": response.snapshot_date,
            "elapsed_ms": response.elapsed_ms,
            "attempts": [item.to_dict() for item in attempts],
            "generated_at": generated_at,
        },
    )
    result = response.result
    tier_b_payload = {
        "run_id": run_id,
        "status": "completed",
        "summary": result.summary,
        "observations": [obs.model_dump() for obs in result.observations],
        "requested_model": response.requested_model,
        "response_models": response_models,
        "snapshot_date": response.snapshot_date,
        "prompt_version": TIER_B_PROMPT_VERSION,
        "elapsed_ms": response.elapsed_ms,
        "token_usage": usage,
        "observation_count": len(result.observations),
        "generated_at": generated_at,
    }
    _write_json(run_path / "tier_b.json", tier_b_payload)
    _merge_meta(
        run_path,
        {
            "status": "completed",
            "requested_model": response.requested_model,
            "elapsed_ms": response.elapsed_ms,
            "observation_count": len(result.observations),
            "token_usage": usage,
        },
    )
    return TierBRunResult(
        run_id=run_id,
        run_dir=run_path,
        file=actual_file,
        result=result,
        attempts=attempts,
        requested_model=response.requested_model,
        response_models=response_models,
        snapshot_date=response.snapshot_date,
        elapsed_ms=response.elapsed_ms,
        prompt_version=TIER_B_PROMPT_VERSION,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.tier_b",
        description="独立无证据的 Tier B 补充观察（不引用证据、不输出行号）。",
    )
    parser.add_argument("run_dir", help="Tier A run directory (contains meta.json)")
    parser.add_argument("--source", default=None, help="override source path")
    parser.add_argument("--model", default=None, help="requested model id")
    args = parser.parse_args(argv)
    try:
        run = run_tier_b(args.run_dir, source_path=args.source, model=args.model)
    except TierBError as exc:
        print(f"tier B failed: {exc}", file=sys.stderr)
        return 1
    print(f"run: {run.run_dir}")
    print(f"file: {run.file}")
    print(f"model: {run.requested_model} "
          f"(response: {', '.join(run.response_models) or '-'})")
    print(f"observations: {len(run.result.observations)}")
    print(f"result: {run.run_dir / 'tier_b.json'}")
    return 0


__all__ = [
    "TIER_B_PROMPT_VERSION",
    "TierBError",
    "TierBRunResult",
    "main",
    "run_tier_b",
    "token_usage_sum",
]


if __name__ == "__main__":
    raise SystemExit(main())

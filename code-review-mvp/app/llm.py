"""DeepSeek LLM adapter: OpenAI SDK + Instructor + Pydantic (FR-05)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import time
from typing import Any

import instructor
from instructor.core import Hooks
from openai import OpenAI

from . import config
from .evidence import Context
from .prompt import B2_PROMPT_VERSION, build_b2_prompt, build_prompt, build_tier_b_prompt
from .schemas import B2Result, ReviewResult, ReviewResultNoVerdicts, TierBResult

SYSTEM_PROMPT = (
    "你是一名严谨的 Java 代码安全审查员。"
    "你只能根据用户提供的静态分析证据做出裁决，不得引入证据之外的缺陷。"
    "输出必须符合 ReviewResult 结构。"
)
SYSTEM_PROMPT_TIER_B = (
    "你是一名严谨的 Java 代码安全审查员。"
    "本轮不提供任何静态分析证据、证据 ID 或裁决结果，你只能依据用户给出的源码独立给出补充观察，"
    "不得声称观察已被证据确认。输出必须符合 TierBResult 结构；"
    "该结构不包含任何行号或证据引用字段，不要输出定位信息。"
)
SYSTEM_PROMPT_B2 = (
    "你是一名严谨的 Java 代码安全审查员。"
    "本轮是基线审查（B2），不提供任何静态分析证据、证据 ID 或裁决结果，"
    "你只能依据用户给出的源码直接给出审查结论。"
    "不得编造源码中不存在的行号、代码片段或标识符。输出必须符合 B2Result 结构。"
)
SYSTEM_PROMPT_NO_VERDICTS = (
    "你是一名严谨的 Java 代码安全审查员。"
    "本轮不输出逐条证据 verdict，只能基于用户提供的静态分析证据生成 findings，"
    "不得引入证据之外的缺陷。输出必须符合 ReviewResultNoVerdicts 结构。"
)

DEFAULT_MODEL = "deepseek-flash"
DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_API_KEY = None
SCHEMA_RETRIES = 1
TRANSPORT_RETRIES = 2


class LLMError(RuntimeError):
    """The model call failed after Instructor's schema retry."""

    def __init__(self, message: str, attempts: list["AttemptRecord"] | None = None):
        super().__init__(message)
        self.attempts = attempts or []


@dataclass
class AttemptRecord:
    stage: str
    attempt: int
    ok: bool
    error: str | None = None
    response_model: str | None = None
    response: Any | None = None
    usage: dict[str, Any] | None = None
    elapsed_ms: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "attempt": self.attempt,
            "ok": self.ok,
            "error": self.error,
            "response_model": self.response_model,
            "response": _jsonable(self.response),
            "usage": self.usage,
            "elapsed_ms": self.elapsed_ms,
        }


@dataclass
class LLMReview:
    result: ReviewResult
    attempts: list[AttemptRecord]
    requested_model: str
    snapshot_date: str
    elapsed_ms: int = 0


@dataclass
class LLMReviewNoVerdicts:
    result: ReviewResultNoVerdicts
    attempts: list[AttemptRecord]
    requested_model: str
    snapshot_date: str
    elapsed_ms: int = 0


@dataclass
class LLMTierBReview:
    result: TierBResult
    attempts: list[AttemptRecord]
    requested_model: str
    snapshot_date: str
    elapsed_ms: int = 0


@dataclass
class LLMB2Review:
    result: B2Result
    attempts: list[AttemptRecord]
    requested_model: str
    snapshot_date: str
    elapsed_ms: int = 0


def _jsonable(value: Any) -> Any:
    if value is None:
        return None
    if hasattr(value, "model_dump"):
        try:
            return value.model_dump(mode="json")
        except TypeError:
            try:
                return value.model_dump()
            except Exception:  # pragma: no cover - defensive
                pass
    if isinstance(value, (str, int, float, bool, list, dict)):
        return value
    return repr(value)


def _extract_usage(response: Any) -> dict[str, Any] | None:
    """Extract token usage from a raw OpenAI response, if present."""
    usage = getattr(response, "usage", None)
    if usage is None and isinstance(response, dict):
        usage = response.get("usage")
    if usage is None:
        return None
    if hasattr(usage, "model_dump"):
        try:
            usage = usage.model_dump()
        except Exception:  # pragma: no cover - defensive
            pass
    keys = ("prompt_tokens", "completion_tokens", "total_tokens")
    if isinstance(usage, dict):
        data = {key: usage.get(key) for key in keys if usage.get(key) is not None}
    else:
        data = {key: getattr(usage, key) for key in keys
                if getattr(usage, key, None) is not None}
    return data or None


def resolve_model(explicit: str | None = None) -> str:
    if explicit:
        return explicit
    return config.get("DEEPSEEK_MODEL", DEFAULT_MODEL) or DEFAULT_MODEL


def build_client(api_key: str | None = None,
                 base_url: str | None = None) -> Any:
    """Create the Instructor client; SDK owns transport retries."""
    key = api_key if api_key is not None else config.get("DEEPSEEK_API_KEY")
    if not key:
        raise LLMError(
            "DEEPSEEK_API_KEY 未设置：请在 code-review-mvp/.env 中填写（见 .env.example）。")
    base = base_url or config.get("DEEPSEEK_BASE_URL", DEFAULT_BASE_URL) or DEFAULT_BASE_URL
    sdk = OpenAI(
        api_key=key,
        base_url=base,
        max_retries=TRANSPORT_RETRIES,
        timeout=180.0,
    )
    return instructor.from_openai(sdk)


def _attempts_from_hooks(
    stage: str,
    responses: list[Any],
    parse_errors: list[tuple[Exception, dict[str, Any]]],
    completion_errors: list[tuple[Exception, dict[str, Any]]],
    *,
    final_ok: bool,
    started: float | None = None,
    response_times: list[float] | None = None,
    error_times: dict[int, float] | None = None,
) -> list[AttemptRecord]:
    error_by_attempt: dict[int, str] = {}
    for error, meta in parse_errors:
        n = int(meta.get("attempt_number") or len(error_by_attempt) + 1)
        error_by_attempt.setdefault(n, f"{type(error).__name__}: {error}")
    for error, meta in completion_errors:
        n = int(meta.get("attempt_number") or len(responses) + 1)
        error_by_attempt.setdefault(n, f"{type(error).__name__}: {error}")

    attempts: list[AttemptRecord] = []
    for index, response in enumerate(responses, start=1):
        model = getattr(response, "model", None)
        if model is None and isinstance(response, dict):
            model = response.get("model")
        error = error_by_attempt.get(index)
        attempts.append(AttemptRecord(
            stage=stage,
            attempt=index,
            ok=(final_ok and index == len(responses) and error is None),
            error=error,
            response_model=str(model) if model is not None else None,
            response=response,
            usage=_extract_usage(response),
        ))

    covered = {item.attempt for item in attempts}
    for index, error in sorted(error_by_attempt.items()):
        if index not in covered:
            attempts.append(AttemptRecord(
                stage=stage,
                attempt=index,
                ok=False,
                error=error,
                response_model=None,
                response=None,
            ))
    attempts.sort(key=lambda item: item.attempt)
    if started is not None:
        last = started
        for item in attempts:
            end_time = None
            if response_times and 1 <= item.attempt <= len(response_times):
                end_time = response_times[item.attempt - 1]
            if end_time is None and error_times:
                end_time = error_times.get(item.attempt)
            if end_time is not None and end_time >= last:
                item.elapsed_ms = int(round((end_time - last) * 1000))
                last = end_time
    return attempts


def _call_structured(
    *,
    messages: list[dict[str, str]],
    response_model: Any,
    requested_model: str,
    actual_client: Any,
    stage: str,
) -> tuple[Any, list[AttemptRecord], int]:
    started = time.perf_counter()
    hooks = Hooks()
    responses: list[Any] = []
    parse_errors: list[tuple[Exception, dict[str, Any]]] = []
    completion_errors: list[tuple[Exception, dict[str, Any]]] = []
    response_times: list[float] = []
    error_times: dict[int, float] = {}

    def on_response(response: Any) -> None:
        responses.append(response)
        response_times.append(time.perf_counter())

    def on_parse_error(error: Exception, **metadata: Any) -> None:
        parse_errors.append((error, metadata))
        n = int(metadata.get("attempt_number") or len(responses) or 1)
        error_times.setdefault(n, time.perf_counter())

    def on_completion_error(error: Exception, **metadata: Any) -> None:
        completion_errors.append((error, metadata))
        n = int(metadata.get("attempt_number") or len(responses) + 1)
        error_times.setdefault(n, time.perf_counter())

    hooks.on("completion:response", on_response)
    hooks.on("parse:error", on_parse_error)
    hooks.on("completion:error", on_completion_error)

    try:
        result, raw = actual_client.chat.completions.create_with_completion(
            model=requested_model,
            response_model=response_model,
            messages=messages,
            max_retries=SCHEMA_RETRIES,
            temperature=0,
            hooks=hooks,
        )
    except Exception as exc:
        attempts = _attempts_from_hooks(
            stage, responses, parse_errors, completion_errors, final_ok=False,
            started=started, response_times=response_times, error_times=error_times)
        raise LLMError(
            f"LLM 调用失败：{type(exc).__name__}: {exc}", attempts) from exc

    if not responses and raw is not None:
        responses.append(raw)
        response_times.append(time.perf_counter())
    attempts = _attempts_from_hooks(
        stage, responses, parse_errors, completion_errors, final_ok=True,
        started=started, response_times=response_times, error_times=error_times)
    elapsed_ms = int(round((time.perf_counter() - started) * 1000))
    return result, attempts, elapsed_ms


def review_with_attempts(
    context: Context,
    *,
    feedback: str | None = None,
    previous: ReviewResult | None = None,
    model: str | None = None,
    client: Any | None = None,
    snapshot_date: str | None = None,
    stage: str = "initial",
) -> LLMReview:
    """Call the model once (Instructor may retry schema once) and record attempts."""
    requested_model = resolve_model(model)
    prompt = build_prompt(context, feedback=feedback, previous=previous)
    actual_client = client if client is not None else build_client()
    result, attempts, elapsed_ms = _call_structured(
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        response_model=ReviewResult,
        requested_model=requested_model,
        actual_client=actual_client,
        stage=stage,
    )
    return LLMReview(
        result=result,
        attempts=attempts,
        requested_model=requested_model,
        snapshot_date=snapshot_date or date.today().isoformat(),
        elapsed_ms=elapsed_ms,
    )


def review_no_verdicts_with_attempts(
    context: Context,
    *,
    feedback: str | None = None,
    previous: ReviewResultNoVerdicts | ReviewResult | None = None,
    model: str | None = None,
    client: Any | None = None,
    snapshot_date: str | None = None,
    stage: str = "initial",
) -> LLMReviewNoVerdicts:
    """Ablation "去 verdicts": same evidence prompt, no verdict contract."""
    requested_model = resolve_model(model)
    prompt = build_prompt(
        context, feedback=feedback, previous=previous, verdicts_enabled=False)
    actual_client = client if client is not None else build_client()
    result, attempts, elapsed_ms = _call_structured(
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT_NO_VERDICTS},
            {"role": "user", "content": prompt},
        ],
        response_model=ReviewResultNoVerdicts,
        requested_model=requested_model,
        actual_client=actual_client,
        stage=stage,
    )
    return LLMReviewNoVerdicts(
        result=result,
        attempts=attempts,
        requested_model=requested_model,
        snapshot_date=snapshot_date or date.today().isoformat(),
        elapsed_ms=elapsed_ms,
    )


def review_tier_b_with_attempts(
    file_name: str,
    file_code: str,
    *,
    model: str | None = None,
    client: Any | None = None,
    snapshot_date: str | None = None,
    max_chars: int | None = None,
) -> LLMTierBReview:
    """Independent Tier B call: source only, no evidence and no evidence IDs."""
    requested_model = resolve_model(model)
    prompt = build_tier_b_prompt(file_name, file_code, max_chars=max_chars)
    actual_client = client if client is not None else build_client()
    result, attempts, elapsed_ms = _call_structured(
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT_TIER_B},
            {"role": "user", "content": prompt},
        ],
        response_model=TierBResult,
        requested_model=requested_model,
        actual_client=actual_client,
        stage="tier_b",
    )
    return LLMTierBReview(
        result=result,
        attempts=attempts,
        requested_model=requested_model,
        snapshot_date=snapshot_date or date.today().isoformat(),
        elapsed_ms=elapsed_ms,
    )


def review_tier_b(
    file_name: str,
    file_code: str,
    *,
    model: str | None = None,
    client: Any | None = None,
    snapshot_date: str | None = None,
    max_chars: int | None = None,
) -> TierBResult:
    """Return only the Tier B result (attempts via review_tier_b_with_attempts)."""
    return review_tier_b_with_attempts(
        file_name,
        file_code,
        model=model,
        client=client,
        snapshot_date=snapshot_date,
        max_chars=max_chars,
    ).result


def review_b2_with_attempts(
    file_name: str,
    file_code: str,
    *,
    model: str | None = None,
    client: Any | None = None,
    snapshot_date: str | None = None,
) -> LLMB2Review:
    """Baseline B2 call: source only, structured findings with line + CWE."""
    requested_model = resolve_model(model)
    prompt = build_b2_prompt(file_name, file_code)
    actual_client = client if client is not None else build_client()
    result, attempts, elapsed_ms = _call_structured(
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT_B2},
            {"role": "user", "content": prompt},
        ],
        response_model=B2Result,
        requested_model=requested_model,
        actual_client=actual_client,
        stage="b2",
    )
    return LLMB2Review(
        result=result,
        attempts=attempts,
        requested_model=requested_model,
        snapshot_date=snapshot_date or date.today().isoformat(),
        elapsed_ms=elapsed_ms,
    )


def review_b2(
    file_name: str,
    file_code: str,
    *,
    model: str | None = None,
    client: Any | None = None,
    snapshot_date: str | None = None,
) -> B2Result:
    return review_b2_with_attempts(
        file_name,
        file_code,
        model=model,
        client=client,
        snapshot_date=snapshot_date,
    ).result


def review(
    context: Context,
    *,
    feedback: str | None = None,
    previous: ReviewResult | None = None,
    model: str | None = None,
    client: Any | None = None,
    snapshot_date: str | None = None,
    stage: str = "initial",
) -> ReviewResult:
    """Return only the model-facing result (attempts via review_with_attempts)."""
    return review_with_attempts(
        context,
        feedback=feedback,
        previous=previous,
        model=model,
        client=client,
        snapshot_date=snapshot_date,
        stage=stage,
    ).result


__all__ = [
    "AttemptRecord",
    "B2_PROMPT_VERSION",
    "DEFAULT_MODEL",
    "LLMError",
    "LLMB2Review",
    "LLMReview",
    "LLMReviewNoVerdicts",
    "LLMTierBReview",
    "SYSTEM_PROMPT_B2",
    "SYSTEM_PROMPT_NO_VERDICTS",
    "SYSTEM_PROMPT",
    "SYSTEM_PROMPT_TIER_B",
    "build_client",
    "resolve_model",
    "review_b2",
    "review_b2_with_attempts",
    "review",
    "review_no_verdicts_with_attempts",
    "review_tier_b",
    "review_tier_b_with_attempts",
    "review_with_attempts",
]

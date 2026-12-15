"""DeepSeek LLM adapter: OpenAI SDK + Instructor + Pydantic (FR-05)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

import instructor
from instructor.core import Hooks
from openai import OpenAI

from . import config
from .evidence import Context
from .prompt import build_prompt
from .schemas import ReviewResult

SYSTEM_PROMPT = (
    "你是一名严谨的 Java 代码安全审查员。"
    "你只能根据用户提供的静态分析证据做出裁决，不得引入证据之外的缺陷。"
    "输出必须符合 ReviewResult 结构。"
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

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "attempt": self.attempt,
            "ok": self.ok,
            "error": self.error,
            "response_model": self.response_model,
            "response": _jsonable(self.response),
        }


@dataclass
class LLMReview:
    result: ReviewResult
    attempts: list[AttemptRecord]
    requested_model: str
    snapshot_date: str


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
    return attempts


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

    hooks = Hooks()
    responses: list[Any] = []
    parse_errors: list[tuple[Exception, dict[str, Any]]] = []
    completion_errors: list[tuple[Exception, dict[str, Any]]] = []

    def on_response(response: Any) -> None:
        responses.append(response)

    def on_parse_error(error: Exception, **metadata: Any) -> None:
        parse_errors.append((error, metadata))

    def on_completion_error(error: Exception, **metadata: Any) -> None:
        completion_errors.append((error, metadata))

    hooks.on("completion:response", on_response)
    hooks.on("parse:error", on_parse_error)
    hooks.on("completion:error", on_completion_error)

    actual_client = client if client is not None else build_client()
    try:
        result, raw = actual_client.chat.completions.create_with_completion(
            model=requested_model,
            response_model=ReviewResult,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            max_retries=SCHEMA_RETRIES,
            temperature=0,
            hooks=hooks,
        )
    except Exception as exc:
        attempts = _attempts_from_hooks(
            stage, responses, parse_errors, completion_errors, final_ok=False)
        raise LLMError(
            f"LLM 调用失败：{type(exc).__name__}: {exc}", attempts) from exc

    if not responses and raw is not None:
        responses.append(raw)
    attempts = _attempts_from_hooks(
        stage, responses, parse_errors, completion_errors, final_ok=True)
    return LLMReview(
        result=result,
        attempts=attempts,
        requested_model=requested_model,
        snapshot_date=snapshot_date or date.today().isoformat(),
    )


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
    "DEFAULT_MODEL",
    "LLMError",
    "LLMReview",
    "SYSTEM_PROMPT",
    "build_client",
    "resolve_model",
    "review",
    "review_with_attempts",
]

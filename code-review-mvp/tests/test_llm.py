"""Offline tests for the LLM adapter (no network)."""

from __future__ import annotations

import pytest

from app.evidence import Evidence, build_context
from app.llm import LLMError, build_client, review_with_attempts
from app.schemas import ReviewResult

SOURCE = 'public class A {\n    void f() {\n        String p = "x";\n    }\n}\n'
EV = Evidence(
    id="EV-0001", rule_id="java-hardcoded-secret", severity="ERROR",
    file="samples/A.java", start_line=3, end_line=3,
    snippet='        String p = "x";', message="Hard-coded secret",
    fingerprint="0" * 16,
)


def context():
    return build_context("samples/A.java", SOURCE, [EV])


def review_result() -> ReviewResult:
    return ReviewResult(summary="ok", verdicts=[], findings=[])


class FakeResponse:
    def __init__(self, model: str = "deepseek-flash"):
        self.model = model

    def model_dump(self, mode: str | None = None, **kwargs):
        return {"model": self.model, "choices": []}


class FakeClient:
    """Mimics the instructor create_with_completion surface."""

    def __init__(self, result: ReviewResult, *, emit_count: int = 1,
                 error: Exception | None = None):
        self.result = result
        self.emit_count = emit_count
        self.error = error
        self.calls: list[dict] = []

    @property
    def chat(self):
        return self

    @property
    def completions(self):
        return self

    def create_with_completion(self, **kwargs):
        self.calls.append(kwargs)
        hooks = kwargs.get("hooks")
        for i in range(self.emit_count):
            if hooks is not None:
                hooks.emit_completion_response(FakeResponse())
                if i < self.emit_count - 1:
                    hooks.emit_parse_error(
                        ValueError("schema boom"),
                        attempt_number=i + 1,
                        max_attempts=2,
                        is_last_attempt=False,
                    )
        if self.error is not None:
            raise self.error
        return self.result, FakeResponse()


def test_review_passes_model_messages_and_layered_retry_config():
    expected = review_result()
    client = FakeClient(expected)

    out = review_with_attempts(
        context(), client=client, model="deepseek-flash",
        snapshot_date="2026-12-15", stage="initial",
    )

    assert out.result == expected
    assert out.requested_model == "deepseek-flash"
    assert out.snapshot_date == "2026-12-15"
    call = client.calls[0]
    assert call["model"] == "deepseek-flash"
    assert call["response_model"] is ReviewResult
    assert call["max_retries"] == 1  # Instructor schema retry
    assert call["temperature"] == 0
    assert len(call["messages"]) == 2
    assert call["messages"][0]["role"] == "system"
    assert call["messages"][1]["role"] == "user"
    assert "samples/A.java" in call["messages"][1]["content"]
    assert "EV-0001" in call["messages"][1]["content"]
    assert len(out.attempts) == 1
    assert out.attempts[0].ok is True
    assert out.attempts[0].stage == "initial"
    assert out.attempts[0].response_model == "deepseek-flash"


def test_schema_retry_attempts_are_recorded_from_hooks():
    client = FakeClient(review_result(), emit_count=2)

    out = review_with_attempts(
        context(), client=client, model="deepseek-flash",
        snapshot_date="2026-12-15", stage="initial",
    )

    assert len(out.attempts) == 2
    assert out.attempts[0].ok is False
    assert out.attempts[0].attempt == 1
    assert "schema boom" in (out.attempts[0].error or "")
    assert out.attempts[1].ok is True
    assert out.attempts[1].attempt == 2
    assert out.attempts[1].error is None


def test_llm_failure_keeps_attempts_for_the_run_artifact():
    client = FakeClient(review_result(), emit_count=1,
                        error=RuntimeError("max retries exceeded"))

    with pytest.raises(LLMError) as excinfo:
        review_with_attempts(context(), client=client, model="deepseek-flash",
                             snapshot_date="2026-12-15", stage="initial")

    assert "max retries exceeded" in str(excinfo.value)
    assert len(excinfo.value.attempts) == 1
    assert excinfo.value.attempts[0].ok is False


def test_build_client_uses_sdk_transport_retries():
    client = build_client(api_key="sk-test", base_url="https://api.deepseek.com")
    assert client.client.max_retries == 2

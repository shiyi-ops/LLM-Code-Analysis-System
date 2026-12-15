"""Offline tests for Tier B (independent, evidence-free supplementary review)."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from app.llm import review_tier_b_with_attempts
from app.prompt import build_tier_b_prompt
from app.schemas import TierBObservation, TierBResult
from app.tier_b import run_tier_b

SOURCE = "\n".join([
    "public class A {",
    "    int f(int a, int b) {",
    "        return a / b;",
    "    }",
    "}",
])

TIER_B = TierBResult(
    summary="补充观察",
    observations=[TierBObservation(
        severity="medium", cwe="CWE-369", title="整数除零",
        reason="除数 b 未检查即参与除法", suggestion="检查 b 是否为 0",
    )],
)


class Usage:
    def __init__(self) -> None:
        self.prompt_tokens = 120
        self.completion_tokens = 30
        self.total_tokens = 150


class FakeResponse:
    def __init__(self) -> None:
        self.model = "deepseek-flash"
        self.usage = Usage()

    def model_dump(self, mode: str | None = None, **kwargs):
        return {"model": self.model, "choices": []}


class FakeClient:
    def __init__(self, result: TierBResult) -> None:
        self.result = result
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
        if hooks is not None:
            hooks.emit_completion_response(FakeResponse())
        return self.result, FakeResponse()


def test_tier_b_schema_structurally_forbids_locating_fields():
    with pytest.raises(ValidationError):
        TierBObservation(
            severity="high", cwe="CWE-89", title="t", reason="r",
            line=3,
        )
    with pytest.raises(ValidationError):
        TierBObservation(
            severity="high", cwe="CWE-89", title="t", reason="r",
            evidence_ids=["EV-0001"],
        )


def test_tier_b_prompt_contains_source_but_no_evidence():
    prompt = build_tier_b_prompt("samples/A.java", SOURCE)
    assert "samples/A.java" in prompt
    assert "return a / b;" in prompt
    assert "EV-" not in prompt
    assert "证据 ID" in prompt  # the contract explicitly says no evidence is given
    assert "tier_b" not in prompt.lower() or "TierBResult" in prompt
    assert "TierBResult" in prompt
    assert "禁止定位" in prompt


def test_tier_b_prompt_truncates_long_source_explicitly():
    many_lines = "\n".join(f"line {i} " + "x" * 20 for i in range(1, 20))
    prompt = build_tier_b_prompt("Long.java", many_lines, max_chars=120)
    assert "只展示前" in prompt
    assert "不要对未展示部分臆测" in prompt


def test_tier_b_call_is_independent_and_records_usage():
    client = FakeClient(TIER_B)
    out = review_tier_b_with_attempts(
        "samples/A.java", SOURCE, client=client,
        model="deepseek-flash", snapshot_date="2026-12-15",
    )
    assert out.result == TIER_B
    call = client.calls[0]
    assert call["response_model"] is TierBResult
    assert call["temperature"] == 0
    assert call["max_retries"] == 1
    system, user = call["messages"]
    assert "TierBResult" in system["content"]
    assert "EV-" not in user["content"]
    assert "samples/A.java" in user["content"]
    attempt = out.attempts[0]
    assert attempt.stage == "tier_b"
    assert attempt.usage == {
        "prompt_tokens": 120,
        "completion_tokens": 30,
        "total_tokens": 150,
    }
    assert attempt.elapsed_ms is not None


def test_run_tier_b_writes_separate_artifacts(tmp_path):
    source = tmp_path / "A.java"
    source.write_text(SOURCE, encoding="utf-8")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "meta.json").write_text(json.dumps({
        "run_id": "run-1",
        "file": "A.java",
        "source_path": str(source),
    }), encoding="utf-8")
    client = FakeClient(TIER_B)

    result = run_tier_b(run_dir, client=client, model="deepseek-flash")

    assert result.result == TIER_B
    payload = json.loads((run_dir / "tier_b.json").read_text(encoding="utf-8"))
    assert payload["status"] == "completed"
    assert payload["observation_count"] == 1
    assert payload["observations"][0]["cwe"] == "CWE-369"
    assert "line" not in payload["observations"][0]
    assert payload["token_usage"] == {
        "prompt_tokens": 120,
        "completion_tokens": 30,
        "total_tokens": 150,
    }
    meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta["tier_b"]["status"] == "completed"
    assert (run_dir / "tier_b_prompt.txt").is_file()
    assert (run_dir / "tier_b_response.json").is_file()

"""Offline tests for prompt construction and build_context."""

from __future__ import annotations

import re

from app.evidence import Evidence, build_context
from app.prompt import build_b2_prompt, build_prompt, number_source
from app.schemas import Finding, ReviewResult, Verdict


SOURCE = "\n".join([
    "public class A {",
    "    void f() {",
    '        String password = "admin123";',
    "    }",
    "}",
])


def evidence() -> Evidence:
    return Evidence(
        id="EV-0001",
        rule_id="java-hardcoded-secret",
        severity="ERROR",
        file="samples/A.java",
        start_line=3,
        end_line=3,
        snippet='        String password = "admin123";',
        message="Hard-coded password",
        fingerprint="0" * 16,
    )


def context():
    return build_context("samples/A.java", SOURCE, [evidence()])


def test_build_context_keeps_full_source_and_line_count():
    ctx = context()
    assert ctx.file == "samples/A.java"
    assert ctx.source == SOURCE
    assert ctx.total_lines == 5
    assert [e.id for e in ctx.evidences] == ["EV-0001"]


def test_number_source_prefixes_each_line():
    numbered = number_source("alpha\nbeta")
    assert numbered == "1 | alpha\n2 | beta"
    assert number_source("a\nb\nc") == "1 | a\n2 | b\n3 | c"


def test_build_prompt_contains_numbered_source_and_evidence_contract():
    prompt = build_prompt(context())

    assert "samples/A.java" in prompt
    assert re.search(r"(?m)^\s*3\s*\|\s*String password = \"admin123\";\s*$", prompt)
    assert "EV-0001" in prompt
    assert "java-hardcoded-secret" in prompt
    assert "Hard-coded password" in prompt
    assert "3-3" in prompt
    assert "confirmed" in prompt
    assert "dismissed" in prompt
    assert "ReviewResult" in prompt
    assert "±2 行" in prompt
    assert "不要输出 `tier`" in prompt
    assert "quote" in prompt


def test_build_prompt_includes_feedback_and_previous_result():
    previous = ReviewResult(
        summary="上一轮总结",
        verdicts=[Verdict(evidence_id="EV-0001", verdict="confirmed", reason="命中")],
        findings=[Finding(
            evidence_ids=["EV-0001"], severity="high", line=3,
            quote="fabricated", title="标题", reason="原因", suggestion="建议")],
    )
    prompt = build_prompt(
        context(),
        feedback="C4: findings[0] 的 quote 不是所引证据源码片段的子串",
        previous=previous,
    )

    assert "修正要求" in prompt
    assert "C4: findings[0]" in prompt
    assert "上一轮输出" in prompt
    assert "上一轮总结" in prompt
    assert "fabricated" in prompt


def test_long_file_prompt_uses_evidence_windows_but_keeps_full_source():
    lines = [f"line {i}" for i in range(1, 301)]
    source = "\n".join(lines)
    ev = Evidence(
        id="EV-0001",
        rule_id="rule-x",
        severity="ERROR",
        file="samples/Long.java",
        start_line=150,
        end_line=150,
        snippet="line 150",
        message="m",
        fingerprint="0" * 16,
    )
    ctx = build_context(
        "samples/Long.java", source, [ev],
        window_radius=30, window_threshold=200)

    assert ctx.source == source
    assert ctx.total_lines == 300
    assert ctx.prompt_windows == ((120, tuple(lines[119:180])),)

    prompt = build_prompt(ctx)
    assert re.search(r"(?m)^\s*120\s*\|\s*line 120\s*$", prompt)
    assert re.search(r"(?m)^\s*180\s*\|\s*line 180\s*$", prompt)
    assert "省略第 1–119 行" in prompt
    assert "省略第 181–300 行" in prompt
    assert "校验仍针对完整文件" in prompt


def test_short_file_keeps_full_prompt_source():
    ctx = build_context("samples/A.java", SOURCE, [evidence()])
    assert ctx.prompt_windows == ()
    assert build_prompt(ctx).count("public class A") >= 1


def test_b2_prompt_truncates_over_budget_and_marks_it():
    source = "\n".join(f"line {i}" for i in range(1, 80))
    prompt = build_b2_prompt("X.java", source, max_chars=40)
    assert "只展示前" in prompt
    assert "不要对未展示部分臆测" in prompt

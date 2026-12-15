"""Semantic validation of an LLM review result against static evidence.

Checks (docs/需求规格说明书 FR-05):
- C1: every finding's cited evidence exists and has a ``confirmed`` verdict;
      every evidence item needs exactly one verdict.
- C2: finding.line is within the file's line range; otherwise drop it.
- C3: finding.line is within 2 lines of a cited evidence start; otherwise
      rewrite it to that evidence start line and count a raw hallucination.
- C4: quote (whitespace removed) is a substring of a cited evidence snippet;
      otherwise drop it and request one semantic retry.

The validator returns the *final* result after applying drops/rewrites.  When
``needs_retry`` is true the caller should discard this result and retry once
with ``retry_feedback``; if no retry remains, this result is the final output.
"""

from __future__ import annotations

import re
from typing import Sequence

from .evidence import Evidence
from .schemas import (
    CheckFailure,
    FindingReport,
    RawHallucinationStats,
    ReviewResult,
    ValidatedFinding,
    ValidatedReviewResult,
    ValidationReport,
    Verdict,
)

_WS_RE = re.compile(r"\s+")


def normalize_quote(text: str) -> str:
    """Remove all whitespace so multi-line/indented quotes match snippets."""
    return _WS_RE.sub("", text)


def _feedback(parts: list[str]) -> str | None:
    if not parts:
        return None
    return "请修正以下问题后重新输出完整的 ReviewResult：\n" + "\n".join(parts)


def validate_review(
    result: ReviewResult,
    evidences: Sequence[Evidence],
    total_lines: int,
    *,
    require_verdicts: bool = True,
    c3c4_enabled: bool = True,
) -> tuple[ValidatedReviewResult, ValidationReport]:
    """Validate a result against the evidence pool.

    ``require_verdicts=False`` is the "去 verdicts" ablation: findings may cite
    any existing evidence and C1 only checks existence.  ``c3c4_enabled=False``
    is the "去 C3/C4" ablation: line and quote are no longer checked/rewritten.
    """
    evidence_by_id = {ev.id: ev for ev in evidences}
    missing: list[str] = []
    unknown: list[str] = []
    duplicates: list[str] = []
    valid_verdicts: dict[str, Verdict] = {}

    if require_verdicts:
        for verdict in result.verdicts:
            eid = verdict.evidence_id
            if eid not in evidence_by_id:
                unknown.append(eid)
                continue
            if eid in valid_verdicts:
                duplicates.append(eid)
                continue
            valid_verdicts[eid] = verdict

        for ev in evidences:
            if ev.id not in valid_verdicts:
                missing.append(ev.id)

    confirmed_ids = {
        eid for eid, verdict in valid_verdicts.items()
        if verdict.verdict == "confirmed"
    } if require_verdicts else set()

    feedback_parts: list[str] = []
    if missing:
        feedback_parts.append(
            "C1: 以下证据缺少 verdict 表态：" + "、".join(missing)
            + "。每条证据都必须给出 confirmed 或 dismissed 及 reason。"
        )
    if unknown:
        feedback_parts.append(
            "C1: verdicts 引用了证据池中不存在的 evidence_id："
            + "、".join(unknown) + "。只能引用给定证据。"
        )
    if duplicates:
        feedback_parts.append(
            "C1: 以下 evidence_id 出现重复 verdict：" + "、".join(duplicates)
            + "。每条证据只能给一条 verdict。"
        )

    kept_findings: list[ValidatedFinding] = []
    finding_reports: list[FindingReport] = []
    dropped: list[int] = []
    rewritten: list[int] = []
    finding_failed = 0
    needs_retry = bool(missing or unknown or duplicates)

    for index, finding in enumerate(result.findings):
        failures: list[CheckFailure] = []

        # C1 — existence and confirmed verdict for every cited evidence.
        c1_details: list[str] = []
        for eid in finding.evidence_ids:
            if eid not in evidence_by_id:
                c1_details.append(f"不存在的 evidence_id {eid}")
            elif not require_verdicts:
                continue
            elif eid not in valid_verdicts:
                c1_details.append(f"缺少 verdict，无法确认 {eid}")
            elif eid not in confirmed_ids:
                c1_details.append(f"verdict 为 dismissed：{eid}")
        c1_failed = bool(c1_details)
        if c1_failed:
            c1_rule = (
                "finding 只能引用已 confirmed 的证据。"
                if require_verdicts
                else "finding 只能引用给定证据池中的 evidence_id。"
            )
            c1_hint = (
                "请只引用 verdict 为 confirmed 的证据，或删除该 finding。"
                if require_verdicts
                else "请只引用给定证据池中存在的 evidence_id，或删除该 finding。"
            )
            failures.append(CheckFailure(
                check="C1",
                detail="；".join(c1_details) + "。" + c1_rule,
            ))
            feedback_parts.append(
                f"C1: findings[{index}] 引用了不存在的或未确认的证据（"
                + "；".join(c1_details)
                + "）；" + c1_hint
            )

        # C2 — line must be inside the file range.
        c2_failed = finding.line < 1 or finding.line > total_lines
        if c2_failed:
            failures.append(CheckFailure(
                check="C2",
                detail=f"line={finding.line} 超出文件行数范围 1..{total_lines}，直接剔除。",
            ))

        cited_evidences = [
            evidence_by_id[eid] for eid in finding.evidence_ids
            if eid in evidence_by_id
        ]

        # C3 — line within 2 lines of a cited evidence start.
        c3_failed = False
        rewritten_line = finding.line
        if c3c4_enabled and cited_evidences:
            if not any(abs(finding.line - ev.start_line) <= 2 for ev in cited_evidences):
                c3_failed = True
                chosen = min(
                    cited_evidences,
                    key=lambda ev: abs(finding.line - ev.start_line),
                )
                rewritten_line = chosen.start_line
                starts = "、".join(str(ev.start_line) for ev in cited_evidences)
                failures.append(CheckFailure(
                    check="C3",
                    detail=(
                        f"line={finding.line} 与所引证据起始行（{starts}）相差超过 2；"
                        f"已改写为最接近的证据起始行 {rewritten_line}。"
                    ),
                ))

        # C4 — quote must be a whitespace-insensitive substring of a cited snippet.
        c4_failed = False
        if c3c4_enabled:
            quote_norm = normalize_quote(finding.quote)
            c4_failed = not quote_norm or not any(
                quote_norm in normalize_quote(ev.snippet) for ev in cited_evidences
            )
            if c4_failed:
                failures.append(CheckFailure(
                    check="C4",
                    detail="quote 为空或不是所引证据源码片段的子串（去掉空白后比较）。",
                ))

        if failures:
            finding_failed += 1

        # C1/C4 are retryable when the finding is not already dropped by C2.
        if not c2_failed and (c1_failed or c4_failed):
            needs_retry = True
            if c4_failed:
                feedback_parts.append(
                    f"C4: findings[{index}] 的 quote 不是所引证据源码片段的子串"
                    "（比较时忽略全部空白）；请从证据片段中逐字摘录，或删除该 finding。"
                )

        if c2_failed:
            action = "dropped"
            final_line: int | None = None
        elif c1_failed or c4_failed:
            # Final fallback after any retry is exhausted.
            action = "dropped"
            final_line = None
        elif c3_failed:
            action = "rewritten"
            final_line = rewritten_line
            kept_findings.append(ValidatedFinding(
                **finding.model_dump(exclude={"line"}),
                line=final_line,
            ))
            rewritten.append(index)
        else:
            action = "kept"
            final_line = finding.line
            kept_findings.append(ValidatedFinding(**finding.model_dump()))

        if action == "dropped":
            dropped.append(index)

        finding_reports.append(FindingReport(
            index=index,
            evidence_ids=list(finding.evidence_ids),
            original_line=finding.line,
            final_line=final_line,
            failures=failures,
            action=action,
        ))

    # Final verdicts are ordered by the evidence pool (deterministic), keeping
    # only valid entries; unknown/duplicate entries were filtered above.
    final_verdicts = [
        valid_verdicts[ev.id] for ev in evidences if ev.id in valid_verdicts
    ]

    if require_verdicts:
        verdict_total = len(result.verdicts) + len(missing)
        verdict_failed = len(unknown) + len(duplicates) + len(missing)
    else:
        verdict_total = 0
        verdict_failed = 0
    finding_total = len(result.findings)
    total_conclusions = finding_total + verdict_total
    failed_conclusions = finding_failed + verdict_failed
    rate = failed_conclusions / total_conclusions if total_conclusions else 0.0

    complete = not (missing or dropped or unknown or duplicates)

    validated = ValidatedReviewResult(
        summary=result.summary,
        verdicts=final_verdicts,
        findings=kept_findings,
    )
    report = ValidationReport(
        complete=complete,
        needs_retry=needs_retry,
        retry_feedback=_feedback(feedback_parts) if needs_retry else None,
        missing_verdict_ids=missing,
        unknown_verdict_ids=unknown,
        duplicate_verdict_ids=duplicates,
        finding_reports=finding_reports,
        dropped_finding_indices=dropped,
        rewritten_finding_indices=rewritten,
        unreviewed_evidence_ids=missing,
        raw_hallucination=RawHallucinationStats(
            finding_total=finding_total,
            finding_failed=finding_failed,
            verdict_total=verdict_total,
            verdict_failed=verdict_failed,
            total_conclusions=total_conclusions,
            failed_conclusions=failed_conclusions,
            rate=rate,
        ),
    )
    return validated, report

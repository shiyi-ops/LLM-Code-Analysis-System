"""Prompt assembly for the evidence-grounded review (FR-05/FR-06)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Sequence

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from . import config
from .evidence import Context
from .schemas import ReviewResult, ReviewResultNoVerdicts

_PROMPT_DIR = Path(__file__).resolve().parent / "prompts"
_ENV = Environment(
    loader=FileSystemLoader(_PROMPT_DIR),
    autoescape=False,
    trim_blocks=True,
    lstrip_blocks=True,
    undefined=StrictUndefined,
)

TIER_B_PROMPT_VERSION = "tier-b-v1"
B2_PROMPT_VERSION = "b2-v1"
DEFAULT_TIER_B_MAX_CHARS = 24000


def number_source(file_code: str) -> str:
    """Prefix every source line with its 1-based line number."""
    lines = file_code.splitlines()
    width = max(1, len(str(len(lines))))
    return "\n".join(f"{n:>{width}} | {line}" for n, line in enumerate(lines, 1))


def number_windows(
    windows: Sequence[tuple[int, Sequence[str]]],
    total_lines: int,
) -> str:
    """Number kept source windows, keeping original line numbers.

    Omitted gaps are rendered as one marker line so the model can see that
    parts of the file were left out without shifting any line number.
    """
    width = max(1, len(str(max(1, total_lines))))
    rendered: list[str] = []
    expected = 1
    for start, lines in windows:
        if start > expected:
            gap = start - expected
            if gap == 1:
                rendered.append(f"... 省略第 {expected} 行（共 1 行）")
            else:
                rendered.append(
                    f"... 省略第 {expected}–{start - 1} 行（共 {gap} 行）")
        for offset, line in enumerate(lines):
            rendered.append(f"{start + offset:>{width}} | {line}")
        expected = start + len(lines)
    if expected <= total_lines:
        gap = total_lines - expected + 1
        if gap == 1:
            rendered.append(f"... 省略第 {expected} 行（共 1 行）")
        else:
            rendered.append(
                f"... 省略第 {expected}–{total_lines} 行（共 {gap} 行）")
    return "\n".join(rendered)


def build_prompt(
    context: Context,
    feedback: str | None = None,
    previous: ReviewResult | ReviewResultNoVerdicts | None = None,
    *,
    verdicts_enabled: bool = True,
) -> str:
    """Render the user prompt from the context (windowed if FR-04 applies).

    ``verdicts_enabled=False`` selects the "去 verdicts" ablation contract:
    findings still cite evidence but the model no longer rules on every item.
    """
    template = _ENV.get_template("review.j2")
    previous_json = None
    if previous is not None:
        previous_json = json.dumps(
            previous.model_dump(), ensure_ascii=False, indent=2)
    windowed = bool(context.prompt_windows)
    if windowed:
        numbered_source = number_windows(
            context.prompt_windows, context.total_lines)
        shown_lines = sum(
            len(lines) for _, lines in context.prompt_windows)
    else:
        numbered_source = number_source(context.source)
        shown_lines = context.total_lines
    return template.render(
        file_name=context.file,
        total_lines=context.total_lines,
        numbered_source=numbered_source,
        windowed=windowed,
        shown_lines=shown_lines,
        evidences=[ev.to_dict() for ev in context.evidences],
        feedback=feedback,
        previous_json=previous_json,
        verdicts_enabled=verdicts_enabled,
    )


def _resolve_char_limit(
    max_chars: int | None,
    *env_names: str,
    default: int = DEFAULT_TIER_B_MAX_CHARS,
) -> int:
    if max_chars is not None:
        return int(max_chars)
    for name in env_names:
        raw = config.get(name)
        if raw is not None:
            try:
                return int(raw)
            except (TypeError, ValueError):
                continue
    return default


def _truncate_lines(
    lines: list[str],
    limit: int,
) -> tuple[list[str], bool]:
    if limit <= 0:
        return lines, False
    kept: list[str] = []
    size = 0
    for line in lines:
        if size + len(line) + 1 > limit:
            break
        kept.append(line)
        size += len(line) + 1
    if len(kept) < len(lines):
        return kept, True
    return lines, False


def build_tier_b_prompt(
    file_name: str,
    file_code: str,
    *,
    max_chars: int | None = None,
) -> str:
    """Render the Tier B prompt: source only, no evidence and no evidence IDs."""
    lines = file_code.splitlines()
    total_lines = len(lines)
    limit = _resolve_char_limit(max_chars, "TIER_B_MAX_CHARS")
    shown, truncated = _truncate_lines(lines, limit)

    template = _ENV.get_template("tier_b.j2")
    return template.render(
        file_name=file_name,
        total_lines=total_lines,
        shown_lines=len(shown),
        truncated=truncated,
        numbered_source=number_source("\n".join(shown)),
    )


def build_b2_prompt(
    file_name: str,
    file_code: str,
    *,
    max_chars: int | None = None,
) -> str:
    """Render the B2 baseline prompt: source only, no static-analysis evidence."""
    template = _ENV.get_template("b2.j2")
    lines = file_code.splitlines()
    limit = _resolve_char_limit(max_chars, "B2_MAX_CHARS", "TIER_B_MAX_CHARS")
    shown, truncated = _truncate_lines(lines, limit)
    return template.render(
        file_name=file_name,
        total_lines=len(lines),
        shown_lines=len(shown),
        truncated=truncated,
        numbered_source=number_source("\n".join(shown)),
    )


__all__ = [
    "B2_PROMPT_VERSION",
    "DEFAULT_TIER_B_MAX_CHARS",
    "TIER_B_PROMPT_VERSION",
    "build_b2_prompt",
    "build_prompt",
    "build_tier_b_prompt",
    "number_windows",
    "number_source",
]

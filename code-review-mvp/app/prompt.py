"""Prompt assembly for the evidence-grounded review (FR-05/FR-06)."""

from __future__ import annotations

import json
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from .evidence import Context
from .schemas import ReviewResult

_PROMPT_DIR = Path(__file__).resolve().parent / "prompts"
_ENV = Environment(
    loader=FileSystemLoader(_PROMPT_DIR),
    autoescape=False,
    trim_blocks=True,
    lstrip_blocks=True,
    undefined=StrictUndefined,
)


def number_source(file_code: str) -> str:
    """Prefix every source line with its 1-based line number."""
    lines = file_code.splitlines()
    width = max(1, len(str(len(lines))))
    return "\n".join(f"{n:>{width}} | {line}" for n, line in enumerate(lines, 1))


def build_prompt(
    context: Context,
    feedback: str | None = None,
    previous: ReviewResult | None = None,
) -> str:
    """Render the user prompt from a full-file context and optional feedback."""
    template = _ENV.get_template("review.j2")
    previous_json = None
    if previous is not None:
        previous_json = json.dumps(
            previous.model_dump(), ensure_ascii=False, indent=2)
    return template.render(
        file_name=context.file,
        total_lines=context.total_lines,
        numbered_source=number_source(context.source),
        evidences=[ev.to_dict() for ev in context.evidences],
        feedback=feedback,
        previous_json=previous_json,
    )


__all__ = ["build_prompt", "number_source"]

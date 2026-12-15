"""B2 baseline (source only, no evidence) and its three hallucination rules.

B2 is the "pure LLM" baseline.  It sees only the source file and uses the
``B2Result`` schema (summary + findings with line / quote / CWE), with no
evidence IDs and no verdicts.  Because there is no evidence pool, a finding is
checked by three deterministic, non-evidence rules:

R1  line out of range, or the quote is not present at the reported line;
R2  the quote cannot be located anywhere in the file;
R3  a backticked code identifier in ``title`` / ``reason`` does not exist in
    the source (a deliberately conservative, deterministic proxy for "the
    text states a fact absent from the code"; natural-language claims without
    backticked identifiers are not judged).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import llm as llm_module
from .llm import AttemptRecord, LLMError, resolve_model
from .prompt import B2_PROMPT_VERSION, build_b2_prompt
from .schemas import B2Result
from .validator import normalize_quote


class B2Error(RuntimeError):
    """B2 failed; this sample can be retried or reported as an error row."""

    def __init__(self, message: str, attempts: list[AttemptRecord] | None = None):
        super().__init__(message)
        self.attempts = attempts or []


@dataclass
class B2FindingCheck:
    index: int
    passed: bool
    failures: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "passed": self.passed,
            "failures": list(self.failures),
        }


@dataclass
class B2RunResult:
    run_id: str
    run_dir: Path
    file: str
    result: B2Result
    attempts: list[AttemptRecord]
    requested_model: str
    response_models: list[str]
    snapshot_date: str
    elapsed_ms: int
    checks: list[B2FindingCheck]
    prompt_version: str = B2_PROMPT_VERSION


_IDENT_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_BACKTICK_RE = re.compile(r"`([^`]+)`")
_JAVA_WORDS = {
    "abstract", "assert", "boolean", "break", "byte", "case", "catch", "char",
    "class", "const", "continue", "default", "do", "double", "else", "enum",
    "extends", "final", "finally", "float", "for", "goto", "if", "implements",
    "import", "instanceof", "int", "interface", "long", "native", "new",
    "package", "private", "protected", "public", "return", "short", "static",
    "strictfp", "super", "switch", "synchronized", "this", "throw", "throws",
    "transient", "try", "void", "volatile", "while", "true", "false", "null",
    "var", "record", "sealed", "permits", "yield", "cwe",
}


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _new_run_dir(runs_root: Path) -> tuple[str, Path]:
    runs_root.mkdir(parents=True, exist_ok=True)
    base = datetime.now().strftime("%Y%m%d-%H%M%S")
    suffix = 0
    while True:
        candidate = base if suffix == 0 else f"{base}-{suffix}"
        run_dir = runs_root / candidate
        try:
            run_dir.mkdir(parents=False, exist_ok=False)
            return candidate, run_dir
        except FileExistsError:
            suffix += 1


def _contains_identifier(source: str, identifier: str) -> bool:
    pattern = r"(?<![A-Za-z0-9_$])" + re.escape(identifier) + r"(?![A-Za-z0-9_$])"
    return re.search(pattern, source) is not None


def _backticked_identifiers(text: str) -> list[str]:
    identifiers: list[str] = []
    for chunk in _BACKTICK_RE.findall(text):
        cleaned = chunk.strip()
        if re.fullmatch(r"(?i)CWE-\d+", cleaned):
            continue
        for token in _IDENT_RE.findall(cleaned):
            if len(token) < 3 or token.lower() in _JAVA_WORDS:
                continue
            if token.isupper() and "_" not in token:
                # Acronyms such as SQL / MD5 / HTTP are prose, not code locators.
                continue
            if token not in identifiers:
                identifiers.append(token)
    return identifiers


def _quote_on_line(finding_line: int, quote: str, lines: list[str]) -> bool:
    if finding_line < 1 or finding_line > len(lines):
        return False
    quote_norm = normalize_quote(quote)
    if not quote_norm:
        return False
    span = max(1, len(quote.splitlines()))
    window = "\n".join(lines[finding_line - 1:min(len(lines), finding_line - 1 + span)])
    return quote_norm in normalize_quote(window)


def check_b2_findings(result: B2Result, file_code: str) -> list[B2FindingCheck]:
    """Apply the three B2 rules to each finding (order preserved)."""

    lines = file_code.splitlines()
    full_norm = normalize_quote(file_code)
    checks: list[B2FindingCheck] = []
    for index, finding in enumerate(result.findings):
        failures: list[str] = []
        quote_norm = normalize_quote(finding.quote)

        if finding.line < 1 or finding.line > len(lines):
            failures.append(
                f"R1: line={finding.line} 超出文件行数范围 1..{len(lines)}")
        elif not _quote_on_line(finding.line, finding.quote, lines):
            failures.append(
                f"R1: 第 {finding.line} 行附近找不到 quote")

        if not quote_norm or quote_norm not in full_norm:
            failures.append("R2: quote 为空或无法在文件中定位")

        text = "\n".join((finding.title, finding.reason))
        missing = [
            token for token in _backticked_identifiers(text)
            if not _contains_identifier(file_code, token)
        ]
        if missing:
            failures.append(
                "R3: 正文中的代码标识符不在源码中：" + "、".join(missing))

        checks.append(B2FindingCheck(
            index=index, passed=not failures, failures=failures))
    return checks


def _response_models(attempts: list[AttemptRecord]) -> list[str]:
    models: list[str] = []
    for attempt in attempts:
        model = getattr(attempt, "response_model", None)
        if model and model not in models:
            models.append(str(model))
    return models


def run_b2(
    target: str | Path,
    *,
    runs_root: str | Path | None = None,
    llm: Any | None = None,
    model: str | None = None,
    client: Any | None = None,
    snapshot_date: str | None = None,
) -> B2RunResult:
    """Run the B2 baseline on one source file and write its artifacts."""
    root = Path(__file__).resolve().parents[1]
    target_path = Path(target)
    if not target_path.is_absolute():
        target_path = root / target_path
    target_path = target_path.resolve()
    if not target_path.is_file():
        raise B2Error(f"target file does not exist: {target_path}")
    try:
        file_code = target_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise B2Error(f"source is not UTF-8: {target_path}") from exc

    runs_base = (
        Path(runs_root) if runs_root is not None
        else root / "data" / "b2_runs"
    )
    run_id, run_dir = _new_run_dir(runs_base)
    file_name = target_path.as_posix()

    prompt = build_b2_prompt(file_name, file_code)
    (run_dir / "b2_prompt.txt").write_text(prompt, encoding="utf-8")

    try:
        if llm is not None:
            response = llm.review_b2_with_attempts(file_name, file_code)
        else:
            response = llm_module.review_b2_with_attempts(
                file_name,
                file_code,
                model=model,
                client=client,
                snapshot_date=snapshot_date,
            )
    except LLMError as exc:
        error_payload = {
            "status": "error",
            "error": str(exc),
            "requested_model": resolve_model(model) if llm is None else (model or ""),
            "attempts": [item.to_dict() for item in exc.attempts],
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }
        _write_json(run_dir / "b2_response.json", error_payload)
        _write_json(run_dir / "b2.json", {
            "run_id": run_id,
            "status": "failed",
            "error": str(exc),
            "file": file_name,
        })
        raise B2Error(f"B2 调用失败：{exc}", exc.attempts) from exc

    attempts = list(response.attempts)
    checks = check_b2_findings(response.result, file_code)
    failed = sum(1 for check in checks if not check.passed)
    generated_at = datetime.now(timezone.utc).isoformat()
    _write_json(
        run_dir / "b2_response.json",
        {
            "status": "completed",
            "requested_model": response.requested_model,
            "snapshot_date": response.snapshot_date,
            "elapsed_ms": response.elapsed_ms,
            "attempts": [item.to_dict() for item in attempts],
            "generated_at": generated_at,
        },
    )
    payload = {
        "run_id": run_id,
        "status": "completed",
        "file": file_name,
        "summary": response.result.summary,
        "findings": [item.model_dump() for item in response.result.findings],
        "finding_count": len(response.result.findings),
        "hallucination_checks": [check.to_dict() for check in checks],
        "hallucination_failed": failed,
        "raw_hallucination_rate": (
            failed / len(checks) if checks else None
        ),
        "requested_model": response.requested_model,
        "response_models": _response_models(attempts),
        "snapshot_date": response.snapshot_date,
        "prompt_version": B2_PROMPT_VERSION,
        "elapsed_ms": response.elapsed_ms,
        "generated_at": generated_at,
    }
    _write_json(run_dir / "b2.json", payload)
    return B2RunResult(
        run_id=run_id,
        run_dir=run_dir,
        file=file_name,
        result=response.result,
        attempts=attempts,
        requested_model=response.requested_model,
        response_models=_response_models(attempts),
        snapshot_date=response.snapshot_date,
        elapsed_ms=response.elapsed_ms,
        checks=checks,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.b2",
        description="B2 baseline: source only, no evidence, three hallucination rules.",
    )
    parser.add_argument("target", help="Java file to review")
    parser.add_argument("--model", default=None, help="requested model id")
    parser.add_argument("--runs-root", default=None, help="artifact directory")
    args = parser.parse_args(argv)
    try:
        run = run_b2(args.target, model=args.model, runs_root=args.runs_root)
    except B2Error as exc:
        print(f"B2 failed: {exc}", file=sys.stderr)
        return 1
    failed = sum(1 for check in run.checks if not check.passed)
    print(f"run: {run.run_dir}")
    print(f"file: {run.file}")
    print(f"model: {run.requested_model}")
    print(f"findings: {len(run.result.findings)}  failed_rules: {failed}")
    print(f"result: {run.run_dir / 'b2.json'}")
    return 0


__all__ = [
    "B2Error",
    "B2FindingCheck",
    "B2RunResult",
    "B2_PROMPT_VERSION",
    "check_b2_findings",
    "main",
    "run_b2",
]


if __name__ == "__main__":
    raise SystemExit(main())

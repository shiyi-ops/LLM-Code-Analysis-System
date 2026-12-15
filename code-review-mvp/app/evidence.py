"""Evidence model and normalisation (FR-03 / FR-04 / NFR-03).

Semgrep findings in, canonical ``Evidence`` out.  The contract with the rest of
the system is deliberately small:

* every item carries an ``EV-`` id, unique **within one review** and stable
  across runs of the same scan (NFR-03: same semgrep version + same rule commit
  must produce a byte-identical list),
* ``fingerprint`` identifies the *warning* (rule + location + code), not the
  run, so it survives re-ordering and can be used to de-duplicate,
* ``snippet`` is the exact source slice ``[start_line, end_line]``.  The C4
  validator compares a model quote against *this* string, never against the
  model's own idea of the code.

Nothing here talks to the network or to the DB; the module is pure so the MVP
can be tested offline and the exact same list can be re-derived from stored
findings.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping, Sequence

from . import config
from .scanner import Finding, project_root

ID_PREFIX = "EV-"
FINGERPRINT_HEX = 16
_FINGERPRINT_SEP = "\x1f"
DEFAULT_WINDOW_RADIUS = 30
DEFAULT_WINDOW_THRESHOLD_LINES = 200


class EvidenceError(RuntimeError):
    """Raised when a finding cannot be turned into evidence (bad source range)."""


def _relative(path: str, root: Path) -> str:
    """Return ``path`` relative to ``root`` in POSIX form, when it lives there."""
    candidate = Path(path)
    if not candidate.is_absolute():
        return candidate.as_posix()
    try:
        return candidate.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return candidate.as_posix()


def read_source(path: Path) -> list[str]:
    """Read a source file as a list of lines without line terminators."""
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:  # pragma: no cover - sample files are ASCII
        raise EvidenceError(f"source is not UTF-8: {path} ({exc})") from exc
    return text.splitlines()


def extract_snippet(lines: Sequence[str], start_line: int, end_line: int) -> str:
    """Return the source slice ``[start_line, end_line]`` (1-based, inclusive)."""
    if start_line < 1 or end_line < start_line:
        raise EvidenceError(f"bad line range: {start_line}..{end_line}")
    if end_line > len(lines):
        raise EvidenceError(
            f"line range {start_line}..{end_line} exceeds file length {len(lines)}")
    return "\n".join(lines[start_line - 1:end_line])


def fingerprint_of(rule_id: str, file: str, start_line: int, end_line: int,
                   snippet: str) -> str:
    """Stable identifier for one warning.

    Whitespace is collapsed before hashing so that reformatting a file does not
    invent new evidence, while an actual code change still does.
    """
    payload = _FINGERPRINT_SEP.join((
        rule_id,
        file,
        str(start_line),
        str(end_line),
        " ".join(snippet.split()),
    ))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:FINGERPRINT_HEX]


@dataclass(frozen=True)
class Context:
    """Review context.

    ``source`` always keeps the complete file (for audits).  ``prompt_windows``
    is the FR-04 prompt view: an optional tuple of ``(start_line, lines)``
    slices around evidence; empty means the prompt shows the full source.
    """

    file: str
    source: str
    total_lines: int
    evidences: tuple[Evidence, ...]
    prompt_windows: tuple[tuple[int, tuple[str, ...]], ...] = ()


@dataclass(frozen=True)
class Evidence:
    """One normalised static-analysis warning, citable as ``EV-xxxx``."""

    id: str
    rule_id: str
    severity: str
    file: str
    start_line: int
    end_line: int
    snippet: str
    message: str
    fingerprint: str
    cwe: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "rule_id": self.rule_id,
            "severity": self.severity,
            "file": self.file,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "snippet": self.snippet,
            "message": self.message,
            "fingerprint": self.fingerprint,
            "cwe": self.cwe,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> "Evidence":
        try:
            return cls(
                id=str(data["id"]),
                rule_id=str(data["rule_id"]),
                severity=str(data["severity"]),
                file=str(data["file"]),
                start_line=int(data["start_line"]),  # type: ignore[arg-type]
                end_line=int(data["end_line"]),      # type: ignore[arg-type]
                snippet=str(data["snippet"]),
                message=str(data["message"]),
                fingerprint=str(data["fingerprint"]),
                cwe=(str(data["cwe"]) if data.get("cwe") not in (None, "") else None),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise EvidenceError(f"malformed evidence: {exc}") from exc


def build_evidence(findings: Iterable[Finding], root: Path | None = None,
                   sources: dict[str, list[str]] | None = None) -> list[Evidence]:
    """Normalise findings into a deterministic, de-duplicated evidence list.

    Ordering is ``(file, start_line, end_line, rule_id, message)``; EV ids are
    assigned afterwards, so the same scan always yields the same ids (NFR-03).
    Exact duplicates (same fingerprint) are collapsed: Semgrep occasionally
    reports one warning twice under overlapping rule sets.
    """
    base = Path(root) if root is not None else project_root()
    cache: dict[str, list[str]] = sources if sources is not None else {}

    prepared: list[tuple[str, Finding]] = []
    for finding in findings:
        prepared.append((_relative(finding.path, base), finding))
    prepared.sort(key=lambda item: (item[0], item[1].start_line,
                                    item[1].end_line, item[1].rule_id,
                                    item[1].message))

    evidence: list[Evidence] = []
    seen: set[str] = set()
    for rel, finding in prepared:
        if rel not in cache:
            cache[rel] = read_source(base / rel)
        snippet = extract_snippet(cache[rel], finding.start_line, finding.end_line)
        fp = fingerprint_of(finding.rule_id, rel, finding.start_line,
                            finding.end_line, snippet)
        if fp in seen:
            continue
        seen.add(fp)
        evidence.append(Evidence(
            id=f"{ID_PREFIX}{len(evidence) + 1:04d}",
            rule_id=finding.rule_id,
            severity=finding.severity,
            file=rel,
            start_line=finding.start_line,
            end_line=finding.end_line,
            snippet=snippet,
            message=finding.message,
            fingerprint=fp,
            cwe=finding.cwe,
        ))
    return evidence


def _int_config(name: str, default: int) -> int:
    raw = config.get(name, str(default))
    try:
        return int(str(raw))
    except (TypeError, ValueError):
        return default


def window_settings(
    radius: int | None = None,
    threshold: int | None = None,
) -> tuple[int, int]:
    """Return ``(radius, threshold)`` for FR-04 prompt windowing."""
    if radius is None:
        radius = _int_config("PROMPT_WINDOW_RADIUS", DEFAULT_WINDOW_RADIUS)
    if threshold is None:
        threshold = _int_config(
            "PROMPT_WINDOW_THRESHOLD_LINES", DEFAULT_WINDOW_THRESHOLD_LINES)
    return max(0, int(radius)), max(0, int(threshold))


def _prompt_windows(
    lines: Sequence[str],
    evidences: Iterable[Evidence],
    radius: int,
) -> tuple[tuple[int, tuple[str, ...]], ...]:
    total_lines = len(lines)
    spans: list[tuple[int, int]] = []
    for ev in evidences:
        start = max(1, ev.start_line - radius)
        end = min(total_lines, ev.end_line + radius)
        if start <= end:
            spans.append((start, end))
    if not spans:
        return ()
    spans.sort()
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    windows = tuple(
        (start, tuple(lines[start - 1:end]))
        for start, end in merged
    )
    if sum(len(part) for _, part in windows) >= total_lines:
        return ()
    return windows


def build_context(
    file: str,
    file_code: str,
    evidences: Iterable[Evidence],
    *,
    window_radius: int | None = None,
    window_threshold: int | None = None,
) -> Context:
    """Build the review context.

    Files longer than the threshold get a prompt view containing only the
    evidence windows (±radius, merged); shorter files keep the full source.
    ``Context.source`` and ``Context.total_lines`` always describe the complete
    file so validation still runs against the real file length.
    """
    lines = file_code.splitlines()
    evidence_tuple = tuple(evidences)
    radius, threshold = window_settings(window_radius, window_threshold)
    windows: tuple[tuple[int, tuple[str, ...]], ...] = ()
    if threshold > 0 and len(lines) > threshold and evidence_tuple:
        windows = _prompt_windows(lines, evidence_tuple, radius)
    return Context(
        file=file,
        source=file_code,
        total_lines=len(lines),
        evidences=evidence_tuple,
        prompt_windows=windows,
    )


def group_by_file(evidence: Iterable[Evidence]) -> dict[str, list[Evidence]]:
    """Group evidence by file, preserving the deterministic order."""
    grouped: dict[str, list[Evidence]] = {}
    for item in evidence:
        grouped.setdefault(item.file, []).append(item)
    return grouped


def to_json(evidence: Iterable[Evidence]) -> str:
    """Serialise evidence for ``data/`` snapshots and for the API."""
    import json

    return json.dumps([item.to_dict() for item in evidence],
                      ensure_ascii=False, indent=2)


__all__ = [
    "Context",
    "DEFAULT_WINDOW_RADIUS",
    "DEFAULT_WINDOW_THRESHOLD_LINES",
    "Evidence",
    "EvidenceError",
    "build_context",
    "build_evidence",
    "extract_snippet",
    "fingerprint_of",
    "group_by_file",
    "read_source",
    "to_json",
    "window_settings",
]

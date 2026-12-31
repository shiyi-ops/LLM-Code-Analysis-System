"""Unified-diff parsing, git diff plumbing and changed-line filtering.

This module is deliberately dependency-free.  It turns the subset of unified
diff that ``git diff`` emits (plain ``diff -u`` patches are accepted too) into
immutable :class:`DiffFile` records whose ``added_lines`` are new-side line
numbers.  Everything downstream -- evidence filtering, artifact output and
eventual PR inline comments -- uses new-side line numbers.

Change scope is intentionally narrow: only ``+`` lines count as reviewable.
Context lines that happen to sit inside a hunk (``-U3`` patches) must never be
treated as changed lines.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Literal

from . import config
from .scanner import Finding

Status = Literal["added", "modified", "renamed", "deleted", "copied", "binary"]

DEFAULT_DIFF_CONTEXT_LINES = 0
DIFF_MAX_BYTES = 10 * 1024 * 1024

_GIT_DIFF_PREFIX = "diff --git "
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_QUOTED_PAIR_RE = re.compile(
    r'^("(?:[^"\\]|\\.)*") ("(?:[^"\\]|\\.)*")$')


class DiffError(RuntimeError):
    """The diff could not be parsed or git could not produce one."""


@dataclass(frozen=True)
class Hunk:
    """One ``@@`` hunk, with new-side and old-side changed line numbers."""

    old_start: int
    old_count: int
    new_start: int
    new_count: int
    added_lines: frozenset[int] = field(default_factory=frozenset)
    new_lines: frozenset[int] = field(default_factory=frozenset)
    removed_lines: frozenset[int] = field(default_factory=frozenset)


@dataclass(frozen=True)
class DiffFile:
    """One file section of a diff.

    ``path`` is the new-side repo-relative POSIX path; for deleted files it is
    the old path (there is no new side).  ``added_lines`` is the single
    filtering input used by :func:`filter_findings`.
    """

    path: str
    old_path: str | None = None
    status: Status = "modified"
    is_binary: bool = False
    added_lines: frozenset[int] = field(default_factory=frozenset)
    removed_lines: frozenset[int] = field(default_factory=frozenset)
    hunks: tuple[Hunk, ...] = ()
    had_changes: bool = True

    @property
    def has_added_lines(self) -> bool:
        return bool(self.added_lines)


@dataclass(frozen=True)
class ParsedDiff:
    files: tuple[DiffFile, ...]
    base_sha: str | None = None
    head_sha: str | None = None
    raw_text: str = ""


def diff_context_default() -> int:
    """Line tolerance around changed lines (``DIFF_CONTEXT_LINES``, default 0)."""
    raw = config.get("DIFF_CONTEXT_LINES", str(DEFAULT_DIFF_CONTEXT_LINES))
    try:
        return max(0, int(str(raw)))
    except (TypeError, ValueError):
        return DEFAULT_DIFF_CONTEXT_LINES


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def _unquote_path(token: str) -> str:
    """Decode a C-style quoted git path (only the escapes git emits)."""
    if len(token) < 2 or not (token[0] == '"' and token[-1] == '"'):
        return token
    body = token[1:-1]
    out = bytearray()
    i = 0
    while i < len(body):
        ch = body[i]
        if ch != "\\":
            out.extend(ch.encode("utf-8"))
            i += 1
            continue
        if i + 1 >= len(body):
            out.extend(b"\\")
            break
        nxt = body[i + 1]
        octal = body[i + 1:i + 4]
        if len(octal) == 3 and all(c in "01234567" for c in octal):
            out.append(int(octal, 8) & 0xFF)
            i += 4
            continue
        escapes = {"n": b"\n", "t": b"\t", "r": b"\r", '"': b'"', "\\": b"\\"}
        out.extend(escapes.get(nxt, nxt.encode("utf-8")))
        i += 2
    return out.decode("utf-8", errors="replace")


def _strip_prefix(path: str, prefix: str) -> str:
    if path.startswith(prefix):
        return path[len(prefix):]
    return path


def _clean_path(raw: str) -> str | None:
    """Normalise one diff path token to a repo-relative POSIX path."""
    token = raw.strip()
    if not token:
        return None
    quoted = token.startswith('"')
    if quoted:
        token = _unquote_path(token)
    if token == "/dev/null":
        return None
    # Timestamps in plain `diff -u` headers are tab-separated.
    token = token.split("\t", 1)[0].strip()
    if not quoted:
        token = token.replace("\\", "/")
    return token


def _old_path(raw: str) -> str | None:
    path = _clean_path(raw)
    return None if path is None else _strip_prefix(path, "a/")


def _new_path(raw: str) -> str | None:
    path = _clean_path(raw)
    return None if path is None else _strip_prefix(path, "b/")


def _split_git_header_paths(rest: str) -> tuple[str | None, str | None]:
    """Best-effort old/new paths from the text after ``diff --git``."""
    rest = rest.strip()
    quoted = _QUOTED_PAIR_RE.match(rest)
    if quoted:
        old = _unquote_path(quoted.group(1))
        new = _unquote_path(quoted.group(2))
        return _strip_prefix(old, "a/"), _strip_prefix(new, "b/")
    idx = rest.find(" b/")
    if idx == -1:
        # Quoted single-side paths such as `"a/x" "b/x"` handled above; fall
        # back to splitting on whitespace when only two tokens exist.
        parts = rest.split()
        if len(parts) == 2:
            return (
                _strip_prefix(_unquote_path(parts[0]), "a/"),
                _strip_prefix(_unquote_path(parts[1]), "b/"),
            )
        return None, None
    old = rest[:idx].strip()
    new = rest[idx + 1:].strip()
    return _strip_prefix(_unquote_path(old), "a/"), _strip_prefix(_unquote_path(new), "b/")


def _binary_header_paths(line: str) -> tuple[str | None, str | None]:
    """Parse ``Binary files a/x and b/x differ`` into old/new paths."""
    text = line.strip()
    if text.startswith("Binary files "):
        text = text[len("Binary files "):]
    if text.endswith(" differ"):
        text = text[:-len(" differ")]
    idx = text.find(" and ")
    if idx == -1:
        return None, None
    old = _old_path(text[:idx])
    new = _new_path(text[idx + len(" and "):])
    return old, new


def _is_file_section_start(lines: list[str], i: int) -> bool:
    line = lines[i]
    if line.startswith(_GIT_DIFF_PREFIX):
        return True
    return (
        line.startswith("--- ")
        and i + 1 < len(lines)
        and lines[i + 1].startswith("+++ ")
    )


def _parse_hunks(lines: list[str], start: int) -> tuple[tuple[Hunk, ...], int]:
    """Parse consecutive hunks starting at ``start``; return (hunks, next_i)."""
    hunks: list[Hunk] = []
    i = start
    total = len(lines)
    while i < total and lines[i].startswith("@@"):
        header = lines[i]
        match = _HUNK_RE.match(header)
        if not match:
            raise DiffError(f"bad hunk header at line {i + 1}: {header!r}")
        old_start = int(match.group(1))
        old_count = int(match.group(2)) if match.group(2) is not None else 1
        new_start = int(match.group(3))
        new_count = int(match.group(4)) if match.group(4) is not None else 1
        i += 1
        old_cur = old_start
        new_cur = new_start
        old_seen = 0
        new_seen = 0
        added_lines: set[int] = set()
        new_lines: set[int] = set()
        removed_lines: set[int] = set()
        while old_seen < old_count or new_seen < new_count:
            if i >= total:
                raise DiffError(
                    f"truncated hunk body at line {i + 1} (header {header!r})")
            body = lines[i]
            tag = body[:1]
            if tag == "\\":
                i += 1
                continue
            if tag == "-":
                removed_lines.add(old_cur)
                old_cur += 1
                old_seen += 1
            elif tag == "+":
                added_lines.add(new_cur)
                new_lines.add(new_cur)
                new_cur += 1
                new_seen += 1
            elif tag == " " or body == "":
                # Empty lines are sometimes emitted without the leading space.
                new_lines.add(new_cur)
                old_cur += 1
                new_cur += 1
                old_seen += 1
                new_seen += 1
            else:
                raise DiffError(
                    f"unexpected line in hunk at line {i + 1}: {body!r}")
            i += 1
        hunks.append(Hunk(
            old_start=old_start,
            old_count=old_count,
            new_start=new_start,
            new_count=new_count,
            added_lines=frozenset(added_lines),
            new_lines=frozenset(new_lines),
            removed_lines=frozenset(removed_lines),
        ))
    return tuple(hunks), i


def _read_section_paths(
    lines: list[str], i: int
) -> tuple[list[str], int]:
    """Collect non-content header lines of one file section."""
    header: list[str] = []
    total = len(lines)
    i += 1
    while i < total:
        line = lines[i]
        if line.startswith("diff --git "):
            break
        if line.startswith("--- ") and i + 1 < total \
                and lines[i + 1].startswith("+++ "):
            break
        header.append(line)
        i += 1
    return header, i


def parse_unified_diff(text: str) -> ParsedDiff:
    """Parse a unified diff into per-file added-line sets.

    Handles git diffs (with ``diff --git`` headers, renames, copies, binaries,
    CRLF) and plain ``diff -u`` patches (starting at ``---``/``+++``).
    """
    if not isinstance(text, str):
        raise DiffError("diff text must be a string")
    # Normalise CRLF and strip a UTF-8 BOM if present (Windows editors).
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = [line.rstrip("\r") for line in text.splitlines()]

    files: list[DiffFile] = []
    i = 0
    total = len(lines)
    while i < total:
        line = lines[i]
        if not _is_file_section_start(lines, i):
            i += 1
            continue

        old_path: str | None = None
        new_path: str | None = None
        old_is_null = False
        header_paths: tuple[str | None, str | None] = (None, None)
        renamed_from: str | None = None
        renamed_to: str | None = None
        copied_from: str | None = None
        copied_to: str | None = None
        new_file = False
        deleted_file = False
        binary = False
        is_git_header = line.startswith(_GIT_DIFF_PREFIX)
        if is_git_header:
            header_paths = _split_git_header_paths(
                line[len(_GIT_DIFF_PREFIX):])
            header, i = _read_section_paths(lines, i)
            for entry in header:
                if entry.startswith("rename from "):
                    renamed_from = _old_path(entry[len("rename from "):])
                elif entry.startswith("rename to "):
                    renamed_to = _new_path(entry[len("rename to "):])
                elif entry.startswith("copy from "):
                    copied_from = _old_path(entry[len("copy from "):])
                elif entry.startswith("copy to "):
                    copied_to = _new_path(entry[len("copy to "):])
                elif entry.startswith("new file mode"):
                    new_file = True
                elif entry.startswith("deleted file mode"):
                    deleted_file = True
                elif entry.startswith("GIT binary patch") \
                        or entry.startswith("Binary files "):
                    binary = True
                    old_b, new_b = _binary_header_paths(entry)
                    if old_path is None and new_b is not None:
                        old_path, new_path = old_b, new_b
        if i < total and lines[i].startswith("--- "):
            old_path = _old_path(lines[i][4:])
            old_is_null = old_path is None
            i += 1
            if i < total and lines[i].startswith("+++ "):
                new_path = _new_path(lines[i][4:])
                i += 1

        hunks: tuple[Hunk, ...] = ()
        if i < total and lines[i].startswith("@@"):
            hunks, i = _parse_hunks(lines, i)

        if binary:
            # GIT binary patch bodies are base85; skip to the next file.
            while i < total and not lines[i].startswith(_GIT_DIFF_PREFIX) \
                    and not _is_file_section_start(lines, i):
                i += 1

        if new_path is None:
            new_path = renamed_to or copied_to or header_paths[1]
        if old_path is None and not old_is_null:
            old_path = renamed_from or copied_from or header_paths[0]

        if binary:
            status: Status = "binary"
        elif deleted_file or (new_path is None and old_path is not None):
            status = "deleted"
            new_path = old_path
        elif new_file or old_path is None:
            status = "added"
        elif renamed_from is not None or renamed_to is not None:
            status = "renamed"
        elif copied_from is not None or copied_to is not None:
            status = "copied"
        else:
            status = "modified"

        path = new_path or old_path
        if not path:
            # Header section without a usable path: skip rather than crash.
            continue

        added = frozenset(
            number for hunk in hunks for number in hunk.added_lines)
        removed = frozenset(
            number for hunk in hunks for number in hunk.removed_lines)
        files.append(DiffFile(
            path=path,
            old_path=old_path,
            status=status,
            is_binary=binary,
            added_lines=added,
            removed_lines=removed,
            hunks=hunks,
            had_changes=bool(hunks) or bool(added) or bool(removed),
        ))
    return ParsedDiff(files=tuple(files))


# ---------------------------------------------------------------------------
# git plumbing
# ---------------------------------------------------------------------------


def _run_git(repo: Path, args: list[str], timeout: int) -> str:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            shell=False,
            env=env,
        )
    except FileNotFoundError as exc:
        raise DiffError("git executable not found") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise DiffError(f"git failed: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise DiffError(
            f"git {' '.join(args[:2])} failed (exit {proc.returncode}): {detail}")
    return proc.stdout or ""


def git_diff(
    repo_root: str | Path,
    *,
    base: str,
    head: str,
    pathspecs: tuple[str, ...] = ("*.java",),
    timeout: int = 60,
) -> ParsedDiff:
    """Run ``git diff base...head`` in ``repo_root`` and parse it.

    Uses the merge-base of ``base`` and ``head`` (three-dot semantics) and
    emits zero-context hunks, so only ``+`` lines matter.
    """
    repo = Path(repo_root).resolve()
    if not repo.is_dir():
        raise DiffError(f"repository root does not exist: {repo}")
    if not base or not head:
        raise DiffError("base and head revisions are required")
    merge_base = _run_git(repo, ["merge-base", base, head], timeout).strip()
    if not merge_base:
        raise DiffError(f"no merge-base between {base!r} and {head!r}")
    head_sha = _run_git(repo, ["rev-parse", head], timeout).strip() or None
    args = [
        "-c", "core.quotepath=false",
        "diff", "--unified=0", "--no-color",
        "--no-ext-diff", "--no-textconv", "--find-renames",
        "--diff-filter=ACMR",
        merge_base, head,
        "--", *pathspecs,
    ]
    output = _run_git(repo, args, timeout)
    parsed = parse_unified_diff(output)
    return ParsedDiff(
        files=parsed.files,
        base_sha=merge_base,
        head_sha=head_sha,
        raw_text=output,
    )


# ---------------------------------------------------------------------------
# Filtering
# ---------------------------------------------------------------------------


def filter_findings(
    findings: Iterable[Finding],
    diff: DiffFile,
    context_lines: int = 0,
) -> tuple[list[Finding], list[Finding]]:
    """Split findings into (kept, dropped) against ``diff.added_lines``.

    A finding is kept when its evidence line range ``[start - ctx, end + ctx]``
    intersects the added lines.  Only ``+`` lines are changed lines.
    """
    ctx = max(0, int(context_lines))
    added = diff.added_lines
    kept: list[Finding] = []
    dropped: list[Finding] = []
    for finding in findings:
        lo = finding.start_line - ctx
        hi = finding.end_line + ctx
        if added.intersection(range(lo, hi + 1)):
            kept.append(finding)
        else:
            dropped.append(finding)
    return kept, dropped


def dropped_summary(dropped: Iterable[Finding]) -> list[dict]:
    """Compact, JSON-serialisable description of filtered-out findings."""
    return [
        {
            "rule_id": finding.rule_id,
            "file": finding.path,
            "start_line": finding.start_line,
            "end_line": finding.end_line,
        }
        for finding in dropped
    ]


# ---------------------------------------------------------------------------
# Batch result containers
# ---------------------------------------------------------------------------


@dataclass
class DiffFileRun:
    path: str
    status: str
    reason: str | None = None
    run: object | None = None
    error: str | None = None
    run_id: str | None = None
    findings: int | None = None


@dataclass
class DiffBatch:
    batch_id: str
    manifest_path: Path
    files: list[DiffFileRun]
    base_sha: str | None = None
    head_sha: str | None = None
    diff_context_lines: int = DEFAULT_DIFF_CONTEXT_LINES


__all__ = [
    "DEFAULT_DIFF_CONTEXT_LINES",
    "DIFF_MAX_BYTES",
    "DiffBatch",
    "DiffError",
    "DiffFile",
    "DiffFileRun",
    "Hunk",
    "ParsedDiff",
    "Status",
    "diff_context_default",
    "dropped_summary",
    "filter_findings",
    "git_diff",
    "parse_unified_diff",
]

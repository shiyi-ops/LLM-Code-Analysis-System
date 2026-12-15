"""Semgrep invocation and JSON parsing (FR-02).

This module is deliberately stdlib-only: it runs inside the *application* venv,
which never has semgrep installed.  The scanner lives in its own venv
(see requirements-semgrep.txt) and is called as a subprocess.

CLI:
    python -m app.scanner samples/BuggyService.java
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from .config import load_env

# Rulesets the MVP ships with.  Order matters only for readability.
DEFAULT_RULESETS = ("vendor/semgrep-rules/java", "rules/demo.yaml")

# semgrep prefixes check_id with the *path* it was given on the command line:
#   --config rules/demo.yaml            -> rules.java-hardcoded-secret
#   --config vendor/semgrep-rules/java  -> vendor.semgrep-rules.java.lang...
# Evidence.rule_id must be stable across online/offline runs, so strip them.
CHECK_ID_PREFIXES = ("vendor.semgrep-rules.", "rules.")

# semgrep-core aborts at startup when it cannot open the Windows cert store.
CERT_STORE_MARKER = "CertOpenSystemStore"


class ScanError(RuntimeError):
    """Semgrep failed to produce usable JSON."""


@dataclass(frozen=True)
class Finding:
    rule_id: str
    path: str
    start_line: int
    end_line: int
    message: str
    severity: str
    cwe: str | None
    raw: dict = field(repr=False, compare=False)


def project_root() -> Path:
    return Path(__file__).resolve().parents[1]


def normalize_rule_id(check_id: str) -> str:
    for prefix in CHECK_ID_PREFIXES:
        if check_id.startswith(prefix):
            return check_id[len(prefix):]
    return check_id


def resolve_binary(explicit: str | None = None) -> str:
    load_env()
    candidate = explicit or os.environ.get("SEMGREP_BIN", "")
    if candidate and Path(candidate).is_file():
        return candidate
    raise ScanError(
        "semgrep binary not found. Set SEMGREP_BIN in .env, e.g. "
        r"SEMGREP_BIN=F:\gp-sg\venv\Scripts\semgrep.exe"
    )


def build_command(binary: str, target: Path, rulesets: tuple[str, ...]) -> list[str]:
    cmd = [binary]
    for ruleset in rulesets:
        cmd += ["--config", ruleset]
    cmd += ["--json", "--quiet", "--metrics", "off",
            "--disable-version-check", str(target)]
    return cmd


def run_raw(target: str | Path, rulesets: tuple[str, ...] = DEFAULT_RULESETS,
            binary: str | None = None, timeout: int = 300,
            attempts: int = 2) -> dict:
    """Run semgrep and return the decoded JSON payload.

    Exit codes: 0 = ok (with or without findings), 2 = fatal error.
    ``--error`` is intentionally *not* passed, so findings do not change the
    exit status; only ``results`` says whether anything was found.

    ``attempts`` guards one Windows-specific environment failure: semgrep-core
    creates its TLS context eagerly and dies at startup with
    ``CertOpenSystemStore returned NULL`` when the *interpreter itself* runs at
    Low integrity.  That happens when the venv lives on a volume/folder whose
    files carry a ``Mandatory Label\\Low Mandatory Level`` (files copied out of
    an unprivileged sandbox do), because a process started from such an image
    inherits Low integrity and may not read the machine certificate store.  The
    failure is deterministic per environment, not per run, so the retry only
    smooths a transient OpenProcess flake; the terminal error names the fix.
    Anything unrelated is re-raised immediately.
    """
    root = project_root()
    target_path = Path(target)
    if not target_path.is_absolute():
        target_path = root / target_path
    if not target_path.exists():
        raise ScanError(f"target does not exist: {target_path}")

    cmd = build_command(resolve_binary(binary), target_path, rulesets)
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
           "SEMGREP_SEND_METRICS": "off"}

    last_error: ScanError | None = None
    for attempt in range(1, max(1, attempts) + 1):
        proc = subprocess.run(cmd, cwd=root, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", env=env,
                              timeout=timeout)
        if proc.stdout.strip():
            try:
                payload = json.loads(proc.stdout)
            except json.JSONDecodeError as exc:  # pragma: no cover - defensive
                raise ScanError(f"semgrep output is not JSON: {exc}") from exc

            errors = payload.get("errors") or []
            if errors:
                raise ScanError(f"semgrep reported {len(errors)} error(s): "
                                f"{json.dumps(errors, ensure_ascii=False)[:600]}")
            return payload

        stderr = proc.stderr or ""
        if CERT_STORE_MARKER in stderr:
            last_error = ScanError(
                f"semgrep could not start (rc={proc.returncode}): the Windows "
                f"certificate store could not be opened; retried {attempt}/{attempts}."
                f"\n{stderr[-400:]}")
            if attempt < attempts:
                time.sleep(0.6 * attempt)
                continue
            raise ScanError(
                f"semgrep failed {attempts}x with the certificate-store error "
                f"(rc={proc.returncode}). This is an environment problem, not a "
                f"code problem: the interpreter is probably running at Low "
                f"integrity (check `icacls .venv\\Scripts\\python.exe` - it should "
                f"say Medium, not Low). Fix from a normal terminal:\n"
                f'  icacls "<project>\\.venv" /setintegritylevel (OI)(CI)Medium /T\n'
                f"{stderr[-600:]}")
        raise ScanError(f"semgrep produced no JSON (rc={proc.returncode})\n"
                        f"{stderr[-800:]}")

    raise last_error or ScanError("semgrep produced no JSON")


def normalize_path(raw: str | Path) -> str:
    """Return the path project-relative in POSIX form (FR-03: file field)."""
    root = project_root()
    candidate = Path(raw)
    if not candidate.is_absolute():
        return candidate.as_posix()
    try:
        return candidate.resolve().relative_to(root).as_posix()
    except ValueError:
        return candidate.as_posix()


def parse(payload: dict) -> list[Finding]:
    findings: list[Finding] = []
    for item in payload.get("results", []):
        meta = item.get("extra", {}).get("metadata", {}) or {}
        cwe_field = meta.get("cwe")
        cwe = None
        if isinstance(cwe_field, list) and cwe_field:
            cwe = str(cwe_field[0]).split(":")[0].strip()
        elif isinstance(cwe_field, str):
            cwe = cwe_field.split(":")[0].strip()
        findings.append(Finding(
            rule_id=normalize_rule_id(item["check_id"]),
            path=normalize_path(item["path"]),
            start_line=int(item["start"]["line"]),
            end_line=int(item["end"]["line"]),
            message=(item.get("extra", {}).get("message") or "").strip(),
            severity=str(item.get("extra", {}).get("severity", "")).upper(),
            cwe=cwe,
            raw=item,
        ))
    findings.sort(key=lambda f: (f.start_line, f.rule_id))
    return findings


def scan(target: str | Path, rulesets: tuple[str, ...] = DEFAULT_RULESETS,
         binary: str | None = None) -> list[Finding]:
    return parse(run_raw(target, rulesets=rulesets, binary=binary))


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("usage: python -m app.scanner <file-or-dir>", file=sys.stderr)
        return 2
    target = args[0]
    try:
        findings = scan(target)
    except ScanError as exc:
        print(f"scan failed: {exc}", file=sys.stderr)
        return 1

    print(f"{len(findings)} finding(s) in {target}")
    for f in findings:
        span = f"L{f.start_line}" if f.start_line == f.end_line else f"L{f.start_line}-{f.end_line}"
        cwe = f.cwe or "-"
        print(f"  {span:<10} {f.severity:<8} {cwe:<8} {f.rule_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

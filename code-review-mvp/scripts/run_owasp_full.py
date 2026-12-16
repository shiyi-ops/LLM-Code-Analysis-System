"""Run M5: the full OWASP Benchmark (2740 cases), B1 then B3 sequentially.

This script is intentionally separate from ``run_owasp_experiments.py`` (which
drives the 300-case experiment matrix).  It loads every row of
``expectedresults-1.2.csv`` and evaluates one mode at a time so a long run can
be resumed safely if the process is interrupted.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

CORE_ROOT = Path(__file__).resolve().parents[1]
if str(CORE_ROOT) not in sys.path:
    sys.path.insert(0, str(CORE_ROOT))

from app.evaluate import MODES, evaluate_one, run_batch
from app.metrics import aggregate, compute_rates, load_ground_truth
from app.scanner import parse, rules_commit, run_raw

REPO_ROOT = CORE_ROOT.parent
DEFAULT_GT_CSV = REPO_ROOT / "owasp-bench" / "expectedresults-1.2.csv"
DEFAULT_SOURCE_ROOT = REPO_ROOT / "owasp-bench"
DEFAULT_MODES = "B1,B3"


class BatchScanner:
    """Serve per-file findings from one batched Semgrep scan."""

    def __init__(self, findings):
        self._by_path: dict[str, list] = {}
        for finding in findings:
            key = os.path.normcase(str(Path(finding.path).resolve()))
            self._by_path.setdefault(key, []).append(finding)

    def scan(self, path: Path):
        key = os.path.normcase(str(Path(path).resolve()))
        return list(self._by_path.get(key, ()))


def build_batch_scanner(testcode_dir: Path, cache_path: Path) -> BatchScanner:
    payload = None
    if cache_path.exists():
        try:
            payload = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = None
    if payload is None:
        print(f"[batch-scan] scanning {testcode_dir}", flush=True)
        payload = run_raw(testcode_dir, timeout=3600)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(
            f"[batch-scan] results={len(payload.get('results', []))} "
            f"cache={cache_path}",
            flush=True,
        )
    findings = parse(payload)
    print(
        f"[batch-scan] loaded {len(findings)} findings across "
        f"{len({item.path for item in findings})} files",
        flush=True,
    )
    return BatchScanner(findings)


def parse_modes(raw: str) -> list[str]:
    modes = [item.strip().upper() for item in raw.split(",") if item.strip()]
    if not modes:
        raise SystemExit("no modes given")
    for mode in modes:
        if mode not in MODES:
            raise SystemExit(f"unknown mode: {mode} (known: {', '.join(MODES)})")
    return modes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--modes", default=DEFAULT_MODES)
    parser.add_argument("--ground-truth", default=str(DEFAULT_GT_CSV))
    parser.add_argument("--source-root", default=str(DEFAULT_SOURCE_ROOT))
    parser.add_argument("--out-dir", default=str(CORE_ROOT / "data" / "eval_runs"))
    parser.add_argument("--model", default="deepseek-chat")
    parser.add_argument("--snapshot-date", default="2026-12-15")
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--line-tolerance", type=int, default=2)
    parser.add_argument("--rule-commit", default=None)
    parser.add_argument("--semgrep-version", default="1.189.0")
    parser.add_argument("--tier-b-model", default=None)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--resume", action="store_true", default=True)
    parser.add_argument("--testcode-dir", default=None)
    parser.add_argument(
        "--batch-scan", action=argparse.BooleanOptionalAction, default=True)
    args = parser.parse_args(argv)

    modes = parse_modes(args.modes)
    ground_truths = load_ground_truth(
        args.ground_truth, sample_ids=None, limit=args.limit)
    if not ground_truths:
        raise SystemExit("ground truth is empty")

    out_root = Path(args.out_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    rule_commit = args.rule_commit or rules_commit()
    tier_b_model = args.tier_b_model or args.model
    batch_scanner = None
    scan_cache = None
    if args.batch_scan:
        testcode_dir = (
            Path(args.testcode_dir)
            if args.testcode_dir
            else Path(args.source_root)
            / "src/main/java/org/owasp/benchmark/testcode"
        )
        if not testcode_dir.is_dir():
            raise SystemExit(f"testcode directory not found: {testcode_dir}")
        scan_cache = out_root / "owasp2740" / "semgrep_raw.json"
        batch_scanner = build_batch_scanner(testcode_dir, scan_cache)
    summary_path = out_root / "owasp2740-summary.json"
    summary = (
        json.loads(summary_path.read_text(encoding="utf-8"))
        if summary_path.exists()
        else {"sample_size": len(ground_truths), "modes": {}}
    )
    summary["sample_size"] = len(ground_truths)

    for mode in modes:
        mode_dir = out_root / f"owasp2740-{mode.lower()}"
        metadata = {
            "rule_commit": rule_commit,
            "semgrep_version": args.semgrep_version,
            "tier_b_model": tier_b_model,
        }
        if batch_scanner is not None:
            metadata["semgrep_mode"] = "batch"
            metadata["semgrep_raw_file"] = str(scan_cache)
        evaluator = None
        if batch_scanner is not None:
            def evaluator(ground_truth, _mode=mode, _scanner=batch_scanner):
                return evaluate_one(
                    ground_truth,
                    mode=_mode,
                    source_root=args.source_root,
                    model=None if _mode == "B1" else args.model,
                    snapshot_date=args.snapshot_date,
                    line_tolerance=args.line_tolerance,
                    scan_fn=_scanner.scan,
                )
        print(f"[start] {mode} -> {mode_dir}", flush=True)
        try:
            batch = run_batch(
                ground_truths,
                mode=mode,
                source_root=args.source_root,
                output_dir=mode_dir,
                model=None if mode == "B1" else args.model,
                snapshot_date=args.snapshot_date,
                line_tolerance=args.line_tolerance,
                concurrency=args.concurrency,
                resume=args.resume,
                metadata=metadata,
                evaluator=evaluator,
            )
        except Exception as exc:  # keep going; resume later picks up leftovers
            print(f"[error] {mode}: {type(exc).__name__}: {exc}", flush=True)
            summary["modes"][mode] = {"error": f"{type(exc).__name__}: {exc}"}
            summary_path.write_text(
                json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
            continue
        rates = compute_rates(aggregate(batch.completed))
        summary["modes"][mode] = {
            "completed": len(batch.completed),
            "failed": len(batch.failed),
            "output_dir": str(mode_dir),
            "csv": str(batch.csv_path),
            "metrics": rates,
        }
        summary_path.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(
            f"[done] {mode}: completed={len(batch.completed)} "
            f"failed={len(batch.failed)} csv={batch.csv_path}",
            flush=True,
        )
        for name, value in rates.items():
            rendered = "N/A" if value is None else f"{value:.4f}"
            print(f"  {name}: {rendered}", flush=True)
        if batch.failed:
            print(
                f"  failed sample ids: "
                f"{[ev.ground_truth.sample_id for ev in batch.failed][:10]}",
                flush=True,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

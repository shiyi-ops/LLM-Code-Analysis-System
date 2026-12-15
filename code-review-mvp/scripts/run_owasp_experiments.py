"""Run the OWASP 300 experiment matrix: B1/B2/B3 and B3 ablations (§5.4)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

CORE_ROOT = Path(__file__).resolve().parents[1]
if str(CORE_ROOT) not in sys.path:
    sys.path.insert(0, str(CORE_ROOT))

from app.evaluate import MODES, run_batch
from app.metrics import aggregate, compute_rates, load_ground_truth
from app.scanner import rules_commit

REPO_ROOT = CORE_ROOT.parent
DEFAULT_SAMPLE_JSON = CORE_ROOT / "samples" / "owasp_sample_300.json"
DEFAULT_GT_CSV = REPO_ROOT / "owasp-bench" / "expectedresults-1.2.csv"
DEFAULT_SOURCE_ROOT = REPO_ROOT / "owasp-bench"
DEFAULT_MODES = "B1,B2,B3,B3-NV,B3-NC34,B3-NR"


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
    parser.add_argument("--sample-json", default=str(DEFAULT_SAMPLE_JSON))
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
    args = parser.parse_args(argv)

    modes = parse_modes(args.modes)
    sample_payload = json.loads(Path(args.sample_json).read_text(encoding="utf-8"))
    sample_ids = [str(row["sample_id"]) for row in sample_payload["samples"]]
    if args.limit is not None:
        sample_ids = sample_ids[: args.limit]
    ground_truths = load_ground_truth(args.ground_truth, sample_ids=sample_ids)
    if len(ground_truths) != len(sample_ids):
        raise SystemExit(
            f"ground-truth/sample mismatch: {len(sample_ids)} ids -> "
            f"{len(ground_truths)} ground truths"
        )

    out_root = Path(args.out_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    rule_commit = args.rule_commit or rules_commit()
    tier_b_model = args.tier_b_model or args.model
    summary_path = out_root / "owasp300-summary.json"
    summary = (
        json.loads(summary_path.read_text(encoding="utf-8"))
        if summary_path.exists()
        else {"sample_size": len(sample_ids), "modes": {}}
    )
    summary["sample_size"] = len(sample_ids)

    for mode in modes:
        mode_dir = out_root / f"owasp300-{mode.lower()}"
        metadata = {
            "rule_commit": rule_commit,
            "semgrep_version": args.semgrep_version,
            "tier_b_model": tier_b_model,
        }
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
                resume=True,
                metadata=metadata,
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
                f"  failed sample ids: {[ev.ground_truth.sample_id for ev in batch.failed][:10]}",
                flush=True,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

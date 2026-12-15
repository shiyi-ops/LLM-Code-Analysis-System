"""Summarise the OWASP 300 experiment runs into a Markdown table and CSV."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

CORE_ROOT = Path(__file__).resolve().parents[1]
if str(CORE_ROOT) not in sys.path:
    sys.path.insert(0, str(CORE_ROOT))

from app.metrics import METRIC_NAMES, MetricCounts, compute_rates

DEFAULT_MODES = ["B1", "B2", "B3", "B3-NV", "B3-NC34", "B3-NR"]


def load_samples(eval_dir: Path) -> list[dict]:
    rows = []
    for path in sorted((eval_dir / "samples").glob("*.json")):
        rows.append(json.loads(path.read_text(encoding="utf-8")))
    return rows


def summed_counts(rows: list[dict]) -> MetricCounts:
    totals = {name: 0 for name in MetricCounts.__dataclass_fields__}
    for row in rows:
        counts = row.get("counts") or {}
        for name in totals:
            totals[name] += int(counts.get(name, 0) or 0)
    return MetricCounts(**totals)


def fmt(value: float | None) -> str:
    return "N/A" if value is None else f"{value:.4f}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--eval-root", default=str(CORE_ROOT / "data" / "eval_runs"))
    parser.add_argument("--sample-json", default=str(CORE_ROOT / "samples" / "owasp_sample_300.json"))
    parser.add_argument("--output-dir", default=str(CORE_ROOT / "data" / "eval_runs"))
    args = parser.parse_args(argv)

    sample_payload = json.loads(Path(args.sample_json).read_text(encoding="utf-8"))
    sample_meta = {str(row["sample_id"]): row for row in sample_payload["samples"]}
    eval_root = Path(args.eval_root)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    overall: dict[str, dict] = {}
    by_stratum: list[dict] = []
    for mode in DEFAULT_MODES:
        eval_dir = eval_root / f"owasp300-{mode.lower()}"
        if not (eval_dir / "samples").is_dir():
            continue
        rows = load_samples(eval_dir)
        completed = [r for r in rows if r.get("status") == "completed"]
        failed = [r for r in rows if r.get("status") == "failed"]
        counts = summed_counts(completed)
        overall[mode] = {
            "completed": len(completed),
            "failed": len(failed),
            "counts": counts,
            "rates": compute_rates(counts),
        }
        groups: dict[tuple[str, bool], list[dict]] = {}
        for row in completed:
            meta = sample_meta.get(str(row["sample_id"]), {})
            key = (str(meta.get("category", "?")), bool(meta.get("is_vulnerable")))
            groups.setdefault(key, []).append(row)
        for (category, vulnerable), group in sorted(groups.items()):
            group_counts = summed_counts(group)
            by_stratum.append({
                "mode": mode,
                "category": category,
                "is_vulnerable": vulnerable,
                "completed": len(group),
                **{f"count_{k}": v for k, v in vars(group_counts).items()},
                **compute_rates(group_counts),
            })

    md_lines = [
        "# OWASP 300 实验汇总",
        "",
        "| 模式 | 完成 | 失败 | " + " | ".join(METRIC_NAMES) + " |",
        "|---|---:|---:|" + "---:|" * len(METRIC_NAMES),
    ]
    for mode in DEFAULT_MODES:
        if mode not in overall:
            continue
        row = overall[mode]
        md_lines.append(
            f"| {mode} | {row['completed']} | {row['failed']} | "
            + " | ".join(fmt(row["rates"].get(name)) for name in METRIC_NAMES)
            + " |"
        )
    md_lines += [
        "",
        "指标口径见 `doc/选题一-需求规格说明书与MVP方案-v1.3.docx` §7.2；"
        "分类别明细见 `owasp300-by-stratum.csv`。",
    ]
    md_path = output_dir / "owasp300-comparison.md"
    md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    csv_path = output_dir / "owasp300-by-stratum.csv"
    if by_stratum:
        fieldnames = list(by_stratum[0].keys())
        with csv_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(by_stratum)
    print(f"wrote {md_path}")
    if by_stratum:
        print(f"wrote {csv_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

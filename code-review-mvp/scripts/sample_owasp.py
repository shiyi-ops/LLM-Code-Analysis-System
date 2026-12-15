"""Stratified OWASP Benchmark sampling for A1 / experiments.

Strata are ``(category, is_vulnerable)``; allocation is proportional to stratum
size with the largest-remainder method, and every stratum gets at least 1 when
the sample size allows.  The output JSON is the fixed, committed sample list.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = PROJECT_ROOT.parent
DEFAULT_CSV = WORKSPACE_ROOT / "owasp-bench" / "expectedresults-1.2.csv"
DEFAULT_SOURCE_ROOT = WORKSPACE_ROOT / "owasp-bench"
SAMPLE_REL_DIR = "src/main/java/org/owasp/benchmark/testcode"


def read_rows(csv_path: Path) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    text = csv_path.read_text(encoding="utf-8-sig")
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 4:
            continue
        rows.append({
            "sample_id": parts[0],
            "category": parts[1],
            "is_vulnerable": parts[2].lower() in ("true", "1", "yes"),
            "cwe": f"CWE-{parts[3]}",
        })
    return rows


def allocate(strata: dict[tuple[str, bool], list[dict[str, object]]], size: int) -> dict[tuple[str, bool], int]:
    total = sum(len(items) for items in strata.values())
    quotas = {
        key: size * len(items) / total
        for key, items in strata.items()
    }
    counts = {key: max(1, int(quota)) for key, quota in quotas.items()}
    # If the min-1 rule overshot, trim from the largest strata with count > 1.
    while sum(counts.values()) > size:
        key = max(
            (k for k in counts if counts[k] > 1),
            key=lambda k: (counts[k] - quotas[k], counts[k]),
        )
        counts[key] -= 1
    # Distribute the remainder by largest fractional part.
    while sum(counts.values()) < size:
        remaining = [
            key for key, items in strata.items()
            if counts[key] < len(items)
        ]
        key = max(
            remaining,
            key=lambda k: (quotas[k] - int(quotas[k]), len(strata[k])),
        )
        counts[key] += 1
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create the fixed OWASP 300 sample.")
    parser.add_argument("--csv", default=str(DEFAULT_CSV))
    parser.add_argument("--source-root", default=str(DEFAULT_SOURCE_ROOT))
    parser.add_argument("--size", type=int, default=300)
    parser.add_argument("--seed", type=int, default=20261215)
    parser.add_argument("--output", default=str(PROJECT_ROOT / "samples" / "owasp_sample_300.json"))
    args = parser.parse_args(argv)

    csv_path = Path(args.csv).resolve()
    source_root = Path(args.source_root).resolve()
    rows = read_rows(csv_path)
    strata: dict[tuple[str, bool], list[dict[str, object]]] = defaultdict(list)
    for row in rows:
        strata[(str(row["category"]), bool(row["is_vulnerable"]))].append(row)

    counts = allocate(strata, min(args.size, len(rows)))
    rng = random.Random(args.seed)
    selected: list[dict[str, object]] = []
    missing_files: list[str] = []
    for key in sorted(strata):
        items = sorted(strata[key], key=lambda item: str(item["sample_id"]))
        picked = rng.sample(items, counts[key])
        for item in picked:
            rel = f"{SAMPLE_REL_DIR}/{item['sample_id']}.java"
            if not (source_root / rel).is_file():
                missing_files.append(rel)
            selected.append({
                **item,
                "file": rel,
                "stratum": f"{key[0]}:{'true' if key[1] else 'false'}",
            })
    if missing_files:
        raise SystemExit(f"missing sample files: {missing_files[:5]}")

    selected.sort(key=lambda item: str(item["sample_id"]))
    payload = {
        "schema_version": "1.0",
        "seed": args.seed,
        "size": len(selected),
        "source_csv": str(csv_path),
        "source_csv_sha256": hashlib.sha256(csv_path.read_bytes()).hexdigest(),
        "source_root": str(source_root),
        "method": "proportional stratified sampling by (category, is_vulnerable), largest remainder",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "strata": {
            f"{key[0]}:{'true' if key[1] else 'false'}": {
                "available": len(items),
                "selected": counts[key],
            }
            for key, items in sorted(strata.items())
        },
        "category_counts": dict(sorted(Counter(str(x["category"]) for x in selected).items())),
        "vulnerable_counts": {
            "true": sum(1 for x in selected if x["is_vulnerable"]),
            "false": sum(1 for x in selected if not x["is_vulnerable"]),
        },
        "samples": selected,
    }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {output} ({len(selected)} samples)")
    print(f"vulnerable: {payload['vulnerable_counts']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

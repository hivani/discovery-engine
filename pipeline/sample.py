import argparse
import csv
import json
import random
from pathlib import Path
from typing import Any

from pipeline.clean import read_rows, write_csv


def _allocate_proportional(counts_by_source: dict[str, int], total_target: int) -> dict[str, int]:
    """Allocate total_target across sources proportionally using largest-remainder."""
    sources = list(counts_by_source.keys())
    total_available = sum(counts_by_source.values())
    if total_available == 0:
        return {s: 0 for s in sources}
    target = min(total_target, total_available)

    # Base integer allocation.
    raw = {s: (counts_by_source[s] / total_available) * target for s in sources}
    alloc = {s: int(raw[s]) for s in sources}
    remaining = target - sum(alloc.values())

    # Distribute remainder to sources with largest fractional parts, stable tie-break by name.
    fracs = sorted(sources, key=lambda s: (-(raw[s] - alloc[s]), s))
    i = 0
    while remaining > 0 and i < len(fracs):
        s = fracs[i]
        if alloc[s] < counts_by_source[s]:
            alloc[s] += 1
            remaining -= 1
        i += 1
    # If still remaining (due to caps), fill sources with capacity.
    if remaining > 0:
        for s in fracs:
            while remaining > 0 and alloc[s] < counts_by_source[s]:
                alloc[s] += 1
                remaining -= 1
    return alloc


def split_discovery_counting(
    rows: list[dict[str, str]],
    *,
    discovery_total: int = 300,
    seed: int = 42,
) -> tuple[list[dict[str, str]], list[dict[str, str]], dict[str, Any]]:
    # Group rows by source, preserving stable order by id.
    by_source: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        src = row.get("source", "") or "unknown"
        by_source.setdefault(src, []).append(row)
    for src in by_source:
        by_source[src] = sorted(by_source[src], key=lambda r: r.get("id", ""))

    counts_by_source = {s: len(v) for s, v in by_source.items()}
    alloc = _allocate_proportional(counts_by_source, discovery_total)

    rng = random.Random(seed)
    discovery: list[dict[str, str]] = []
    counting: list[dict[str, str]] = []
    per_source: dict[str, Any] = {}

    for src in sorted(by_source.keys()):
        items = list(by_source[src])
        rng.shuffle(items)  # deterministic given seed and per-source call order
        n_disc = alloc.get(src, 0)
        disc = items[:n_disc]
        count = items[n_disc:]
        discovery.extend(disc)
        counting.extend(count)
        per_source[src] = {
            "relevant_total": len(items),
            "discovery": len(disc),
            "counting": len(count),
        }

    # Stable output order.
    discovery = sorted(discovery, key=lambda r: (r.get("source", ""), r.get("id", "")))
    counting = sorted(counting, key=lambda r: (r.get("source", ""), r.get("id", "")))

    discovery_ids = {r["id"] for r in discovery}
    counting_ids = {r["id"] for r in counting}
    overlap = discovery_ids & counting_ids

    report = {
        "seed": seed,
        "discovery_target_total": discovery_total,
        "rows_in": len(rows),
        "discovery_out": len(discovery),
        "counting_out": len(counting),
        "overlap_ids": sorted(overlap),
        "per_source": per_source,
    }
    return discovery, counting, report


def main() -> None:
    parser = argparse.ArgumentParser(description="Split relevant items into discovery and counting samples (no overlap).")
    parser.add_argument("--input", required=True, help="Relevant CSV (cleaned, relevance-filtered)")
    parser.add_argument("--discovery-out", default="data/clean/discovery_sample.csv", help="Discovery sample CSV")
    parser.add_argument("--counting-out", default="data/clean/counting_sample.csv", help="Counting sample CSV")
    parser.add_argument("--report", default="data/clean/sample_report.json", help="Report JSON path")
    parser.add_argument("--discovery-total", type=int, default=300, help="Target total discovery items (proportional per source)")
    parser.add_argument("--seed", type=int, default=42, help="Random seed")
    args = parser.parse_args()

    rows = read_rows(args.input)
    discovery, counting, report = split_discovery_counting(
        rows, discovery_total=args.discovery_total, seed=args.seed
    )
    write_csv(args.discovery_out, discovery)
    write_csv(args.counting_out, counting)

    rp = Path(args.report)
    rp.parent.mkdir(parents=True, exist_ok=True)
    rp.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()

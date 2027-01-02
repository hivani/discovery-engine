import argparse
import csv
import json
import random
from pathlib import Path
from typing import Any

DEFAULT_TAGGED = Path("data/clean/tagged_verified.jsonl")
DEFAULT_CODEBOOK = Path("data/codebook.json")
DEFAULT_BLIND = Path("data/golden/golden_blind.csv")
DEFAULT_TEMPLATE = Path("data/golden/golden_labels_template.csv")
DEFAULT_CODEBOOK_MD = Path("docs/codebook_for_labelling.md")


def load_jsonl(path: str | Path) -> list[dict[str, Any]]:
    rows = []
    with Path(path).open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def load_codebook(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_exclude_ids(path: str | Path) -> set[str]:
    """Read ids to exclude from a CSV (id column) or one-id-per-line text file."""
    p = Path(path)
    if not p.exists():
        return set()
    ids: set[str] = set()
    if p.suffix.lower() == ".csv":
        with p.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                val = (row.get("id") or "").strip()
                if val and val != "id":
                    ids.add(val)
    else:
        for line in p.read_text(encoding="utf-8").splitlines():
            val = line.strip()
            if val and not val.startswith("#"):
                ids.add(val.split(",")[0].strip())
    return ids


def relevant_rows_only(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep relevant tagged rows when verified_tag is present; leave untagged fixtures untouched."""
    out = []
    for r in rows:
        if "verified_tag" not in r:
            out.append(r)
            continue
        if r.get("llm_ok") is False:
            continue
        tag = r.get("verified_tag")
        if isinstance(tag, dict) and tag.get("relevant") is True:
            out.append(r)
    return out


def select_golden_sample(
    rows: list[dict[str, Any]],
    *,
    n: int = 20,
    seed: int = 42,
    min_per_source: int = 2,
    exclude_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Pick n rows at random with a fixed seed, at least min_per_source per source where possible.

    Selection is stratified by source and deterministic. If a source has fewer than
    min_per_source rows, it contributes all its rows.
    """
    if n < 0:
        raise ValueError("n must be >= 0")
    if exclude_ids:
        rows = [r for r in rows if str(r.get("id", "")) not in exclude_ids]
    if n > len(rows):
        raise ValueError(f"requested n={n} but only {len(rows)} rows available")

    by_source: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        src = row.get("source", "") or "unknown"
        by_source.setdefault(src, []).append(row)
    # Stable order within source.
    for src in by_source:
        by_source[src] = sorted(by_source[src], key=lambda r: str(r.get("id", "")))

    sources = sorted(by_source)
    rng = random.Random(seed)

    # Phase 1: guarantee minimum per source where possible.
    selected: list[dict[str, Any]] = []
    selected_ids: set[str] = set()
    for src in sources:
        pool = list(by_source[src])
        rng.shuffle(pool)
        take = min(min_per_source, len(pool))
        for row in pool[:take]:
            if len(selected) >= n:
                break
            selected.append(row)
            selected_ids.add(str(row.get("id", "")))

    # Phase 2: fill remaining slots proportionally-ish by random draw from leftovers.
    leftovers: list[dict[str, Any]] = []
    for src in sources:
        for row in by_source[src]:
            if str(row.get("id", "")) not in selected_ids:
                leftovers.append(row)
    rng.shuffle(leftovers)
    for row in leftovers:
        if len(selected) >= n:
            break
        selected.append(row)
        selected_ids.add(str(row.get("id", "")))

    # Deterministic output order for the written files.
    selected = sorted(selected, key=lambda r: (str(r.get("source", "")), str(r.get("id", ""))))
    return selected


def write_golden_blind(rows: list[dict[str, Any]], path: str | Path) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["id", "source", "text"]
    with p.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for row in rows:
            w.writerow({k: row.get(k, "") for k in fieldnames})


def write_golden_template(rows: list[dict[str, Any]], path: str | Path) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["id", "relevant", "main_theme_id", "all_theme_ids", "group_type", "speaker_role", "notes"]
    with p.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for row in rows:
            w.writerow({
                "id": row.get("id", ""),
                "relevant": "",
                "main_theme_id": "",
                "all_theme_ids": "",
                "group_type": "",
                "speaker_role": "",
                "notes": "",
            })


def write_codebook_md(codebook: dict[str, Any], path: str | Path) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Codebook for labelling", ""]
    lines.append("Use these theme IDs when labelling `data/golden/golden_labels_template.csv`.")
    lines.append("")
    for t in codebook.get("themes", []):
        tid = t.get("id", "")
        desc = t.get("description", "")
        name = t.get("name", tid)
        if tid:
            lines.append(f"- `{tid}` ({name}): {desc}")
    lines.append("")
    p.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Create a blind golden sample (no AI labels).")
    parser.add_argument("--input", default=str(DEFAULT_TAGGED), help="Verified tagged JSONL (source rows)")
    parser.add_argument("--codebook", default=str(DEFAULT_CODEBOOK), help="Codebook JSON")
    parser.add_argument("--blind-out", default=str(DEFAULT_BLIND), help="Blind CSV output (id,source,text only)")
    parser.add_argument("--template-out", default=str(DEFAULT_TEMPLATE), help="Labels template CSV output")
    parser.add_argument("--codebook-md-out", default=str(DEFAULT_CODEBOOK_MD), help="Codebook markdown for labelling")
    parser.add_argument("--n", type=int, default=20, help="Number of items to sample")
    parser.add_argument("--seed", type=int, default=42, help="Random seed")
    parser.add_argument("--min-per-source", type=int, default=2, help="Minimum per source where possible")
    parser.add_argument("--exclude-ids-file", default="", help="CSV (id column) or text file of ids to exclude")
    args = parser.parse_args()

    rows = relevant_rows_only(load_jsonl(args.input))
    excluded = load_exclude_ids(args.exclude_ids_file) if args.exclude_ids_file else set()
    selected = select_golden_sample(rows, n=args.n, seed=args.seed, min_per_source=args.min_per_source, exclude_ids=excluded)
    codebook = load_codebook(args.codebook)

    write_golden_blind(selected, args.blind_out)
    write_golden_template(selected, args.template_out)
    write_codebook_md(codebook, args.codebook_md_out)

    # Do NOT print AI tags. Only structural info.
    by_source: dict[str, int] = {}
    for r in selected:
        by_source[r.get("source", "") or "unknown"] = by_source.get(r.get("source", "") or "unknown", 0) + 1
    print(f"wrote {args.blind_out} ({len(selected)} rows; columns: id,source,text)")
    print(f"wrote {args.template_out} ({len(selected)} rows; labels empty)")
    print(f"wrote {args.codebook_md_out}")
    print("per_source: " + ", ".join(f"{k}={v}" for k, v in sorted(by_source.items())))
    print(f"seed={args.seed} min_per_source={args.min_per_source} relevant_pool={len(rows)} excluded_ids={len(excluded)}")


if __name__ == "__main__":
    main()

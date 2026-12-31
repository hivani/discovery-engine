import argparse
import csv
import json
from pathlib import Path
from typing import Any

DEFAULT_TAGGED = Path("data/clean/tagged_verified.jsonl")
DEFAULT_OUT = Path("data/review/reddit_review.csv")


def load_jsonl(path: str | Path) -> list[dict[str, Any]]:
    rows = []
    with Path(path).open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def build_review_rows(tagged_rows: list[dict[str, Any]], *, source: str = "Reddit") -> list[dict[str, str]]:
    out = []
    for row in tagged_rows:
        if row.get("source") != source:
            continue
        tag = row.get("verified_tag") or {}
        themes = tag.get("themes") or []
        theme_ids = [t.get("theme_id", "") for t in themes if isinstance(t, dict)]
        quotes = [t.get("quote", "") for t in themes if isinstance(t, dict)]
        out.append({
            "id": row.get("id", ""),
            "text": row.get("text", ""),
            "ai_theme_ids": "; ".join([t for t in theme_ids if t]),
            "ai_quotes": " | ".join([q for q in quotes if q]),
        })
    return out


def write_review_csv(rows: list[dict[str, str]], path: str | Path) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["id", "text", "ai_theme_ids", "ai_quotes"]
    with p.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for row in rows:
            w.writerow({k: row.get(k, "") for k in fieldnames})


def main() -> None:
    parser = argparse.ArgumentParser(description="Export a Reddit review sheet from verified tagged results (no API calls).")
    parser.add_argument("--input", default=str(DEFAULT_TAGGED), help="Verified tagged JSONL")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="Output CSV path")
    parser.add_argument("--source", default="Reddit", help="Source to export")
    args = parser.parse_args()

    rows = build_review_rows(load_jsonl(args.input), source=args.source)
    write_review_csv(rows, args.out)
    print(f"wrote {args.out} ({len(rows)} rows, source={args.source})")


if __name__ == "__main__":
    main()

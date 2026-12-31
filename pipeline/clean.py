import argparse
import csv
import json
import re
from pathlib import Path
from typing import Any

from pipeline.verify_quotes import normalize_text

# Order matters: emails before UPI because emails also contain '@'.
EMAIL_RE = re.compile(
    r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"
)

# Indian mobile numbers: optional +91/0 prefix, optional separators, 10 digits starting 6-9.
PHONE_RE = re.compile(
    r"(?<!\d)(?:\+91[\s\-]?|0)?[6-9](?:[\s\-]?\d){9}(?!\d)"
)

# UPI IDs: handle@provider (e.g. name@oksbi, 9876543210@ybl, name.surname@paytm).
# Run after email masking so real emails are not relabeled as UPI.
UPI_RE = re.compile(
    r"(?<![A-Za-z0-9._%+\-])([A-Za-z0-9.\-_]{2,}@[A-Za-z][A-Za-z0-9.\-]{1,})(?![A-Za-z0-9.\-])"
)

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Only app store reviews are subject to the --date-from/--date-to window.
# Reddit, blogs and YouTube keep all dates as long as they parse.
DATE_WINDOW_SOURCES = {"google play", "apple app store", "app_review"}


def mask_text(text: str) -> tuple[str, dict[str, int]]:
    """Mask emails, phones, and UPI IDs. Returns (masked_text, counts)."""
    counts = {"email": 0, "phone": 0, "upi": 0}
    if not text:
        return text, counts

    def repl_email(m: re.Match) -> str:
        counts["email"] += 1
        return "[EMAIL]"

    def repl_phone(m: re.Match) -> str:
        counts["phone"] += 1
        return "[PHONE]"

    def repl_upi(m: re.Match) -> str:
        counts["upi"] += 1
        return "[UPI]"

    masked = EMAIL_RE.sub(repl_email, text)
    # UPI before phone so handles like 9876543210@ybl are fully masked as [UPI].
    masked = UPI_RE.sub(repl_upi, masked)
    masked = PHONE_RE.sub(repl_phone, masked)
    return masked, counts


def _uses_date_window(source: str) -> bool:
    return (source or "").strip().lower() in DATE_WINDOW_SOURCES


def _in_date_range(
    date_str: str,
    date_from: str | None,
    date_to: str | None,
    *,
    source: str = "",
) -> bool:
    # If no range is specified, keep everything (unchanged).
    if not date_from and not date_to:
        return True
    ds = (date_str or "").strip()
    if _uses_date_window(source):
        # App store reviews: require YYYY-MM-DD and apply the window.
        if not DATE_RE.match(ds):
            return False
        if date_from and ds < date_from:
            return False
        if date_to and ds > date_to:
            return False
        return True
    # Other sources: no date-window filtering at all; keep all their dates
    # (date parseability is validated separately by pipeline/check_raw.py).
    return True


def read_rows(path: str | Path) -> list[dict[str, str]]:
    with Path(path).open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        required = {"id", "source", "url", "date", "text"}
        fields = set(reader.fieldnames or [])
        missing = required - fields
        if missing:
            raise ValueError(f"Input CSV missing columns: {sorted(missing)}")
        return [{k: (row.get(k) or "") for k in ["id", "source", "url", "date", "text"]} for row in reader]


def clean_rows(
    rows: list[dict[str, str]],
    *,
    date_from: str | None = None,
    date_to: str | None = None,
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    seen: set[str] = set()
    cleaned: list[dict[str, str]] = []
    report = {
        "rows_in": len(rows),
        "rows_out": 0,
        "dropped_out_of_range": 0,
        "dropped_date_by_source": {},
        "dropped_duplicate": 0,
        "masks": {"email": 0, "phone": 0, "upi": 0},
        "date_from": date_from,
        "date_to": date_to,
        "date_window_sources": sorted(DATE_WINDOW_SOURCES),
    }

    for row in rows:
        if not _in_date_range(row.get("date", ""), date_from, date_to, source=row.get("source", "")):
            report["dropped_out_of_range"] += 1
            src = (row.get("source") or "").strip() or "(empty)"
            report["dropped_date_by_source"][src] = report["dropped_date_by_source"].get(src, 0) + 1
            continue

        norm = normalize_text(row.get("text", ""))
        if norm in seen:
            report["dropped_duplicate"] += 1
            continue
        seen.add(norm)

        masked_text, counts = mask_text(row.get("text", ""))
        for k in report["masks"]:
            report["masks"][k] += counts[k]

        out = dict(row)
        out["text"] = masked_text
        cleaned.append(out)

    report["rows_out"] = len(cleaned)
    return cleaned, report


def write_csv(path: str | Path, rows: list[dict[str, str]]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["id", "source", "url", "date", "text"]
    with p.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in fieldnames})


def main() -> None:
    parser = argparse.ArgumentParser(description="Clean raw CSV: mask PII, filter dates, dedupe.")
    parser.add_argument("--input", required=True, help="Input CSV path")
    parser.add_argument("--output", required=True, help="Output cleaned CSV path")
    parser.add_argument("--report", default="", help="Optional JSON report path")
    parser.add_argument("--date-from", default=None, help="Keep rows with date >= YYYY-MM-DD")
    parser.add_argument("--date-to", default=None, help="Keep rows with date <= YYYY-MM-DD")
    args = parser.parse_args()

    for flag_name, value in [("--date-from", args.date_from), ("--date-to", args.date_to)]:
        if value and not DATE_RE.match(value):
            raise SystemExit(f"{flag_name} must be YYYY-MM-DD, got: {value!r}")

    rows = read_rows(args.input)
    cleaned, report = clean_rows(rows, date_from=args.date_from, date_to=args.date_to)
    write_csv(args.output, cleaned)

    if args.report:
        rp = Path(args.report)
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    print(json.dumps(report, indent=2, ensure_ascii=False))
    print("Date drops by source:")
    for src, n in sorted(report["dropped_date_by_source"].items()):
        print(f"  {src}: {n}")


if __name__ == "__main__":
    main()

import argparse
import csv
import re
from pathlib import Path
from typing import Any

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# flag explicit handles/mentions
HANDLE_RE = re.compile(r"(^|[^A-Za-z0-9_])(u/[A-Za-z0-9_\-]+|@[A-Za-z0-9_]{2,})")
# conservative username-like token (e.g. reddit-style name) - flagged as possible, not certain
USERNAMEISH_RE = re.compile(r"(^|[^A-Za-z0-9_])([A-Za-z][A-Za-z0-9_]{2,20})\s*(said|posted|replied|commented)\b", re.I)

REQUIRED = ["id", "source", "url", "date", "text"]


def read_csv(path: Path) -> tuple[list[dict[str, str]], list[str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fields = [c.strip() for c in (reader.fieldnames or [])]
        rows = []
        for row in reader:
            rows.append({k: (row.get(k) or "") for k in fields})
    return rows, fields


def validate_file(path: Path, *, global_ids: dict[str, str]) -> dict[str, Any]:
    problems: list[str] = []
    rows, fields = read_csv(path)
    missing = [c for c in REQUIRED if c not in fields]
    if missing:
        problems.append(f"{path.name}: missing columns: {missing}")
        # can't validate rows reliably without columns
        return {"file": path.name, "rows": len(rows), "sources": {}, "problems": problems}

    source_counts: dict[str, int] = {}
    for i, row in enumerate(rows, start=2):  # header is line 1
        row_id = (row.get("id") or "").strip()
        source = (row.get("source") or "").strip()
        date = (row.get("date") or "").strip()
        text = row.get("text") or ""
        source_counts[source or "(empty)"] = source_counts.get(source or "(empty)", 0) + 1

        if not row_id:
            problems.append(f"{path.name}:{i} empty id")
        else:
            if row_id in global_ids:
                problems.append(f"{path.name}:{i} duplicate id '{row_id}' (also in {global_ids[row_id]})")
            else:
                global_ids[row_id] = f"{path.name}:{i}"

        if not DATE_RE.match(date):
            problems.append(f"{path.name}:{i} bad date '{date}' (expected YYYY-MM-DD)")

        if not text.strip():
            problems.append(f"{path.name}:{i} empty text")

        if HANDLE_RE.search(text):
            m = HANDLE_RE.search(text)
            problems.append(f"{path.name}:{i} contains mention/handle-like token '{m.group(2)}'")
        # username-ish heuristic (reported as possible)
        m2 = USERNAMEISH_RE.search(text)
        if m2:
            problems.append(f"{path.name}:{i} possible username/name reference '{m2.group(2)} {m2.group(3)}' (review manually)")

    return {"file": path.name, "rows": len(rows), "sources": source_counts, "problems": problems}


def validate_dir(raw_dir: str | Path) -> dict[str, Any]:
    raw = Path(raw_dir)
    files = sorted([p for p in raw.glob("*.csv") if p.is_file()])
    global_ids: dict[str, str] = {}
    file_reports = []
    source_totals: dict[str, int] = {}
    all_problems: list[str] = []
    for path in files:
        rep = validate_file(path, global_ids=global_ids)
        file_reports.append(rep)
        for src, n in rep["sources"].items():
            source_totals[src] = source_totals.get(src, 0) + n
        all_problems.extend(rep["problems"])
    return {
        "files": file_reports,
        "source_totals": dict(sorted(source_totals.items())),
        "total_rows": sum(r["rows"] for r in file_reports),
        "total_problems": len(all_problems),
        "problems": all_problems,
    }


def render_report(report: dict[str, Any]) -> str:
    lines = []
    lines.append(f"RAW VALIDATION: files={len(report['files'])} rows={report['total_rows']} problems={report['total_problems']}")
    lines.append("")
    lines.append("Per file:")
    for f in report["files"]:
        src = ", ".join(f"{k}={v}" for k, v in sorted(f["sources"].items())) or "(no rows)"
        lines.append(f"- {f['file']}: rows={f['rows']} sources=[{src}] problems={len(f['problems'])}")
    lines.append("")
    lines.append("Per source:")
    for src, n in report["source_totals"].items():
        lines.append(f"- {src}: {n}")
    lines.append("")
    lines.append("Problems:")
    if report["problems"]:
        for p in report["problems"]:
            lines.append(f"- {p}")
    else:
        lines.append("- none")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate raw CSV files in data/raw (no modifications).")
    parser.add_argument("--dir", default="data/raw", help="Directory containing raw CSVs")
    args = parser.parse_args()
    report = validate_dir(args.dir)
    print(render_report(report), end="")


if __name__ == "__main__":
    main()

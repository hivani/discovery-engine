"""Compare hand labels with engine tags and write web/quality.json."""
import argparse
import csv
import json
from pathlib import Path

from pipeline.aggregate import load_jsonl


def _bool(v):
    v = str(v).strip().lower()
    if v in {"true", "yes", "y", "1"}:
        return True
    if v in {"false", "no", "n", "0"}:
        return False
    raise ValueError(f"relevant must be yes/no, got {v!r}")


def _ids(v):
    return {p.strip() for p in str(v).replace("|", ";").replace(",", ";").split(";") if p.strip()}


def _engine(row):
    tag = row.get("verified_tag") or {}
    themes = [t["theme_id"] for t in tag.get("themes") or []]
    return {
        "relevant": tag.get("relevant"),
        "main_theme_id": themes[0] if themes else "",
        "all_theme_ids": set(themes),
        "group_type": tag.get("group_type", ""),
        "speaker_role": tag.get("speaker_role", ""),
    }


def evaluate(labels, tagged, known_ids):
    by_id = {r["id"]: r for r in tagged}
    fields = ["relevant", "main_theme_id", "all_theme_ids", "group_type", "speaker_role"]
    matches = {f: 0 for f in fields}
    failures = []
    for lab in labels:
        rid = lab["id"]
        if rid not in by_id:
            raise ValueError(f"{rid}: not in tagged file")
        blank = [f for f in fields if not (lab.get(f) or "").strip()]
        if blank:
            raise ValueError(f"{rid}: unfilled columns {blank}")
        human = {
            "relevant": _bool(lab["relevant"]),
            "main_theme_id": lab["main_theme_id"].strip(),
            "all_theme_ids": _ids(lab["all_theme_ids"]),
            "group_type": lab["group_type"].strip(),
            "speaker_role": lab["speaker_role"].strip(),
        }
        unknown = (human["all_theme_ids"] | {human["main_theme_id"]}) - known_ids
        if unknown:
            raise ValueError(f"{rid}: unknown theme ids {sorted(unknown)}")
        ai = _engine(by_id[rid])
        for f in fields:
            if human[f] == ai[f]:
                matches[f] += 1
            else:
                show = (lambda x: sorted(x) if isinstance(x, set) else x)
                failures.append({"id": rid, "field": f, "human": show(human[f]), "ai": show(ai[f])})
    return {"n": len(labels), "matches": matches, "failures": failures}


def repeatability(runs, ids):
    """Count ids whose relevant flag and theme set are identical in every run."""
    maps = [{r["id"]: _engine(r) for r in run} for run in runs]
    shared = [i for i in ids if all(i in m for m in maps)]
    same = sum(
        all((m[i]["relevant"], m[i]["all_theme_ids"]) == (maps[0][i]["relevant"], maps[0][i]["all_theme_ids"]) for m in maps)
        for i in shared
    )
    return {"runs": len(runs), "items": len(shared), "identical": same}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--labels", default="data/golden/golden_labels.csv")
    ap.add_argument("--tagged", default="data/clean/tagged_verified_v2.jsonl")
    ap.add_argument("--codebook", default="data/codebook.json")
    ap.add_argument("--runs", nargs="*", default=[], help="2+ tagged files from separate uncached runs")
    ap.add_argument("--out", default="web/quality.json")
    args = ap.parse_args()

    with open(args.labels, encoding="utf-8-sig", newline="") as f:
        labels = list(csv.DictReader(f))
    tagged = load_jsonl(args.tagged)
    known = {t["id"] for t in json.loads(Path(args.codebook).read_text(encoding="utf-8"))["themes"]}
    report = evaluate(labels, tagged, known)
    report["dropped_quotes"] = sum((r.get("verify_stats") or {}).get("dropped_quote_not_found", 0) for r in tagged)
    report["repeatability"] = (
        repeatability([load_jsonl(p) for p in args.runs], [l["id"] for l in labels]) if len(args.runs) > 1 else None
    )
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("n", "matches", "dropped_quotes", "repeatability")}, indent=2))


if __name__ == "__main__":
    main()

import argparse
import csv
import json
from collections import Counter
from pathlib import Path
from typing import Any

DEFAULT_TAGGED = Path("data/clean/tagged_verified.jsonl")
DEFAULT_CODEBOOK = Path("data/codebook.json")
DEFAULT_OUT = Path("web/results.json")
DEFAULT_CORRECTIONS = Path("data/corrections.csv")

BREAKDOWNS = {
    "source": "source",
    "tone": "tone",
    "group_type": "group_type",
    "speaker_role": "speaker_role",
}
CORRECTION_FIELDS = {"relevant", "group_type", "speaker_role", "main_theme_id", "all_theme_ids"}



def load_jsonl(path: str | Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with Path(path).open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def load_codebook(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_corrections(path: str | Path) -> list[dict[str, str]]:
    p = Path(path)
    if not p.exists():
        return []
    with p.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fieldnames = [c.strip() for c in (reader.fieldnames or [])]
        required = {"id", "field", "ai_value", "corrected_value", "reason"}
        missing = required - set(fieldnames)
        if missing:
            raise ValueError(f"corrections CSV missing columns: {sorted(missing)}")
        rows = []
        for row in reader:
            clean = {k: (row.get(k) or "").strip() for k in ["id", "field", "ai_value", "corrected_value", "reason"]}
            if all(v == "" for v in clean.values()):
                continue
            rows.append(clean)
        return rows


def _tag_record(row: dict[str, Any]) -> dict[str, Any] | None:
    # Use verified tag when present; only include successfully tagged rows.
    if not row.get("llm_ok"):
        return None
    tag = row.get("verified_tag")
    if not isinstance(tag, dict):
        return None
    return tag


def _theme_ids(tag: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for t in tag.get("themes") or []:
        if isinstance(t, dict):
            tid = t.get("theme_id")
            if isinstance(tid, str) and tid:
                out.append(tid)
    # Count a theme at most once per item.
    return list(dict.fromkeys(out))


def _parse_bool(value: str) -> bool:
    v = value.strip().lower()
    if v in {"true", "1", "yes", "y"}:
        return True
    if v in {"false", "0", "no", "n"}:
        return False
    raise ValueError(f"invalid boolean value: {value!r}")


def _parse_theme_ids(value: str) -> list[str]:
    raw = [p.strip() for p in value.replace("|", ";").split(";")]
    return [p for p in raw if p]


def apply_corrections(
    tagged_rows: list[dict[str, Any]],
    corrections: list[dict[str, str]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Apply corrections on top of tagged rows without mutating the originals.

    Supported fields: relevant, group_type, speaker_role, main_theme_id, all_theme_ids.
    Never deletes rows. For main_theme_id/all_theme_ids, updates verified_tag.themes
    (preserving existing quote/confidence when theme_id is unchanged/known; otherwise
    uses an empty quote so downstream quote checks remain visible).
    """
    by_id: dict[str, dict[str, Any]] = {}
    for row in tagged_rows:
        rid = str(row.get("id", ""))
        copied = json.loads(json.dumps(row))  # deep copy, no mutation of source object
        by_id[rid] = copied

    corrected_row_ids: set[str] = set()
    applied = 0
    warnings: list[str] = []

    def warn(msg: str) -> None:
        warnings.append(msg)
        print(f"WARNING: correction not applied - {msg}")

    for corr in corrections:
        rid = corr.get("id", "")
        field = corr.get("field", "")
        corrected_value = corr.get("corrected_value", "")
        if not rid or not field:
            warn(f"missing id/field in correction row: {corr!r}")
            continue
        if rid not in by_id:
            warn(f"unknown id: {rid}")
            continue
        if field not in CORRECTION_FIELDS:
            warn(f"unsupported field for {rid}: {field}")
            continue
        row = by_id[rid]
        tag = row.get("verified_tag")
        if not isinstance(tag, dict):
            warn(f"no verified_tag for {rid}")
            continue

        try:
            if field == "relevant":
                tag["relevant"] = _parse_bool(corrected_value)
            elif field in {"group_type", "speaker_role"}:
                tag[field] = corrected_value
            elif field in {"main_theme_id", "all_theme_ids"}:
                existing = tag.get("themes") or []
                existing_by_id = {}
                for t in existing:
                    if isinstance(t, dict) and isinstance(t.get("theme_id"), str):
                        existing_by_id.setdefault(t["theme_id"], t)
                if field == "main_theme_id":
                    new_ids = [corrected_value] if corrected_value else []
                else:
                    new_ids = _parse_theme_ids(corrected_value)
                new_themes = []
                for tid in new_ids:
                    if tid in existing_by_id:
                        new_themes.append(existing_by_id[tid])
                    else:
                        new_themes.append({"theme_id": tid, "quote": "", "confidence": 1})
                tag["themes"] = new_themes
            else:
                warn(f"unsupported field for {rid}: {field}")
                continue
        except Exception as e:
            warn(f"{rid} field={field}: {e}")
            continue

        row["verified_tag"] = tag
        corrected_row_ids.add(rid)
        applied += 1

    # preserve original row order
    out_rows = [by_id[str(r.get("id", ""))] for r in tagged_rows]
    report = {
        "corrections_rows": len(corrections),
        "corrections_applied": applied,
        "rows_corrected": len(corrected_row_ids),
        "corrected_ids": sorted(corrected_row_ids),
        "warnings": warnings,
    }
    return out_rows, report


def _pct(n: int, d: int) -> float:
    return round((n / d) * 100, 2) if d else 0.0


def _metric(n: int, d: int) -> dict[str, Any]:
    # Suppress percentages for small cells.
    if d < 5:
        return {
            "count": n,
            "denom": d,
            "percent": None,
            "suppressed": True,
            "label": f"n<5 ({n}/{d})",
        }
    pct = _pct(n, d)
    return {
        "count": n,
        "denom": d,
        "percent": pct,
        "suppressed": False,
        "label": f"at least {n}/{d} ({pct}%)",
    }


def _compute_theme_report(
    relevant_rows: list[dict[str, Any]],
    theme_meta: list[dict[str, Any]],
    per_source_all: dict[str, int],
) -> list[dict[str, Any]]:
    known_ids = [t["id"] for t in theme_meta]
    relevant_total = len(relevant_rows)
    per_source_relevant = Counter(r["row"].get("source", "") or "unknown" for r in relevant_rows)

    breakdown_values: dict[str, list[str]] = {}
    for key, field in BREAKDOWNS.items():
        if key == "source":
            breakdown_values[key] = sorted(per_source_all.keys())
        else:
            vals = {str(r["tag"].get(field, "not_stated")) for r in relevant_rows}
            breakdown_values[key] = sorted(vals)

    theme_rows: dict[str, dict[str, Any]] = {}
    for theme in theme_meta:
        tid = theme["id"]
        overall_ids: set[str] = set()
        by_breakdown: dict[str, Counter] = {k: Counter() for k in BREAKDOWNS}
        for item in relevant_rows:
            row = item["row"]
            tag = item["tag"]
            if tid not in _theme_ids(tag):
                continue
            rid = str(row.get("id", ""))
            overall_ids.add(rid)
            source = row.get("source", "") or "unknown"
            by_breakdown["source"][source] += 1
            by_breakdown["tone"][str(tag.get("tone", "not_stated"))] += 1
            by_breakdown["group_type"][str(tag.get("group_type", "not_stated"))] += 1
            by_breakdown["speaker_role"][str(tag.get("speaker_role", "not_stated"))] += 1

        denom_by_breakdown = {
            "source": per_source_relevant,
            "tone": Counter(str(r["tag"].get("tone", "not_stated")) for r in relevant_rows),
            "group_type": Counter(str(r["tag"].get("group_type", "not_stated")) for r in relevant_rows),
            "speaker_role": Counter(str(r["tag"].get("speaker_role", "not_stated")) for r in relevant_rows),
        }

        breakdown_metrics: dict[str, dict[str, Any]] = {}
        for key, values in breakdown_values.items():
            denom_counter = denom_by_breakdown[key]
            breakdown_metrics[key] = {}
            for value in values:
                n = by_breakdown[key].get(value, 0)
                d = int(denom_counter.get(value, 0))
                breakdown_metrics[key][value] = _metric(n, d)

        source_percents = []
        source_components = {}
        excluded_sources: list[str] = []
        for source in breakdown_values["source"]:
            n = by_breakdown["source"].get(source, 0)
            d = int(per_source_relevant.get(source, 0))
            p = _pct(n, d)
            comp = {"count": n, "denom": d, "percent": p}
            source_components[source] = comp
            if d >= 8:
                source_percents.append(p)
            else:
                comp["excluded"] = "too few"
                excluded_sources.append(f"{source} ({d})")
        pooled_percent = round(sum(source_percents) / len(source_percents), 2) if source_percents else None
        pooled_label = (
            f"at least {pooled_percent}% (pooled, equal weight per source; sources with >=8 relevant items)"
            if pooled_percent is not None else "n/a (no source with >=8 relevant items)"
        )
        if excluded_sources:
            pooled_label += f"; excluded: too few: {', '.join(excluded_sources)}"

        theme_rows[tid] = {
            "theme_id": tid,
            "name": next((t["name"] for t in theme_meta if t["id"] == tid), tid),
            "description": next((t["description"] for t in theme_meta if t["id"] == tid), ""),
            "overall": _metric(len(overall_ids), relevant_total),
            "by_source": breakdown_metrics["source"],
            "by_tone": breakdown_metrics["tone"],
            "by_group_type": breakdown_metrics["group_type"],
            "by_speaker_role": breakdown_metrics["speaker_role"],
            "pooled_equal_weight_per_source": {
                "percent": pooled_percent,
                "label": pooled_label,
                "included_sources": [s for s in breakdown_values["source"] if int(per_source_relevant.get(s, 0)) >= 8],
                "excluded_sources": [s for s in breakdown_values["source"] if int(per_source_relevant.get(s, 0)) < 8],
                "components": source_components,
            },
        }

    ordered_theme_ids = [tid for tid in known_ids if tid in theme_rows]
    for tid in sorted(theme_rows):
        if tid not in ordered_theme_ids:
            ordered_theme_ids.append(tid)
    return [theme_rows[tid] for tid in ordered_theme_ids]


def _collect_relevant_rows(tagged_rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    items_total = len(tagged_rows)
    items_ok = 0
    items_failed = 0
    dropped_quotes = 0
    relevant_rows: list[dict[str, Any]] = []
    sources_all = Counter()
    for row in tagged_rows:
        source = row.get("source", "") or "unknown"
        sources_all[source] += 1
        stats = row.get("verify_stats") or {}
        dropped_quotes += int(stats.get("dropped_quote_not_found", 0) or 0)
        tag = _tag_record(row)
        if tag is None:
            items_failed += 1
            continue
        items_ok += 1
        if tag.get("relevant") is True:
            relevant_rows.append({"row": row, "tag": tag})

    relevant_total = len(relevant_rows)
    per_source_relevant = Counter(r["row"].get("source", "") or "unknown" for r in relevant_rows)
    tone_overall = Counter(str(r["tag"].get("tone", "not_stated")) for r in relevant_rows)
    group_type_overall = Counter(str(r["tag"].get("group_type", "not_stated")) for r in relevant_rows)
    speaker_role_overall = Counter(str(r["tag"].get("speaker_role", "not_stated")) for r in relevant_rows)

    tone_by_source: dict[str, dict[str, Any]] = {}
    for source in sorted(sources_all.keys()):
        denom = int(per_source_relevant.get(source, 0))
        src_rows = [r for r in relevant_rows if (r["row"].get("source", "") or "unknown") == source]
        counts = Counter(str(r["tag"].get("tone", "not_stated")) for r in src_rows)
        tone_by_source[source] = {
            tone: _metric(int(counts.get(tone, 0)), denom)
            for tone in ["complaint", "neutral", "praise"]
        }

    totals = {
        "items_total": items_total,
        "items_tagged_ok": items_ok,
        "items_tag_failed": items_failed,
        "relevant_items": relevant_total,
        "dropped_quotes": dropped_quotes,
        "items_per_source_all": dict(sorted(sources_all.items())),
        "relevant_items_per_source": dict(sorted(per_source_relevant.items())),
        "headline": {
            "group_type_unspecified": _metric(int(group_type_overall.get("unspecified", 0)), relevant_total),
            "speaker_role_not_stated": _metric(int(speaker_role_overall.get("not_stated", 0)), relevant_total),
        },
        "tone_shares": {
            "overall": {tone: _metric(int(tone_overall.get(tone, 0)), relevant_total) for tone in ["complaint", "neutral", "praise"]},
            "by_source": tone_by_source,
        },
    }
    return relevant_rows, totals


def build_report(
    tagged_rows: list[dict[str, Any]],
    codebook: dict[str, Any],
    *,
    corrections: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    theme_meta = []
    for t in codebook.get("themes", []):
        tid = t.get("id")
        if isinstance(tid, str) and tid:
            theme_meta.append(
                {
                    "id": tid,
                    "name": t.get("name", tid),
                    "description": t.get("description", ""),
                }
            )
    relevant_rows, totals = _collect_relevant_rows(tagged_rows)
    ai_only_themes = _compute_theme_report(relevant_rows, theme_meta, totals["items_per_source_all"])

    corrections = corrections or []
    corrected_rows, correction_report = apply_corrections(tagged_rows, corrections)
    corrected_relevant_rows, corrected_totals = _collect_relevant_rows(corrected_rows)
    after_corrections_themes = _compute_theme_report(corrected_relevant_rows, theme_meta, corrected_totals["items_per_source_all"])

    by_id_after = {t["theme_id"]: t for t in after_corrections_themes}
    themes = []
    for t in ai_only_themes:
        merged = dict(t)
        merged["ai_only"] = t["overall"]
        after = by_id_after.get(t["theme_id"], {}).get("overall", _metric(0, corrected_totals["relevant_items"]))
        merged["after_human_corrections"] = after
        themes.append(merged)

    return {
        "meta": {
            "inputs": {
                "tagged_verified": str(DEFAULT_TAGGED),
                "codebook": str(DEFAULT_CODEBOOK),
                "corrections": str(DEFAULT_CORRECTIONS),
            },
            "note": "Counts are 'at least' because the model may miss themes; quote-verified themes only. 'AI only' uses the tagged file named in meta.inputs as-is; 'after human corrections' applies data/corrections.csv on top (file not modified). Pooled equal-weight uses only sources with >=8 relevant items; others listed as excluded (too few). Percentages suppressed as n<5 for cells with denominator < 5.",
        },
        "totals": {
            **totals,
            "rows_corrected": correction_report["rows_corrected"],
        },
        "headline": totals.get("headline", {}),
        "tone_shares": totals.get("tone_shares", {}),
        "corrections": correction_report,
        "themes": themes,
    }


def _format_breakdown(name: str, values: list[str], breakdown: dict[str, Any]) -> list[str]:
    parts = [f"{name}="]
    for v in values:
        m = breakdown.get(v, {"count": 0, "denom": 0, "percent": 0.0})
        parts.append(f"  {v}: at least {m['count']}/{m['denom']} ({m['percent']}%)")
    return parts


def _fmt_metric(m: dict[str, Any]) -> str:
    return m.get("label", f"n<5 ({m.get('count',0)}/{m.get('denom',0)})")


def render_table(report: dict[str, Any]) -> str:
    totals = report["totals"]
    lines: list[str] = []
    lines.append("AGGREGATION (from verified tagged results; tagging unchanged)")
    lines.append(
        f"items_total={totals['items_total']} tagged_ok={totals['items_tagged_ok']} "
        f"tag_failed={totals['items_tag_failed']} relevant={totals['relevant_items']} "
        f"dropped_quotes={totals['dropped_quotes']} rows_corrected={totals.get('rows_corrected', 0)}"
    )
    lines.append("items per source (all): " + ", ".join(f"{k}={v}" for k, v in totals["items_per_source_all"].items()))
    lines.append("relevant items per source: " + ", ".join(f"{k}={v}" for k, v in totals["relevant_items_per_source"].items()))
    corr = report.get("corrections", {})
    if corr:
        lines.append(
            f"corrections: rows_corrected={corr.get('rows_corrected', 0)} "
            f"applied={corr.get('corrections_applied', 0)} warnings={len(corr.get('warnings', []))}"
        )
    lines.append("")
    lines.append("## HEADLINE")
    headline = report.get("headline", totals.get("headline", {}))
    gt = headline.get("group_type_unspecified", {})
    sr = headline.get("speaker_role_not_stated", {})
    if gt:
        lines.append(f"  group_type=unspecified: {_fmt_metric(gt)}")
    if sr:
        lines.append(f"  speaker_role=not_stated: {_fmt_metric(sr)}")
    tone_shares = report.get("tone_shares", totals.get("tone_shares", {}))
    overall_tone = tone_shares.get("overall", {})
    if overall_tone:
        lines.append("  tone (overall): " + ", ".join(f"{k}={_fmt_metric(v)}" for k, v in overall_tone.items()))
        lines.append("  tone (by source):")
        for src, tones in tone_shares.get("by_source", {}).items():
            lines.append(f"    {src}: " + ", ".join(f"{k}={_fmt_metric(v)}" for k, v in tones.items()))
    lines.append("")
    for t in report["themes"]:
        lines.append(f"## {t['theme_id']} — {t['name']}")
        ai = t.get("ai_only", t["overall"])
        ah = t.get("after_human_corrections", t["overall"])
        lines.append(f"  AI only: {_fmt_metric(ai)}")
        lines.append(f"  after human corrections: {_fmt_metric(ah)}")
        p = t["pooled_equal_weight_per_source"]
        comps = ", ".join(
            f"{s}={c['count']}/{c['denom']} ({c['percent']}%){' [excluded: too few]' if c.get('excluded') else ''}" for s, c in p["components"].items()
        )
        lines.append(f"  pooled equal-weight per source (AI only): {p['label']}  [{comps}]")
        for key, label in [("by_source", "by source"), ("by_tone", "by tone"), ("by_group_type", "by group_type"), ("by_speaker_role", "by speaker_role")]:
            b = t[key]
            vals = list(b.keys())
            lines.append(f"  {label} (AI only):")
            for v in vals:
                m = b[v]
                lines.append(f"    {v}: {_fmt_metric(m)}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def write_results(report: dict[str, Any], path: str | Path) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Aggregate verified tagged results into web/results.json and print a table.")
    parser.add_argument("--input", default=str(DEFAULT_TAGGED), help="Verified tagged JSONL")
    parser.add_argument("--codebook", default=str(DEFAULT_CODEBOOK), help="Codebook JSON")
    parser.add_argument("--corrections", default=str(DEFAULT_CORRECTIONS), help="Corrections CSV (applied on top; file not modified)")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="Output JSON path")
    args = parser.parse_args()

    corrections = load_corrections(args.corrections)
    report = build_report(load_jsonl(args.input), load_codebook(args.codebook), corrections=corrections)
    # Record actual input paths used.
    report["meta"]["inputs"] = {"tagged_verified": args.input, "codebook": args.codebook, "corrections": args.corrections}
    write_results(report, args.out)
    print(render_table(report), end="")


if __name__ == "__main__":
    main()

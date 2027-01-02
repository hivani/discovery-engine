"""Summarise the private survey into aggregate-only web/research.json.

Input is a Google-Forms-style CSV with headers such as "In the last 3 months...",
"1. What kind...", ..., "17. In your groups...". The file is gitignored and
never published. Only counts/denominators are written; free-text answers are
reduced to approximate keyword counts and never copied.
"""

import argparse
import csv
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

DEFAULT_INPUT = Path("data/survey/responses.csv")
DEFAULT_OUT = Path("web/research.json")

FAST_LABELS = ("Same day", "1 to 3 days", "4 to 7 days")
SLOW_LABELS = ("8 to 14 days", "15 to 30 days", "More than a month", "Still not fully paid")
UNSURE_LABELS = ("Not sure",)

# Header prefixes the survey is expected to use (kept for documentation/override checking).
KNOWN_PREFIXES = (
    "In the last 3 months",
    *(f"{i}. " for i in range(1, 18)),
)

# Deterministic mapping for the known 17-question Google Form (question number -> role).
# Applied only as a strong bonus when the header's number matches AND the role keywords
# also match; this keeps other numbered forms working via keyword scoring.
NUMBER_ROLE_HINTS: dict[int, str] = {
    1: "group_type",
    2: "group_size",
    8: "outside_payment",
    9: "timeline",
    10: "barriers",
    11: "checked_who_else_paid",
    12: "trust",
    15: "awkward",
    17: "usual_pattern",
}

ROLE_HEADER_KEYWORDS: dict[str, tuple[str, ...]] = {
    "screener": ("in the last 3 months", "shared expenses", "have you shared"),
    "timeline": ("how long", "take", "settle", "days", "within 7"),
    "usual_pattern": ("usually", "pattern", "normally", "how do you and your group", "usually settled", "usually split"),
    "trust": ("trust", "balance", "accurate", "confident"),
    "barriers": ("barrier", "why", "slow", "reason", "held up", "delay", "prevent", "kept it from"),
    "awkward": ("awkward", "comfortable", "hesitant", "ask for money", "feel awkward"),
    "group_type": ("kind of group", "type of group", "which group", "group do you", "group was it"),
    "group_size": ("size", "how many", "people in", "members"),
    "outside_payment": ("outside", "cash", "upi", "bank transfer", "whatsapp", "marked as paid"),
    "checked_who_else_paid": ("checked", "who else", "else paid", "verify", "before paying"),
}

REQUIRED_ROLES = ("screener", "timeline", "usual_pattern", "trust", "barriers", "awkward", "group_type", "group_size", "outside_payment", "checked_who_else_paid")

BARRIER_KEYWORDS: dict[str, tuple[str, ...]] = {
    "no_money_at_that_time": ("no money", "not have money", "short of money", "low on cash", "money at that time"),
    "awkward_to_ask_or_be_asked": ("awkward", "ask", "embarrass", "hesitat"),
    "forgot": ("forgot", "forget", "missed"),
    "dispute_or_unclear_amount": ("dispute", "unclear", "wrong", "not sure about the amount"),
    "too_busy": ("busy", "no time", "hectic"),
}

FREE_TEXT_HEADER_KEYWORDS = ("tell us", "anything else", "explain", "comment", "description", "other", "feedback", "why")


def _metric(n: int, d: int) -> dict[str, Any]:
    if d < 5:
        return {"count": n, "denom": d, "percent": None, "suppressed": True, "label": f"n<5 ({n}/{d})"}
    pct = round((n / d) * 100, 2)
    return {"count": n, "denom": d, "percent": pct, "suppressed": False, "label": f"at least {n}/{d} ({pct}%)"}


def _norm_header(s: str) -> str:
    """Normalize a header for matching: smart quotes -> plain, collapse whitespace, casefold."""
    s = s or ""
    s = s.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    s = s.replace("\u00a0", " ")
    return re.sub(r"\s+", " ", s).strip().casefold()


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("\u00a0", " ").strip().lower())


def _short_label(s: str, max_len: int = 60) -> str:
    """Label for an answer value in aggregate output. Long values are bucketed to avoid publishing text."""
    s = re.sub(r"\s+", " ", (s or "").strip())
    return s if len(s) <= max_len else "other (long answer)"


def _trunc(s: str, max_len: int = 60) -> str:
    s = re.sub(r"\s+", " ", (s or "").replace("\u00a0", " ").strip())
    return s if len(s) <= max_len else s[: max_len - 1] + "…"


def _yes_no(v: str) -> str | None:
    n = _norm(v)
    if n.startswith("yes"):
        return "yes"
    if n.startswith("no"):
        return "no"
    return None


def _timeline_bucket(v: str) -> str | None:
    n = _norm(v)
    for bucket, labels in (("fast", FAST_LABELS), ("slow", SLOW_LABELS), ("unsure", UNSURE_LABELS)):
        for label in labels:
            if _norm(label) in n:
                return bucket
    return None


def _awkward_bucket(v: str) -> str:
    n = _norm(v)
    if n.startswith("yes"):
        return "yes"
    if "sometimes" in n:
        return "sometimes"
    if n.startswith("no"):
        return "no"
    return "other"


def _header_number(header: str) -> int | None:
    """Return the leading question number (e.g. '1. ...' -> 1), else None."""
    m = re.match(r"^(\d+)\.\s*", _norm_header(header))
    return int(m.group(1)) if m else None


def detect_columns(fieldnames: list[str], rows: list[dict[str, str]], overrides: dict[str, str] | None = None) -> tuple[dict[str, str], dict[str, Any]]:
    """Assign semantic roles to CSV headers.

    Matching is case-insensitive, ignores leading/trailing spaces and smart
    quotes, and prefers deterministic question-number + keyword matching
    (screener by "In the last 3 months..." prefix; numbered questions by "N.").
    Returns (assigned, debug) where debug is safe to print (headers truncated).
    """
    overrides = overrides or {}
    fields = [f for f in fieldnames if f]
    values_by_field = {f: [_norm(r.get(f, "")) for r in rows if _norm(r.get(f, ""))] for f in fields}

    assigned: dict[str, str] = {}
    taken: set[str] = set()
    debug: dict[str, Any] = {"headers": [], "matched": {}, "unmatched_roles": []}

    for f in fields:
        n = _norm_header(f)
        debug["headers"].append({
            "header": _short_label(f, 60),
            "number": _header_number(f),
            "screener_prefix": n.startswith("in the last 3 months"),
        })

    # Explicit overrides (by exact header name).
    for role, header in overrides.items():
        if header in fields and header not in taken:
            assigned[role] = header
            taken.add(header)

    # 1) Deterministic screener match.
    if "screener" not in assigned:
        for f in fields:
            if f in taken:
                continue
            if _norm_header(f).startswith("in the last 3 months"):
                assigned["screener"] = f
                taken.add(f)
                break

    def _score(role: str, f: str) -> tuple[int, int, int]:
        """Return (number_bonus, score, kw_hits) for role against header f."""
        low = _norm_header(f)
        num = _header_number(f)
        keywords = ROLE_HEADER_KEYWORDS[role]
        kw_hits = sum(1 for kw in keywords if kw in low)
        score = 2 * kw_hits
        number_bonus = 0
        if num is not None and NUMBER_ROLE_HINTS.get(num) == role and kw_hits > 0:
            number_bonus = 1
            score += 20
        if role == "screener" and low.startswith("in the last 3 months"):
            score += 8
        vals = values_by_field.get(f, [])
        if vals:
            if role == "screener":
                score += round(5 * (sum(1 for v in vals if _yes_no(v) is not None) / len(vals)))
            elif role == "timeline":
                score += sum(1 for v in vals if _timeline_bucket(v) is not None)
            elif role == "awkward":
                score += sum(1 for v in vals if _awkward_bucket(v) != "other")
            elif role in ("outside_payment", "checked_who_else_paid"):
                score += sum(1 for v in vals if _yes_no(v) is not None)
            elif role == "usual_pattern":
                if "usually" in low or "in your groups" in low:
                    score += 3
        return (number_bonus, score, kw_hits)

    # 2) Global best-match assignment (stable): prefer number+keyword matches, then score.
    remaining_roles = [r for r in ROLE_HEADER_KEYWORDS if r not in assigned and r != "screener"]
    # Build all candidate pairs.
    pairs: list[tuple[int, int, int, str, str]] = []
    for role in remaining_roles:
        for f in fields:
            if f in taken:
                continue
            number_bonus, score, kw_hits = _score(role, f)
            if score <= 0 or kw_hits == 0:
                continue
            # (number_bonus, score, -field_index for stability) sortable desc
            pairs.append((number_bonus, score, -fields.index(f), role, f))
    # Greedy global assignment by best pair.
    for number_bonus, score, _neg_idx, role, f in sorted(pairs, reverse=True):
        if role in assigned or f in taken:
            continue
        assigned[role] = f
        taken.add(f)

    # 3) Fallback for any still-missing required role (answer-shape / weak keyword).
    for role, keywords in ROLE_HEADER_KEYWORDS.items():
        if role in assigned:
            continue
        best: tuple[int, int, str] | None = None
        for f in fields:
            if f in taken:
                continue
            number_bonus, score, kw_hits = _score(role, f)
            if score > 0 and (best is None or (number_bonus, score) > (best[0], best[1])):
                best = (number_bonus, score, f)
        if best is not None:
            assigned[role] = best[2]
            taken.add(best[2])

    debug["matched"] = {role: _short_label(header, 60) for role, header in assigned.items()}
    debug["unmatched_roles"] = [role for role in REQUIRED_ROLES if role not in assigned]
    return assigned, debug


def _distribution(values: list[str], denom: int) -> dict[str, dict[str, Any]]:
    c = Counter(_short_label(v) for v in values if _norm(v))
    return {label: _metric(n, denom) for label, n in sorted(c.items(), key=lambda x: (-x[1], x[0]))}


def _crosstab(groups: list[str], buckets: list[str | None], denom_per_group: Counter[str]) -> dict[str, Any]:
    by_group: dict[str, Counter[str]] = defaultdict(Counter)
    for g, b in zip(groups, buckets):
        if b is not None:
            by_group[g][b] += 1
    out: dict[str, Any] = {}
    for g, d in sorted(denom_per_group.items()):
        out[g] = {
            "denom": int(d),
            "fast": _metric(by_group[g]["fast"], int(d)),
            "slow": _metric(by_group[g]["slow"], int(d)),
            "unsure": _metric(by_group[g]["unsure"], int(d)),
        }
    return out


def _free_text_columns(fieldnames: list[str], rows: list[dict[str, str]], assigned: dict[str, str]) -> list[str]:
    reserved = set(assigned.values())
    out = []
    for f in fieldnames:
        if not f or f in reserved:
            continue
        low = f.lower()
        vals = [(r.get(f) or "").strip() for r in rows]
        long_share = sum(1 for v in vals if len(v) > 60) / max(len(vals), 1)
        if any(k in low for k in FREE_TEXT_HEADER_KEYWORDS) or long_share > 0.3:
            out.append(f)
    return out


def summarise_rows(rows: list[dict[str, str]], fieldnames: list[str], overrides: dict[str, str] | None = None) -> dict[str, Any]:
    assigned, debug = detect_columns(fieldnames, rows, overrides)
    screener = assigned.get("screener")
    missing = [r for r in REQUIRED_ROLES if r not in assigned]
    if missing:
        return {
            "status": "error",
            "reason": "required survey columns not matched: " + ", ".join(missing),
            "qualified_n": "pending",
            "missing_roles": missing,
            "matched_roles": {k: _short_label(v, 60) for k, v in assigned.items()},
            "headers_seen": [_short_label(f, 60) for f in fieldnames if f],
        }
    if not screener:
        return {"status": "error", "reason": "screener column not detected", "qualified_n": "pending", "headers_seen": [_short_label(f, 60) for f in fieldnames if f]}
    qualified = [r for r in rows if _norm(r.get(screener, "")).startswith("yes")]
    n = len(qualified)
    if n == 0:
        return {"status": "ok", "qualified_n": 0, "note": "no qualified respondents"}

    def col(role: str, r: dict[str, str]) -> str:
        name = assigned.get(role)
        return (r.get(name, "") if name else "")

    buckets = [_timeline_bucket(col("timeline", r)) for r in qualified]
    fast = sum(1 for b in buckets if b == "fast")
    slow = sum(1 for b in buckets if b == "slow")
    unsure = sum(1 for b in buckets if b == "unsure")
    slow_rows = [r for r in qualified if _timeline_bucket(col("timeline", r)) == "slow"]
    fast_rows = [r for r in qualified if _timeline_bucket(col("timeline", r)) == "fast"]

    # Barriers among slow respondents who actually saw a barriers question.
    barrier_answers = [(r, col("barriers", r).strip()) for r in slow_rows]
    saw_barriers = [(r, a) for r, a in barrier_answers if a]
    barrier_counts = Counter()
    for _, answer in saw_barriers:
        low = _norm(answer)
        matched = False
        for label, keywords in BARRIER_KEYWORDS.items():
            if any(k in low for k in keywords):
                barrier_counts[label] += 1
                matched = True
        if not matched:
            barrier_counts["other"] += 1
    saw_n = len(saw_barriers)

    def awk_summary(subset: list[dict[str, str]], denom: int) -> dict[str, Any]:
        c = Counter(_awkward_bucket(col("awkward", r)) for r in subset)
        return {k: _metric(c.get(k, 0), denom) for k in ("yes", "sometimes", "no")}

    free_cols = _free_text_columns(fieldnames, qualified, assigned)
    free_texts = [(r.get(f) or "") for r in qualified for f in free_cols]
    ft_denom = len(free_texts)
    remind_n = sum(1 for t in free_texts if "remind" in _norm(t))
    notif_n = sum(1 for t in free_texts if "notif" in _norm(t))

    group_sizes = [_short_label(col("group_size", r)) for r in qualified]
    usual_patterns = [_short_label(col("usual_pattern", r)) for r in qualified]

    result: dict[str, Any] = {
        "status": "ok",
        "qualified_n": n,
        "timeline": {
            "fast": _metric(fast, n),
            "slow": _metric(slow, n),
            "unsure": _metric(unsure, n),
            "definitions": {"fast": list(FAST_LABELS), "slow": list(SLOW_LABELS), "unsure": list(UNSURE_LABELS)},
        },
        "usual_pattern": _distribution(usual_patterns, n),
        "trust_distribution": _distribution([col("trust", r) for r in qualified], n),
        "barriers_among_slow": {
            "saw_question": _metric(saw_n, slow),
            "counts": {k: _metric(v, saw_n) for k, v in sorted(barrier_counts.items(), key=lambda x: (-x[1], x[0]))},
            "denom_note": "counts are among slow respondents who answered the barriers question",
        },
        "awkward": {
            "overall": awk_summary(qualified, n),
            "among_fast": awk_summary(fast_rows, fast),
            "among_slow": awk_summary(slow_rows, slow),
        },
        "group_type": _distribution([col("group_type", r) for r in qualified], n),
        "group_size": _distribution(group_sizes, n),
        "speed_by_group_size": _crosstab(group_sizes, buckets, Counter(group_sizes)),
        "speed_by_usual_pattern": _crosstab(usual_patterns, buckets, Counter(usual_patterns)),
        "outside_payment_marked": {
            k: _metric(sum(1 for r in qualified if _yes_no(col("outside_payment", r)) == k), n)
            for k in ("yes", "no")
        },
        "checked_who_else_paid": {
            k: _metric(sum(1 for r in qualified if _yes_no(col("checked_who_else_paid", r)) == k), n)
            for k in ("yes", "no")
        },
        "free_text_keyword_counts": {
            "note": "keyword count, approximate; no free text is published",
            "responses_scanned": ft_denom,
            "mentions_remind": {
                "count": remind_n,
                "denom": ft_denom,
                "label": f"keyword count, approximate: at least {remind_n}/{ft_denom}" + (f" ({round(100*remind_n/ft_denom, 2)}%)" if ft_denom >= 5 else " (n<5)"),
            },
            "mentions_notif": {
                "count": notif_n,
                "denom": ft_denom,
                "label": f"keyword count, approximate: at least {notif_n}/{ft_denom}" + (f" ({round(100*notif_n/ft_denom, 2)}%)" if ft_denom >= 5 else " (n<5)"),
            },
        },
        "free_text_columns_count": len(free_cols),
    }
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Summarise private survey CSV into aggregate-only web/research.json.")
    parser.add_argument("--input", default=str(DEFAULT_INPUT), help="Survey CSV (gitignored)")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="Output JSON path")
    parser.add_argument("--mapping", default="", help="Optional JSON file mapping role -> exact header name")
    args = parser.parse_args()

    overrides = json.loads(Path(args.mapping).read_text(encoding="utf-8")) if args.mapping else {}
    p = Path(args.input)
    if not p.exists():
        out = {"status": "pending", "qualified_n": "pending", "note": f"survey responses file not placed yet: {p}"}
        dest = Path(args.out)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"wrote {dest.name}: status={out.get('status')} qualified_n={out.get('qualified_n', 'pending')}")
        return

    with p.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)
    out = summarise_rows(rows, fieldnames, overrides)

    dest = Path(args.out)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {dest.name}: status={out.get('status')} qualified_n={out.get('qualified_n', 'pending')}")
    if out.get("status") == "ok":
        matched = out.get("_matched_roles") or {}
        # show roles from detection (safe: truncated headers)
        assigned, _debug = detect_columns(fieldnames, rows, overrides)
        print("detected roles: " + ", ".join(f"{k}={_trunc(v, 40)}" for k, v in assigned.items()))
    else:
        missing = out.get("missing_roles") or []
        if missing:
            print("ERROR: unmatched required column(s): " + ", ".join(missing))
        matched = out.get("matched_roles") or {}
        if matched:
            print("matched: " + ", ".join(f"{k}={v}" for k, v in matched.items()))
        seen = out.get("headers_seen") or []
        if seen:
            print("headers seen (truncated):")
            for h in seen:
                print(" - " + h)


if __name__ == "__main__":
    main()

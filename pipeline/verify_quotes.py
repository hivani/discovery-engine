import json
import re
from typing import Any


QUOTE_CHARS = "\u0027\u0022\u2018\u2019\u201a\u201b\u2032\u2035\u201c\u201d\u201e\u201f\u00ab\u00bb\u2033\u2036"
QUOTE_CHARS_MAP = {ch: "" for ch in QUOTE_CHARS}


def normalize_text(text: str) -> str:
    """Normalize for quote matching: casefold, strip quote marks, collapse whitespace."""
    if text is None:
        return ""
    s = str(text)
    # Remove straight, curly and angle quote marks so any quoting style matches.
    s = "".join(QUOTE_CHARS_MAP.get(ch, ch) for ch in s)
    s = s.casefold()
    # Collapse all whitespace (including newlines/tabs) to single spaces.
    s = re.sub(r"\s+", " ", s).strip()
    return s


def quote_in_text(quote: str, text: str) -> bool:
    nq = normalize_text(quote)
    nt = normalize_text(text)
    if not nq:
        return False
    return nq in nt


def verify_item(
    item: dict[str, Any],
    *,
    source_text: str,
    known_theme_ids: set[str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    Verify an LLM-tagged item against the source text.

    - Drops any theme whose quote is not found in source_text (after normalisation).
    - Drops any theme whose theme_id is not in known_theme_ids (when provided).

    Returns (cleaned_item, stats).
    """
    cleaned = dict(item)
    themes = list(cleaned.get("themes") or [])
    kept = []
    dropped_quote = 0
    dropped_unknown_theme = 0

    for theme in themes:
        if not isinstance(theme, dict):
            dropped_quote += 1
            continue
        theme_id = theme.get("theme_id")
        quote = theme.get("quote", "")

        if known_theme_ids is not None and theme_id not in known_theme_ids:
            dropped_unknown_theme += 1
            continue

        if not quote_in_text(str(quote), source_text):
            dropped_quote += 1
            continue

        kept.append(theme)

    cleaned["themes"] = kept
    # If the item was marked relevant but all themes got dropped, keep relevant as-is;
    # downstream can decide. We only enforce quote/theme validity here.
    stats = {
        "themes_in": len(themes),
        "themes_kept": len(kept),
        "dropped_quote_not_found": dropped_quote,
        "dropped_unknown_theme": dropped_unknown_theme,
        "drop_rate": round((len(themes) - len(kept)) / len(themes), 4) if themes else 0.0,
    }
    return cleaned, stats


def verify_items(
    items: list[dict[str, Any]],
    *,
    text_by_id: dict[str, str],
    known_theme_ids: set[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Verify a list of tagged items. Each item must have an 'id' field."""
    cleaned_items = []
    total_in = 0
    total_kept = 0
    total_dropped_quote = 0
    total_dropped_unknown = 0
    missing_text = 0

    for item in items:
        item_id = item.get("id")
        source_text = text_by_id.get(item_id, "")
        if item_id not in text_by_id:
            missing_text += 1
        cleaned, stats = verify_item(item, source_text=source_text, known_theme_ids=known_theme_ids)
        cleaned_items.append(cleaned)
        total_in += stats["themes_in"]
        total_kept += stats["themes_kept"]
        total_dropped_quote += stats["dropped_quote_not_found"]
        total_dropped_unknown += stats["dropped_unknown_theme"]

    summary = {
        "items": len(items),
        "themes_in": total_in,
        "themes_kept": total_kept,
        "dropped_quote_not_found": total_dropped_quote,
        "dropped_unknown_theme": total_dropped_unknown,
        "drop_rate": round((total_in - total_kept) / total_in, 4) if total_in else 0.0,
        "missing_source_text": missing_text,
    }
    return cleaned_items, summary


if __name__ == "__main__":
    # Tiny self-check
    sample = {
        "id": "x1",
        "relevant": True,
        "themes": [
            {"theme_id": "t1", "quote": "I paid for everyone", "confidence": 1},
            {"theme_id": "t2", "quote": "this quote is not there", "confidence": 1},
            {"theme_id": "unknown", "quote": "paid for everyone", "confidence": 1},
        ],
    }
    cleaned, stats = verify_item(
        sample,
        source_text="I   paid   for everyone on the trip.",
        known_theme_ids={"t1", "t2"},
    )
    print(json.dumps({"cleaned": cleaned, "stats": stats}, indent=2))

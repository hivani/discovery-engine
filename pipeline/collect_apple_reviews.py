import argparse
import csv
import json
import time
from pathlib import Path
from typing import Any

import requests

FEED_URL = "https://itunes.apple.com/in/rss/customerreviews/page={page}/id={app_id}/sortby=mostrecent/json"
APP_STORE_URL = "https://apps.apple.com/in/app/id{app_id}"
USER_AGENT = "discovery-engine-collector/1.0 (public Apple RSS feed; no login)"


def _as_text(value: Any) -> str:
    """Apple RSS JSON wraps values as {'label': ...} in many places."""
    if isinstance(value, dict):
        label = value.get("label")
        if label is None:
            return ""
        return str(label)
    if value is None:
        return ""
    return str(value)


def parse_review_entries(feed_json: dict[str, Any]) -> list[dict[str, str]]:
    """Return review dicts (title/body/date/id) from an Apple RSS customerreviews response.

    Does NOT include author/user identifiers.
    """
    feed = feed_json.get("feed") if isinstance(feed_json, dict) else None
    if not isinstance(feed, dict):
        return []
    entries = feed.get("entry")
    if entries is None:
        return []
    if isinstance(entries, dict):
        entries = [entries]
    if not isinstance(entries, list):
        return []

    reviews: list[dict[str, str]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        # The first entry can be app metadata (has im:image/im:price etc, no content).
        content = _as_text(entry.get("content"))
        title = _as_text(entry.get("title"))
        if not content and not title:
            continue
        # Some feeds include a non-review metadata entry with 'im:name' and no 'content'.
        if "content" not in entry and "im:rating" not in entry:
            continue

        review_id = ""
        id_field = entry.get("id")
        if isinstance(id_field, dict):
            review_id = _as_text(id_field)
        else:
            review_id = _as_text(id_field)

        updated = _as_text(entry.get("updated"))
        # Normalize to YYYY-MM-DD.
        date = ""
        if updated:
            # Common format: 2026-03-01T12:34:56-07:00
            date = updated[:10]
        reviews.append(
            {
                "review_id": review_id,
                "title": title.strip(),
                "body": content.strip(),
                "date": date,
            }
        )
    return reviews


def fetch_page(app_id: str, page: int, *, timeout: int = 20) -> tuple[int | None, dict[str, Any] | None, str | None]:
    url = FEED_URL.format(page=page, app_id=app_id)
    try:
        resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
    except Exception as e:
        return None, None, f"request error: {e}"
    if resp.status_code != 200:
        return resp.status_code, None, f"HTTP {resp.status_code}"
    try:
        return resp.status_code, resp.json(), None
    except Exception as e:
        return resp.status_code, None, f"invalid JSON: {e}"


def collect_reviews(app_id: str, *, pages: range = range(1, 11), sleep_s: float = 1.0) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    rows: list[dict[str, str]] = []
    page_reports: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, page in enumerate(pages):
        if i > 0 and sleep_s > 0:
            time.sleep(sleep_s)
        status, payload, err = fetch_page(app_id, page)
        report: dict[str, Any] = {"page": page, "status": status, "error": err, "reviews": 0}
        if err or payload is None:
            page_reports.append(report)
            print(f"[apple] page={page} STOP: {err}")
            break
        reviews = parse_review_entries(payload)
        report["reviews"] = len(reviews)
        page_reports.append(report)
        if not reviews:
            print(f"[apple] page={page} status={status} reviews=0 -> stopping (nothing returned)")
            break
        new = 0
        for r in reviews:
            key = r.get("review_id") or (r.get("date", "") + "|" + r.get("title", "") + "|" + r.get("body", ""))
            if key in seen:
                continue
            seen.add(key)
            rows.append(r)
            new += 1
        print(f"[apple] page={page} status={status} reviews={len(reviews)} new={new}")
        if len(reviews) == 0:
            break
    return rows, page_reports


def write_csv(rows: list[dict[str, str]], *, out_path: str | Path, app_id: str, label: str) -> int:
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["id", "source", "url", "date", "text"]
    url = APP_STORE_URL.format(app_id=app_id)
    with p.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        n = 0
        for idx, r in enumerate(rows, start=1):
            title = (r.get("title") or "").strip()
            body = (r.get("body") or "").strip()
            if title and body:
                text = f"{title}. {body}"
            else:
                text = title or body
            date = (r.get("date") or "").strip()
            # Keep YYYY-MM-DD only.
            if len(date) >= 10:
                date = date[:10]
            w.writerow(
                {
                    "id": f"apple_{label}_{idx}",
                    "source": "Apple App Store",
                    "url": url,
                    "date": date,
                    "text": text,
                }
            )
            n += 1
    return n


def main() -> None:
    parser = argparse.ArgumentParser(description="Collect Apple App Store reviews from the public India RSS feed (no API key, no login).")
    parser.add_argument("--app-id", required=True, help="Numeric App Store app id (e.g. 1234567890)")
    parser.add_argument("--label", required=True, help="Short label used in ids/filename (e.g. gpay)")
    parser.add_argument("--out", default=None, help="Output CSV path (default: data/raw/apple_<label>.csv)")
    parser.add_argument("--pages", type=int, default=10, help="Max pages to fetch (default: 10)")
    parser.add_argument("--sleep", type=float, default=1.0, help="Seconds to wait between requests (default: 1.0)")
    args = parser.parse_args()

    out = args.out or f"data/raw/apple_{args.label}.csv"
    pages = range(1, max(1, args.pages) + 1)
    rows, reports = collect_reviews(args.app_id, pages=pages, sleep_s=args.sleep)
    n = write_csv(rows, out_path=out, app_id=args.app_id, label=args.label)
    print(f"wrote {out} ({n} rows)")
    if not rows:
        print("NOTE: feed returned no review rows. The public customerreviews RSS feed may behave differently now or may be unavailable for this app/storefront.")
    # Summary for the user.
    ok_pages = sum(1 for r in reports if r.get("reviews"))
    print(f"pages_with_reviews={ok_pages} pages_attempted={len(reports)}")


if __name__ == "__main__":
    main()

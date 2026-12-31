import argparse
import csv
import json
import os
import re
from pathlib import Path
from typing import Any

import requests

from pipeline.llm import load_dotenv

YOUTUBE_API = "https://www.googleapis.com/youtube/v3/commentThreads"


def extract_video_id(line: str) -> str | None:
    s = line.strip()
    if not s or s.startswith("#"):
        return None
    # Raw id (common 11-char)
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", s):
        return s
    m = re.search(r"[?&]v=([A-Za-z0-9_-]{11})", s)
    if m:
        return m.group(1)
    m = re.search(r"youtu\.be/([A-Za-z0-9_-]{11})", s)
    if m:
        return m.group(1)
    m = re.search(r"/shorts/([A-Za-z0-9_-]{11})", s)
    if m:
        return m.group(1)
    return None


def read_video_ids(path: str | Path) -> list[str]:
    ids = []
    for raw in Path(path).read_text(encoding="utf-8").splitlines():
        vid = extract_video_id(raw)
        if vid:
            ids.append(vid)
    # de-dupe preserve order
    seen = set()
    out = []
    for v in ids:
        if v not in seen:
            out.append(v)
            seen.add(v)
    return out


def parse_comment_threads(payload: dict[str, Any]) -> tuple[list[dict[str, str]], str | None]:
    """Return (comments, nextPageToken). Each comment has published_at,text."""
    items = payload.get("items") or []
    out: list[dict[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        snippet = (((item.get("snippet") or {}).get("topLevelComment") or {}).get("snippet") or {})
        text = snippet.get("textDisplay") or snippet.get("textOriginal") or ""
        published = snippet.get("publishedAt") or ""
        out.append({"published_at": published, "text": _strip_html(str(text))})
        # replies
        replies = ((item.get("replies") or {}).get("comments") or [])
        for rep in replies:
            if not isinstance(rep, dict):
                continue
            rs = rep.get("snippet") or {}
            rtext = rs.get("textDisplay") or rs.get("textOriginal") or ""
            rpub = rs.get("publishedAt") or ""
            out.append({"published_at": rpub, "text": _strip_html(str(rtext))})
    next_token = payload.get("nextPageToken")
    return out, (str(next_token) if next_token else None)


def _strip_html(text: str) -> str:
    # YouTube may return textDisplay with simple HTML; keep it readable.
    t = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    t = re.sub(r"<[^>]+>", "", t)
    return t.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&#39;", "'").strip()


def fetch_video_comments(video_id: str, *, api_key: str, max_per_video: int = 200) -> tuple[list[dict[str, str]], dict[str, Any]]:
    comments: list[dict[str, str]] = []
    page_token = None
    status_info: dict[str, Any] = {"video_id": video_id, "fetched": 0, "stopped_reason": None}
    while len(comments) < max_per_video:
        params = {
            "part": "snippet,replies",
            "videoId": video_id,
            "maxResults": min(100, max_per_video - len(comments)),
            "textFormat": "plainText",
            "key": api_key,
        }
        if page_token:
            params["pageToken"] = page_token
        try:
            resp = requests.get(YOUTUBE_API, params=params, timeout=30)
        except Exception as e:
            status_info["stopped_reason"] = f"request error: {e}"
            print(f"[youtube] video={video_id} STOP: request error: {e}")
            break
        if resp.status_code != 200:
            # Quota / auth / other errors: stop politely and keep what we have.
            reason = None
            try:
                err = resp.json().get("error", {})
                reason = (err.get("errors") or [{}])[0].get("reason")
                message = err.get("message")
            except Exception:
                message = resp.text[:200]
                reason = None
            status_info["stopped_reason"] = f"HTTP {resp.status_code} reason={reason} message={message}"
            print(f"[youtube] video={video_id} STOP: HTTP {resp.status_code} reason={reason} message={message}")
            break
        payload = resp.json()
        batch, page_token = parse_comment_threads(payload)
        if not batch:
            status_info["stopped_reason"] = status_info["stopped_reason"] or "no more comments"
            break
        comments.extend(batch)
        if not page_token:
            status_info["stopped_reason"] = "no next page"
            break
    # trim to limit
    comments = comments[:max_per_video]
    status_info["fetched"] = len(comments)
    return comments, status_info


def write_csv(rows: list[dict[str, Any]], out_path: str | Path) -> int:
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["id", "source", "url", "date", "text"]
    with p.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for row in rows:
            w.writerow({k: row.get(k, "") for k in fieldnames})
    return len(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description="Collect YouTube top-level comments/replies via official Data API v3 (no login).")
    parser.add_argument("--input", default="config/youtube_videos.txt", help="Text file with one video id or URL per line")
    parser.add_argument("--out", default="data/raw/youtube.csv", help="Output CSV")
    parser.add_argument("--max-per-video", type=int, default=200, help="Max comments+replies per video (default 200)")
    args = parser.parse_args()

    load_dotenv()
    api_key = os.environ.get("YOUTUBE_API_KEY", "").strip()
    if not api_key:
        raise SystemExit("YOUTUBE_API_KEY not set. Add it to .env (do not commit .env).")

    video_ids = read_video_ids(args.input)
    if not video_ids:
        raise SystemExit(f"No video IDs found in {args.input}")

    all_rows: list[dict[str, Any]] = []
    for video_id in video_ids:
        comments, info = fetch_video_comments(video_id, api_key=api_key, max_per_video=args.max_per_video)
        for i, c in enumerate(comments, start=1):
            date = (c.get("published_at") or "")[:10]
            all_rows.append(
                {
                    "id": f"yt_{video_id}_{i}",
                    "source": "YouTube",
                    "url": f"https://www.youtube.com/watch?v={video_id}",
                    "date": date,
                    "text": c.get("text", ""),
                }
            )
        print(f"[youtube] video={video_id} fetched={info['fetched']} reason={info.get('stopped_reason')}")
        reason = str(info.get("stopped_reason") or "")
        if "quota" in reason.lower() or "HTTP 403" in reason or "HTTP 429" in reason:
            print("[youtube] stopping politely (quota/rate/auth error). Keeping rows already collected.")
            break

    n = write_csv(all_rows, args.out)
    print(f"wrote {args.out} ({n} rows from {len({r['url'] for r in all_rows})} videos)")


if __name__ == "__main__":
    main()

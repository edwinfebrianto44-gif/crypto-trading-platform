"""Polite poller to measure publish -> feed-availability delay on reachable feeds.
Every INTERVAL s it does a conditional GET (ETag / If-Modified-Since) per feed, records the first time each
entry id/link is seen and compares with the entry's published time. Items present in the first poll are baseline
(not counted). Output: evidence/feed_poller.jsonl (one line per new item) + evidence/feed_poller_summary.json
Run: venv\\Scripts\\python.exe feed_poller.py <minutes> <interval_s>
"""
from __future__ import annotations

import asyncio
import calendar
import json
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import feedparser
import httpx

UA = "Mozilla/5.0 (compatible; ctp-research/0.1; personal non-commercial research)"
OUT = Path(__file__).parent / "evidence"
FEEDS = {
    "CNBC Indonesia (all)": "https://www.cnbcindonesia.com/rss",
    "CNBC Indonesia market": "https://www.cnbcindonesia.com/market/rss",
    "Antara ekonomi-finansial": "https://www.antaranews.com/rss/ekonomi-finansial.xml",
    "Protos": "https://protos.com/feed/",
    "DL News": "https://www.dlnews.com/arc/outboundfeeds/rss/",
    "SEC press releases": "https://www.sec.gov/news/pressreleases.rss",
    "Fed press_all": "https://www.federalreserve.gov/feeds/press_all.xml",
}


def ts(st):
    return datetime.fromtimestamp(calendar.timegm(st), tz=timezone.utc) if st else None


async def main(minutes: float, interval: int) -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    seen: dict[str, set] = {k: set() for k in FEEDS}
    validators: dict[str, dict] = {k: {} for k in FEEDS}
    stats = {k: {"polls": 0, "not_modified": 0, "errors": 0, "bytes": 0, "new_items": 0} for k in FEEDS}
    delays: dict[str, list] = {k: [] for k in FEEDS}
    log = (OUT / "feed_poller.jsonl").open("a", encoding="utf-8")
    t_end = time.monotonic() + minutes * 60
    first = True
    async with httpx.AsyncClient(headers={"User-Agent": UA}, follow_redirects=True, timeout=25) as c:
        while time.monotonic() < t_end:
            for name, url in FEEDS.items():
                h = {}
                if validators[name].get("etag"):
                    h["If-None-Match"] = validators[name]["etag"]
                if validators[name].get("lm"):
                    h["If-Modified-Since"] = validators[name]["lm"]
                st = stats[name]
                st["polls"] += 1
                try:
                    r = await c.get(url, headers=h)
                except Exception as e:  # noqa: BLE001
                    st["errors"] += 1
                    st["last_error"] = f"{type(e).__name__}"
                    continue
                if r.status_code == 304:
                    st["not_modified"] += 1
                    continue
                if r.status_code != 200:
                    st["errors"] += 1
                    st["last_error"] = f"HTTP {r.status_code}"
                    continue
                st["bytes"] += len(r.content)
                validators[name] = {"etag": r.headers.get("etag"), "lm": r.headers.get("last-modified")}
                now = datetime.now(timezone.utc)
                d = feedparser.parse(r.content)
                for e in d.entries:
                    key = e.get("id") or e.get("link")
                    if not key or key in seen[name]:
                        continue
                    seen[name].add(key)
                    if first:
                        continue
                    pub = ts(e.get("published_parsed") or e.get("updated_parsed"))
                    delay = (now - pub).total_seconds() / 60 if pub else None
                    st["new_items"] += 1
                    if delay is not None:
                        delays[name].append(delay)
                    log.write(json.dumps({"feed": name, "first_seen": now.isoformat(timespec="seconds"),
                                          "published": pub.isoformat() if pub else None,
                                          "delay_min": round(delay, 1) if delay is not None else None,
                                          "title": (e.get("title") or "")[:120]}, ensure_ascii=False) + "\n")
                    log.flush()
            first = False
            summary = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "interval_s": interval,
                       "stats": stats,
                       "delay_min": {k: {"n": len(v), "median": round(statistics.median(v), 1) if v else None,
                                          "min": round(min(v), 1) if v else None, "max": round(max(v), 1) if v else None}
                                     for k, v in delays.items()}}
            (OUT / "feed_poller_summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
            await asyncio.sleep(interval)


if __name__ == "__main__":
    asyncio.run(main(float(sys.argv[1]) if len(sys.argv) > 1 else 60, int(sys.argv[2]) if len(sys.argv) > 2 else 120))

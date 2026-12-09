"""Collect today's real crypto headlines from reachable feeds (1 GET each) for the sentiment tests.
Output: evidence/headlines_today.json  (title, source, published, link)"""
import calendar
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import feedparser
import httpx

UA = "Mozilla/5.0 (compatible; ctp-research/0.1; personal non-commercial research)"
OUT = Path(__file__).parent / "evidence"
SRC = {
    "CoinDesk (FeedBurner)": "https://feeds.feedburner.com/CoinDesk",
    "NewsBTC": "https://www.newsbtc.com/feed/",
    "CryptoBriefing": "https://cryptobriefing.com/feed/",
    "Protos": "https://protos.com/feed/",
    "CNBC Indonesia market": "https://www.cnbcindonesia.com/market/rss",
}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    items = []
    with httpx.Client(headers={"User-Agent": UA}, follow_redirects=True, timeout=30) as c:
        for name, url in SRC.items():
            r = c.get(url)
            d = feedparser.parse(r.content)
            for e in d.entries:
                st = e.get("published_parsed") or e.get("updated_parsed")
                items.append({"source": name, "title": (e.get("title") or "").strip(), "link": e.get("link"),
                              "published": datetime.fromtimestamp(calendar.timegm(st), tz=timezone.utc).isoformat() if st else None,
                              "lang": "id" if "Indonesia" in name else "en"})
            print(name, r.status_code, len(d.entries))
    (OUT / "headlines_today.json").write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
    print("total", len(items))


if __name__ == "__main__":
    main()

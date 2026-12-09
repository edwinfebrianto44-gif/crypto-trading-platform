"""Second pass: feeds discovered on homepages + closer look at stale feeds and official calendars."""
import asyncio
import json
import re
import sys
from pathlib import Path

import feedparser
import httpx

from feeds_test import UA, test_feed

OUT = Path(__file__).parent / "evidence"
EXTRA = [
    ("id", "Kontan /feed", "https://www.kontan.co.id/feed"),
    ("crypto-en", "DL News /rss/", "https://www.dlnews.com/rss/"),
]


async def main():
    sys.stdout.reconfigure(encoding="utf-8")
    out = {}
    async with httpx.AsyncClient(headers={"User-Agent": UA}, follow_redirects=True, timeout=30) as c:
        rc: dict = {}
        for g, n, u in EXTRA:
            out[n] = await test_feed(c, g, n, u, rc)
            print(n, json.dumps(out[n], ensure_ascii=False)[:700])
        # stale-looking feeds: print top-3 entry dates to see ordering
        for n, u in [("rekt.news", "https://rekt.news/rss/feed.xml"), ("DL News arc", "https://www.dlnews.com/arc/outboundfeeds/rss/")]:
            r = await c.get(u)
            d = feedparser.parse(r.content)
            dates = sorted([e.get("published") or e.get("updated") or "" for e in d.entries], reverse=True)[:3]
            out[n + " top dates"] = dates
            print(n, dates)
        # BLS ICS: upcoming CPI events, FOMC page: full 2026 list
        r = await c.get("https://www.bls.gov/schedule/news_release/bls.ics")
        ev = re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", r.text, re.S)
        cpi = []
        for e in ev:
            s = re.search(r"SUMMARY:(.*)", e)
            d = re.search(r"DTSTART[^:]*:(\S+)", e)
            if s and "Consumer Price Index" in s.group(1) and d and d.group(1) >= "20261101":
                cpi.append(d.group(1))
        years = sorted({re.search(r"DTSTART[^:]*:(\d{4})", e).group(1) for e in ev if re.search(r"DTSTART[^:]*:(\d{4})", e)})
        out["bls_ics_upcoming_cpi"] = cpi[:4]
        out["bls_ics_years"] = years
        print("BLS ICS years", years, "upcoming CPI", cpi[:4])
        r = await c.get("https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm")
        blk = r.text.split("2026 FOMC Meetings", 1)[1].split("2025 FOMC Meetings", 1)[0] if "2026 FOMC Meetings" in r.text else ""
        months = re.findall(r'fomc-meeting__month[^>]*>\s*<strong>([^<]+)</strong>.*?fomc-meeting__date[^>]*>([^<]+)<', blk, re.S)
        out["fomc_2026"] = [f"{a.strip()} {b.strip()}" for a, b in months]
        print("FOMC 2026", out["fomc_2026"])
    (OUT / "feeds_extra.json").write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())

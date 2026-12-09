"""Fetch a handful of HTML pages once and list advertised RSS/Atom feeds (link rel=alternate) and rss-looking hrefs."""
import json
import re
import sys
import time
from pathlib import Path

import httpx

UA = "Mozilla/5.0 (compatible; ctp-research/0.1; personal non-commercial research)"
OUT = Path(__file__).parent / "evidence"
PAGES = [
    "https://rekt.news/",
    "https://hacked.slowmist.io/",
    "https://www.kontan.co.id/",
    "https://www.bisnis.com/",
    "https://market.bisnis.com/",
    "https://www.cnbcindonesia.com/cryptocurrency",
    "https://www.bi.go.id/id/default.aspx",
    "https://www.ojk.go.id/id/Default.aspx",
    "https://www.dlnews.com/",
    "https://ofac.treasury.gov/recent-actions",
    "https://www.coinglass.com/",
]


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    res = {}
    with httpx.Client(headers={"User-Agent": UA}, follow_redirects=True, timeout=30) as c:
        for u in PAGES:
            t0 = time.perf_counter()
            try:
                r = c.get(u)
                html = r.text
                alts = re.findall(r'<link[^>]+type="application/(?:rss|atom)\+xml"[^>]*>', html, re.I)
                alt_hrefs = [re.search(r'href="([^"]+)"', a).group(1) for a in alts if re.search(r'href="([^"]+)"', a)]
                rss_like = sorted(set(re.findall(r'href="([^"]*(?:rss|feed)[^"]*)"', html, re.I)))[:25]
                res[u] = {"status": r.status_code, "final_url": str(r.url), "latency_ms": int((time.perf_counter() - t0) * 1000),
                          "alternate_feeds": alt_hrefs[:15], "rss_like_hrefs": rss_like}
            except Exception as e:  # noqa: BLE001
                res[u] = {"error": f"{type(e).__name__}: {str(e)[:160]}"}
            print(u, json.dumps(res[u], ensure_ascii=False)[:900])
    (OUT / "discover_feeds.json").write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()

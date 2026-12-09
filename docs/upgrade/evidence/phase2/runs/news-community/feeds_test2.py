"""Second batch of feeds (macro/general + more crypto incl. Indonesian crypto media). Reuses feeds_test.test_feed.
Outputs evidence/feeds_result2.json / .md"""
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx

from feeds_test import UA, test_feed

OUT = Path(__file__).parent / "evidence"
FEEDS = [
    ("macro-en", "CNBC US top news", "https://www.cnbc.com/id/100003114/device/rss/rss.html"),
    ("macro-en", "CNBC US economy", "https://www.cnbc.com/id/20910258/device/rss/rss.html"),
    ("macro-en", "Bloomberg markets", "https://feeds.bloomberg.com/markets/news.rss"),
    ("macro-en", "WSJ markets", "https://feeds.content.dowjones.io/public/rss/RSSMarketsMain"),
    ("macro-en", "MarketWatch top", "https://feeds.content.dowjones.io/public/rss/mw_topstories"),
    ("macro-en", "Yahoo Finance", "https://finance.yahoo.com/news/rssindex"),
    ("macro-en", "Investing.com news", "https://www.investing.com/rss/news.rss"),
    ("macro-en", "FT home", "https://www.ft.com/rss/home"),
    ("macro-en", "BBC business", "https://feeds.bbci.co.uk/news/business/rss.xml"),
    ("macro-en", "Al Jazeera all", "https://www.aljazeera.com/xml/rss/all.xml"),
    ("crypto-en", "BeInCrypto", "https://beincrypto.com/feed/"),
    ("crypto-en", "Bitcoin.com News", "https://news.bitcoin.com/feed/"),
    ("crypto-en", "NewsBTC", "https://www.newsbtc.com/feed/"),
    ("crypto-en", "Bitcoinist", "https://bitcoinist.com/feed/"),
    ("crypto-en", "U.Today", "https://u.today/rss"),
    ("crypto-en", "CryptoBriefing", "https://cryptobriefing.com/feed/"),
    ("crypto-en", "Ethereum Foundation blog", "https://blog.ethereum.org/feed.xml"),
    ("crypto-en", "CoinDesk feedburner", "https://feeds.feedburner.com/CoinDesk"),
    ("crypto-id", "BeInCrypto Indonesia", "https://id.beincrypto.com/feed/"),
    ("crypto-id", "Blockchainmedia.id", "https://www.blockchainmedia.id/feed/"),
    ("crypto-id", "Coinvestasi", "https://coinvestasi.com/feed"),
    ("crypto-id", "Cointelegraph Indonesia", "https://id.cointelegraph.com/rss"),
    ("official-us", "US Treasury press", "https://home.treasury.gov/system/files/126/ofac.xml"),
    ("official-intl", "BIS press", "https://www.bis.org/doclist/all_pressrels.rss"),
]


async def main():
    sys.stdout.reconfigure(encoding="utf-8")
    rc: dict = {}
    async with httpx.AsyncClient(headers={"User-Agent": UA, "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.8"},
                                 follow_redirects=True, limits=httpx.Limits(max_connections=6)) as c:
        sem = asyncio.Semaphore(5)

        async def run(g, n, u):
            async with sem:
                return await test_feed(c, g, n, u, rc)

        results = await asyncio.gather(*(run(*f) for f in FEEDS))
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (OUT / "feeds_result2.json").write_text(json.dumps({"run_utc": stamp, "results": results}, indent=2, ensure_ascii=False), encoding="utf-8")
    lines = [f"# Feed smoke test batch 2 {stamp}", "", "| group | name | ok | status | latency ms | entries | newest age (min) | items/h | tz | summary len | robots | error |", "|---|---|---|---|---:|---:|---:|---:|---|---:|---|---|"]
    for r in results:
        s = r.get("sample", {})
        lines.append(f"| {r['group']} | {r['name']} | {r.get('ok')} | {r.get('status', '')} | {r.get('latency_ms', '')} | {r.get('entries', '')} | {r.get('newest_age_min', '')} | {r.get('items_per_hour', '')} | {s.get('published_has_tz', '')} | {s.get('summary_len', '')} | {r.get('robots')} | {(r.get('error') or '')[:90]} |")
    (OUT / "feeds_result2.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    asyncio.run(main())

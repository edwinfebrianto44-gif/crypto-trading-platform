"""Smoke test of public RSS/Atom feeds and official sources (one GET per URL, plus robots.txt per host).

Outputs: evidence/feeds_result.json and evidence/feeds_result.md
Run: venv\\Scripts\\python.exe feeds_test.py
"""
from __future__ import annotations

import asyncio
import calendar
import json
import statistics
import time
import urllib.robotparser
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import feedparser
import httpx

UA = "Mozilla/5.0 (compatible; ctp-research/0.1; personal non-commercial research)"
OUT = Path(__file__).parent / "evidence"
OUT.mkdir(exist_ok=True)

FEEDS: list[tuple[str, str, str]] = [
    # (group, name, url)
    ("crypto-en", "CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("crypto-en", "Cointelegraph", "https://cointelegraph.com/rss"),
    ("crypto-en", "The Block", "https://www.theblock.co/rss.xml"),
    ("crypto-en", "Decrypt", "https://decrypt.co/feed"),
    ("crypto-en", "Bitcoin Magazine", "https://bitcoinmagazine.com/.rss/full/"),
    ("crypto-en", "CryptoSlate", "https://cryptoslate.com/feed/"),
    ("crypto-en", "DL News", "https://www.dlnews.com/arc/outboundfeeds/rss/"),
    ("crypto-en", "Blockworks", "https://blockworks.co/feed"),
    ("crypto-en", "The Defiant", "https://thedefiant.io/api/feed"),
    ("crypto-en", "Protos", "https://protos.com/feed/"),
    ("crypto-en", "rekt.news", "https://rekt.news/rss/feed.xml"),
    ("aggregator", "Google News bitcoin (en)", "https://news.google.com/rss/search?q=bitcoin%20when:1d&hl=en-US&gl=US&ceid=US:en"),
    ("aggregator", "Google News kripto (id)", "https://news.google.com/rss/search?q=kripto%20when:1d&hl=id&gl=ID&ceid=ID:id"),
    ("official-us", "Fed press_all", "https://www.federalreserve.gov/feeds/press_all.xml"),
    ("official-us", "Fed press_monetary", "https://www.federalreserve.gov/feeds/press_monetary.xml"),
    ("official-us", "Fed speeches", "https://www.federalreserve.gov/feeds/speeches.xml"),
    ("official-us", "SEC press releases", "https://www.sec.gov/news/pressreleases.rss"),
    ("official-us", "SEC litigation releases", "https://www.sec.gov/enforcement-litigation/litigation-releases/rss"),
    ("official-us", "CFTC general press", "https://www.cftc.gov/RSS/RSSGP/rssgp.xml"),
    ("official-us", "CFTC enforcement press", "https://www.cftc.gov/RSS/RSSENF/rssenf.xml"),
    ("official-us", "OFAC recent actions", "https://ofac.treasury.gov/recent-actions/rss.xml"),
    ("official-us", "BLS latest", "https://www.bls.gov/feed/bls_latest.rss"),
    ("official-us", "BLS CPI", "https://www.bls.gov/feed/cpi.rss"),
    ("official-intl", "ECB press", "https://www.ecb.europa.eu/rss/press.html"),
    ("id", "CNBC Indonesia market", "https://www.cnbcindonesia.com/market/rss"),
    ("id", "CNBC Indonesia news", "https://www.cnbcindonesia.com/news/rss"),
    ("id", "CNBC Indonesia (all)", "https://www.cnbcindonesia.com/rss"),
    ("id", "Kontan investasi", "https://rss.kontan.co.id/news/investasi"),
    ("id", "Kontan keuangan", "https://rss.kontan.co.id/news/keuangan"),
    ("id", "Bisnis.com market", "https://www.bisnis.com/rss/market"),
    ("id", "Antara ekonomi", "https://www.antaranews.com/rss/ekonomi.xml"),
    ("id", "Antara ekonomi-finansial", "https://www.antaranews.com/rss/ekonomi-finansial.xml"),
    ("exchange", "Kraken blog", "https://blog.kraken.com/feed"),
    ("status", "Coinbase status history", "https://status.coinbase.com/history.rss"),
    ("status", "Kraken status history", "https://status.kraken.com/history.rss"),
]


def to_utc(st) -> datetime | None:
    if not st:
        return None
    return datetime.fromtimestamp(calendar.timegm(st), tz=timezone.utc)


def has_tz(raw: str | None) -> bool | None:
    if not raw:
        return None
    raw = raw.strip()
    return raw.endswith(("Z", "GMT", "UTC", "UT")) or raw[-5:-4] in "+-" or raw[-6:-5] in "+-"


async def robots_allowed(client: httpx.AsyncClient, url: str, cache: dict) -> str:
    parts = urlsplit(url)
    base = f"{parts.scheme}://{parts.netloc}"
    if base not in cache:
        rp = urllib.robotparser.RobotFileParser()
        try:
            r = await client.get(base + "/robots.txt", timeout=15)
            if r.status_code == 200:
                rp.parse(r.text.splitlines())
                cache[base] = ("ok", rp)
            else:
                cache[base] = (f"robots HTTP {r.status_code}", None)
        except Exception as e:  # noqa: BLE001
            cache[base] = (f"robots error {type(e).__name__}", None)
    status, rp = cache[base]
    if rp is None:
        return status
    return "allowed" if rp.can_fetch("*", url) else "DISALLOWED for *"


async def test_feed(client: httpx.AsyncClient, group: str, name: str, url: str, robots_cache: dict) -> dict:
    res: dict = {"group": group, "name": name, "url": url}
    res["robots"] = await robots_allowed(client, url, robots_cache)
    t0 = time.perf_counter()
    try:
        r = await client.get(url, timeout=25)
    except Exception as e:  # noqa: BLE001
        res.update(ok=False, error=f"{type(e).__name__}: {str(e)[:160]}", latency_ms=int((time.perf_counter() - t0) * 1000))
        return res
    res["latency_ms"] = int((time.perf_counter() - t0) * 1000)
    res["status"] = r.status_code
    res["final_url"] = str(r.url)
    res["content_type"] = r.headers.get("content-type")
    res["bytes"] = len(r.content)
    res["etag"] = bool(r.headers.get("etag"))
    res["last_modified"] = bool(r.headers.get("last-modified"))
    res["cache_control"] = r.headers.get("cache-control")
    if r.status_code != 200:
        res.update(ok=False, error=f"HTTP {r.status_code}", body_head=r.text[:200])
        return res
    d = feedparser.parse(r.content)
    res["bozo"] = bool(d.bozo)
    if d.bozo:
        res["bozo_exception"] = f"{type(d.bozo_exception).__name__}: {str(d.bozo_exception)[:120]}"
    res["feed_title"] = d.feed.get("title")
    res["entries"] = len(d.entries)
    res["ok"] = len(d.entries) > 0
    if not d.entries:
        res["error"] = "no entries"
        res["body_head"] = r.text[:200]
        return res
    now = datetime.now(timezone.utc)
    times = []
    for e in d.entries:
        t = to_utc(e.get("published_parsed") or e.get("updated_parsed"))
        if t:
            times.append(t)
    e0 = d.entries[0]
    newest = max(times) if times else None
    raw_pub = e0.get("published") or e0.get("updated")
    res["sample"] = {
        "title": (e0.get("title") or "")[:140],
        "link": e0.get("link"),
        "published_raw": raw_pub,
        "published_has_tz": has_tz(raw_pub),
        "summary_len": len(e0.get("summary") or ""),
        "has_content_full": bool(e0.get("content")),
        "tags": [t.get("term") for t in (e0.get("tags") or [])][:6],
        "author": bool(e0.get("author")),
        "guid": bool(e0.get("id")),
    }
    res["entries_with_time"] = len(times)
    if newest:
        res["newest_age_min"] = round((now - newest).total_seconds() / 60, 1)
    if len(times) >= 3:
        ts = sorted(times)
        span_h = (ts[-1] - ts[0]).total_seconds() / 3600
        res["span_hours"] = round(span_h, 1)
        res["items_per_hour"] = round(len(ts) / span_h, 2) if span_h > 0 else None
        gaps = [(b - a).total_seconds() / 60 for a, b in zip(ts, ts[1:])]
        res["median_gap_min"] = round(statistics.median(gaps), 1)
    return res


async def main() -> None:
    robots_cache: dict = {}
    limits = httpx.Limits(max_connections=8)
    async with httpx.AsyncClient(headers={"User-Agent": UA, "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.8"},
                                 follow_redirects=True, limits=limits) as client:
        sem = asyncio.Semaphore(6)

        async def run(g, n, u):
            async with sem:
                return await test_feed(client, g, n, u, robots_cache)

        results = await asyncio.gather(*(run(g, n, u) for g, n, u in FEEDS))
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (OUT / "feeds_result.json").write_text(json.dumps({"run_utc": stamp, "results": results}, indent=2, ensure_ascii=False), encoding="utf-8")
    lines = [f"# Feed smoke test {stamp}", "", "| group | name | ok | status | latency ms | entries | newest age (min) | items/h | tz in date | summary len | full content | robots | error |", "|---|---|---|---|---:|---:|---:|---:|---|---:|---|---|---|"]
    for r in results:
        s = r.get("sample", {})
        lines.append(f"| {r['group']} | {r['name']} | {r.get('ok')} | {r.get('status', '')} | {r.get('latency_ms', '')} | {r.get('entries', '')} | {r.get('newest_age_min', '')} | {r.get('items_per_hour', '')} | {s.get('published_has_tz', '')} | {s.get('summary_len', '')} | {s.get('has_content_full', '')} | {r.get('robots')} | {r.get('error', '')} |")
    (OUT / "feeds_result.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    asyncio.run(main())

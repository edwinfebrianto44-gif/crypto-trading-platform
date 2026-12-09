"""Single-shot tests of free JSON/HTML/ICS sources (aggregators, official calendars, exchanges, community).
At most a few requests per host; GDELT calls are spaced >= 6 s apart (GDELT asks for <= 1 request / 5 s).
Outputs evidence/sources_result.json
"""
from __future__ import annotations

import json
import re
import time
import urllib.robotparser
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx

UA = "Mozilla/5.0 (compatible; ctp-research/0.1; personal non-commercial research)"
REDDIT_UA = "python:ctp-research:v0.1 (personal non-commercial research)"
OUT = Path(__file__).parent / "evidence"
RESULTS: dict = {}
ROBOTS: dict = {}


def robots(c: httpx.Client, url: str, ua: str = "*") -> str:
    p = urlsplit(url)
    base = f"{p.scheme}://{p.netloc}"
    if base not in ROBOTS:
        try:
            r = c.get(base + "/robots.txt", timeout=15)
            if r.status_code == 200:
                rp = urllib.robotparser.RobotFileParser()
                rp.parse(r.text.splitlines())
                ROBOTS[base] = rp
            else:
                ROBOTS[base] = f"robots HTTP {r.status_code}"
        except Exception as e:  # noqa: BLE001
            ROBOTS[base] = f"robots error {type(e).__name__}"
    rp = ROBOTS[base]
    if isinstance(rp, str):
        return rp
    return "allowed" if rp.can_fetch(ua, url) else f"DISALLOWED for {ua}"


def get(c: httpx.Client, key: str, url: str, headers: dict | None = None, check_robots: bool = True, parse=None):
    rec: dict = {"url": url}
    if check_robots:
        rec["robots"] = robots(c, url)
    t0 = time.perf_counter()
    try:
        r = c.get(url, headers=headers, timeout=30)
        rec["latency_ms"] = int((time.perf_counter() - t0) * 1000)
        rec["status"] = r.status_code
        rec["content_type"] = r.headers.get("content-type")
        rec["bytes"] = len(r.content)
        for h in ("x-ratelimit-remaining", "x-ratelimit-used", "x-ratelimit-reset", "retry-after", "cache-control", "age", "last-modified", "etag"):
            if h in r.headers:
                rec.setdefault("headers", {})[h] = r.headers[h]
        if parse and r.status_code == 200:
            try:
                rec["parsed"] = parse(r)
            except Exception as e:  # noqa: BLE001
                rec["parse_error"] = f"{type(e).__name__}: {e}"[:300]
                rec["body_head"] = r.text[:300]
        elif r.status_code != 200:
            rec["body_head"] = r.text[:300]
    except Exception as e:  # noqa: BLE001
        rec["latency_ms"] = int((time.perf_counter() - t0) * 1000)
        rec["error"] = f"{type(e).__name__}: {str(e)[:200]}"
    RESULTS[key] = rec
    print(key, {k: v for k, v in rec.items() if k not in ("parsed",)} | ({"parsed": str(rec.get("parsed"))[:600]} if "parsed" in rec else {}))
    return rec


def gdelt_artlist(r: httpx.Response):
    try:
        j = r.json()
    except Exception:
        return {"not_json": r.text[:300]}
    arts = j.get("articles", [])
    now = datetime.now(timezone.utc)
    seen = [datetime.strptime(a["seendate"], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc) for a in arts if a.get("seendate")]
    langs: dict = {}
    for a in arts:
        langs[a.get("language")] = langs.get(a.get("language"), 0) + 1
    return {"n": len(arts), "fields": sorted(arts[0].keys()) if arts else [],
            "newest_seen_age_min": round((now - max(seen)).total_seconds() / 60, 1) if seen else None,
            "oldest_seen_age_h": round((now - min(seen)).total_seconds() / 3600, 1) if seen else None,
            "langs": langs, "domains_sample": sorted({a.get("domain") for a in arts})[:25],
            "titles_sample": [a.get("title") for a in arts[:8]]}


def gdelt_timeline(r: httpx.Response):
    j = r.json()
    tl = j.get("timeline", [{}])[0].get("data", [])
    return {"points": len(tl), "last5": tl[-5:]}


def fng(r):
    j = r.json()
    return {"data": j.get("data", [])[:3], "metadata": j.get("metadata")}


def ff(r):
    j = r.json()
    hi = [e for e in j if e.get("impact") == "High"]
    usd = [e for e in hi if e.get("country") == "USD"]
    return {"events": len(j), "high": len(hi), "fields": sorted(j[0].keys()) if j else [],
            "usd_high_sample": [(e.get("date"), e.get("title"), e.get("forecast"), e.get("previous")) for e in usd[:8]]}


def fomc(r):
    t = r.text
    years = re.findall(r"(\d{4}) FOMC Meetings", t)
    m = re.search(r"2027 FOMC Meetings(.{0,6000})", t, re.S)
    months = re.findall(r'fomc-meeting__month[^>]*>\s*<strong>([^<]+)</strong>.*?fomc-meeting__date[^>]*>([^<]+)<', m.group(1), re.S) if m else []
    m26 = re.search(r"2026 FOMC Meetings(.{0,6000})", t, re.S)
    months26 = re.findall(r'fomc-meeting__month[^>]*>\s*<strong>([^<]+)</strong>.*?fomc-meeting__date[^>]*>([^<]+)<', m26.group(1), re.S) if m26 else []
    return {"years_listed": years[:6], "2026": [f"{a.strip()} {b.strip()}" for a, b in months26][:10], "2027": [f"{a.strip()} {b.strip()}" for a, b in months][:10]}


def ics(r):
    t = r.text
    ev = re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", t, re.S)
    cpi = []
    for e in ev:
        s = re.search(r"SUMMARY:(.*)", e)
        d = re.search(r"DTSTART[^:]*:(\S+)", e)
        if s and "Consumer Price Index" in s.group(1):
            cpi.append((d.group(1) if d else None, s.group(1).strip()))
    return {"events": len(ev), "cpi_events": cpi[:6], "has_tzid": "TZID" in t}


def first_json(r):
    j = r.json()
    if isinstance(j, list):
        return {"type": "list", "len": len(j), "first": j[0] if j else None}
    return {"type": "dict", "keys": list(j.keys())[:15], "snippet": json.dumps(j)[:500]}


def reddit_json(r):
    j = r.json()
    ch = j.get("data", {}).get("children", [])
    now = time.time()
    ages = [(now - c["data"]["created_utc"]) / 60 for c in ch if "created_utc" in c.get("data", {})]
    return {"n": len(ch), "newest_age_min": round(min(ages), 1) if ages else None,
            "fields_sample": sorted(ch[0]["data"].keys())[:40] if ch else []}


def text_head(r):
    return {"head": re.sub(r"\s+", " ", r.text[:400])}


def html_title(r):
    m = re.search(r"<title[^>]*>(.*?)</title>", r.text, re.S | re.I)
    return {"title": (m.group(1).strip() if m else None), "len": len(r.text)}


def tme(r):
    t = r.text
    msgs = re.findall(r'class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', t, re.S)
    dates = re.findall(r'<time datetime="([^"]+)"', t)
    return {"messages": len(msgs), "last_dates": dates[-3:], "sample": re.sub(r"<[^>]+>", " ", msgs[-1])[:160] if msgs else None}


def bsky_search(r):
    j = r.json()
    posts = j.get("posts", [])
    return {"n": len(posts), "newest": posts[0].get("indexedAt") if posts else None}


def main():
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    with httpx.Client(headers={"User-Agent": UA}, follow_redirects=True) as c:
      try:
        _run(c)
      finally:
        RESULTS["_run_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        RESULTS["_robots_cache"] = {k: (v if isinstance(v, str) else "parsed") for k, v in ROBOTS.items()}
        name = "sources_result_nogdelt.json" if "--skip-gdelt" in sys.argv else "sources_result.json"
        (OUT / name).write_text(json.dumps(RESULTS, indent=2, ensure_ascii=False, default=str), encoding="utf-8")


def _run(c):
    import sys
    # --- GDELT DOC 2.0 (no key). 1 request per >= 5 s.
    g = "https://api.gdeltproject.org/api/v2/doc/doc"
    if "--skip-gdelt" in sys.argv:
        g = None
    if g:
        get(c, "gdelt_artlist_bitcoin_1d", f"{g}?query=bitcoin&mode=artlist&format=json&timespan=1d&maxrecords=75&sort=datedesc", parse=gdelt_artlist)
        time.sleep(6)
        get(c, "gdelt_timelinevolraw_bitcoin_1d", f"{g}?query=bitcoin&mode=timelinevolraw&format=json&timespan=1d", check_robots=False, parse=gdelt_timeline)
        time.sleep(6)
        get(c, "gdelt_artlist_crypto_hack_1d", f"{g}?query=(crypto%20OR%20bitcoin%20OR%20ethereum)%20(hack%20OR%20exploit%20OR%20stolen)&mode=artlist&format=json&timespan=1d&maxrecords=50&sort=datedesc", check_robots=False, parse=gdelt_artlist)
        time.sleep(2)
        get(c, "gdelt_burst_no_wait", f"{g}?query=ethereum&mode=artlist&format=json&timespan=1h&maxrecords=10", check_robots=False, parse=gdelt_artlist)
    # --- Fear & Greed (alternative.me)
    get(c, "alternative_me_fng", "https://api.alternative.me/fng/?limit=3&format=json", parse=fng)
    # --- Economic calendar
    get(c, "forexfactory_thisweek_json", "https://nfs.faireconomy.media/ff_calendar_thisweek.json", parse=ff)
    get(c, "fomc_calendar_page", "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm", parse=fomc)
    get(c, "bls_schedule_ics", "https://www.bls.gov/schedule/news_release/bls.ics", parse=ics)
    get(c, "bi_news_release_page", "https://www.bi.go.id/id/publikasi/ruang-media/news-release/default.aspx", parse=html_title)
    get(c, "ojk_siaran_pers_page", "https://www.ojk.go.id/id/berita-dan-kegiatan/siaran-pers/Default.aspx", parse=html_title)
    # --- Exchanges / crypto data hosts (may be blocked by the dev-PC network filter)
    get(c, "binance_cms_announcements", "https://www.binance.com/bapi/composite/v1/public/cms/article/list/query?type=1&pageNo=1&pageSize=5", parse=first_json)
    get(c, "binance_system_status", "https://api.binance.com/sapi/v1/system/status", check_robots=False, parse=first_json)
    get(c, "indodax_server_time", "https://indodax.com/api/server_time", parse=first_json)
    get(c, "defillama_hacks", "https://api.llama.fi/hacks", parse=first_json)
    get(c, "defillama_emissions", "https://api.llama.fi/emissions", check_robots=False, parse=first_json)
    get(c, "coindesk_data_news_nokey", "https://data-api.coindesk.com/news/v1/article/list?lang=EN&limit=5", parse=first_json)
    get(c, "cryptocompare_minapi_news_nokey", "https://min-api.cryptocompare.com/data/v2/news/?lang=EN", parse=first_json)
    get(c, "cryptopanic_api_public", "https://cryptopanic.com/api/developer/v2/posts/?public=true", parse=first_json)
    # --- Community
    rh = {"User-Agent": REDDIT_UA}
    get(c, "reddit_rss", "https://www.reddit.com/r/CryptoCurrency/.rss", headers=rh, parse=text_head)
    get(c, "reddit_new_json", "https://www.reddit.com/r/CryptoCurrency/new.json?limit=25", headers=rh, check_robots=False, parse=reddit_json)
    get(c, "reddit_old_json", "https://old.reddit.com/r/CryptoCurrency/new.json?limit=25", headers=rh, parse=reddit_json)
    get(c, "bsky_public_searchPosts", "https://public.api.bsky.app/xrpc/app.bsky.feed.searchPosts?q=bitcoin&limit=25&sort=latest", parse=bsky_search)
    get(c, "tme_s_preview_binance_announcements", "https://t.me/s/binance_announcements", parse=tme)
    get(c, "tme_s_preview_whale_alert", "https://t.me/s/whale_alert_io", check_robots=False, parse=tme)



if __name__ == "__main__":
    main()



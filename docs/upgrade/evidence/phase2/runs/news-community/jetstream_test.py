"""Connects to Bluesky Jetstream for N seconds (default 60), filtered on app.bsky.feed.post, and counts
crypto mentions per minute. Uses websockets (same major version as the project). No auth, read-only.
Stores only aggregate counts + a few truncated sample texts (no DIDs/handles).
Run: venv\\Scripts\\python.exe jetstream_test.py 60
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

import websockets

URL = "wss://jetstream2.us-east.bsky.network/subscribe?wantedCollections=app.bsky.feed.post"
OUT = Path(__file__).parent / "evidence"
PATTERNS = {
    "btc": re.compile(r"(?i)(\bbitcoin\b|\bbtc\b|\$btc\b)"),
    "eth": re.compile(r"(?i)(\bethereum\b|\beth\b|\$eth\b)"),
    "crypto_word": re.compile(r"(?i)\b(crypto|cryptocurrency|kripto|memecoin|altcoin)s?\b"),
    "cashtag": re.compile(r"(?<![\w$])\$[A-Za-z]{2,6}\b"),
}


async def main(seconds: int) -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    t_start = time.monotonic()
    t_conn0 = time.perf_counter()
    totals = Counter()
    per_min: dict[int, Counter] = {}
    langs_btc = Counter()
    samples: list[str] = []
    bytes_rx = 0
    lag_ms: list[float] = []
    async with websockets.connect(URL, max_size=2**22, open_timeout=20) as ws:
        connect_ms = int((time.perf_counter() - t_conn0) * 1000)
        while time.monotonic() - t_start < seconds:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=10)
            except asyncio.TimeoutError:
                totals["recv_timeouts"] += 1
                continue
            bytes_rx += len(raw)
            ev = json.loads(raw)
            minute = int((time.monotonic() - t_start) // 60)
            pm = per_min.setdefault(minute, Counter())
            totals["events"] += 1
            if ev.get("kind") != "commit":
                totals[f"kind_{ev.get('kind')}"] += 1
                continue
            c = ev.get("commit", {})
            if c.get("operation") != "create" or c.get("collection") != "app.bsky.feed.post":
                totals[f"op_{c.get('operation')}"] += 1
                continue
            totals["posts_created"] += 1
            pm["posts"] += 1
            if "time_us" in ev:
                lag_ms.append(time.time() * 1000 - ev["time_us"] / 1000)
            rec = c.get("record") or {}
            text = rec.get("text") or ""
            hit = False
            for k, rx in PATTERNS.items():
                if rx.search(text):
                    totals[f"match_{k}"] += 1
                    pm[k] += 1
                    if k in ("btc", "eth", "crypto_word"):
                        hit = True
            if hit:
                totals["match_any_btc_eth_crypto"] += 1
                pm["any"] += 1
                for lang in rec.get("langs") or ["(none)"]:
                    langs_btc[lang] += 1
                if len(samples) < 8:
                    samples.append(re.sub(r"\s+", " ", text)[:100])
    elapsed = time.monotonic() - t_start
    res = {
        "url": URL,
        "seconds": round(elapsed, 1),
        "connect_ms": connect_ms,
        "totals": dict(totals),
        "posts_per_min": round(totals["posts_created"] / (elapsed / 60), 1),
        "btc_eth_crypto_mentions_per_min": round(totals["match_any_btc_eth_crypto"] / (elapsed / 60), 1),
        "btc_mentions_per_min": round(totals["match_btc"] / (elapsed / 60), 1),
        "eth_mentions_per_min": round(totals["match_eth"] / (elapsed / 60), 1),
        "per_minute": {str(k): dict(v) for k, v in per_min.items()},
        "langs_of_matches": dict(langs_btc.most_common(8)),
        "bytes_rx": bytes_rx,
        "mb_per_min": round(bytes_rx / 1e6 / (elapsed / 60), 2),
        "event_lag_ms_median": round(sorted(lag_ms)[len(lag_ms) // 2], 0) if lag_ms else None,
        "samples_truncated": samples,
    }
    (OUT / (sys.argv[2] if len(sys.argv) > 2 else "jetstream_result.json")).write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(res, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 60))


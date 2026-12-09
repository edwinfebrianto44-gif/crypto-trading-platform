"""Test free market-cap ranking sources without any API key. Output: mcap_sources_output.json"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from typing import Any

import httpx

UA = {"User-Agent": "Mozilla/5.0 (ctp-research; personal non-commercial test)"}


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def probe(http: httpx.Client, name: str, url: str, extract, out: dict) -> None:  # type: ignore[no-untyped-def]
    t0 = time.perf_counter()
    entry: dict[str, Any] = {"url": url, "fetched_utc": now()}
    try:
        r = http.get(url)
        entry.update({"status": r.status_code, "seconds": round(time.perf_counter() - t0, 2), "bytes": len(r.content),
                      "ratelimit_headers": {k: v for k, v in r.headers.items() if "limit" in k.lower() or "retry" in k.lower()}})
        if r.status_code == 200:
            try:
                entry.update(extract(r.json()))
            except Exception as exc:  # noqa: BLE001
                entry["parse_error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
                entry["body_head"] = r.text[:300]
        else:
            entry["body_head"] = r.text[:300]
    except Exception as exc:  # noqa: BLE001
        entry["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
    out[name] = entry


def top(rows: list[dict], sym: str, rank: str, cap: str, n: int = 10) -> list:
    return [(r.get(sym), r.get(rank), r.get(cap)) for r in rows[:n]]


def main() -> None:
    out: dict[str, Any] = {"started_utc": now()}
    with httpx.Client(timeout=30.0, headers=UA, follow_redirects=True) as http:
        probe(http, "coingecko_markets", "https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&order=market_cap_desc&per_page=10&page=1",
              lambda j: {"top10": [(x["symbol"], x["market_cap_rank"], x["market_cap"]) for x in j]}, out)
        probe(http, "coinpaprika_tickers", "https://api.coinpaprika.com/v1/tickers",
              lambda j: {"n": len(j), "top10": [(x["symbol"], x["rank"], x["quotes"]["USD"]["market_cap"]) for x in sorted(j, key=lambda x: x["rank"] or 1e9)[:10]],
                         "last_updated_sample": j[0].get("last_updated")}, out)
        probe(http, "coinpaprika_global", "https://api.coinpaprika.com/v1/global", lambda j: {"body": j}, out)
        probe(http, "coincap_v2_assets", "https://api.coincap.io/v2/assets?limit=10",
              lambda j: {"top10": [(x["symbol"], x["rank"], x["marketCapUsd"]) for x in j.get("data", [])]}, out)
        probe(http, "coincap_v3_assets_nokey", "https://rest.coincap.io/v3/assets?limit=10",
              lambda j: {"top10": [(x["symbol"], x["rank"], x["marketCapUsd"]) for x in j.get("data", [])]}, out)
        probe(http, "coinlore_tickers", "https://api.coinlore.net/api/tickers/?start=0&limit=100",
              lambda j: {"n": len(j.get("data", [])), "top10": [(x["symbol"], x["rank"], x["market_cap_usd"]) for x in j["data"][:10]],
                         "info": j.get("info")}, out)
        probe(http, "alternative_me_ticker", "https://api.alternative.me/v2/ticker/?limit=10&structure=array",
              lambda j: {"top10": [(x["symbol"], x["rank"], x["quotes"]["USD"]["market_cap"]) for x in j.get("data", [])],
                         "metadata": j.get("metadata")}, out)
        probe(http, "alternative_me_ticker_idr", "https://api.alternative.me/v2/ticker/1/?convert=IDR",
              lambda j: {"btc_idr": j["data"]["1"]["quotes"].get("IDR"), "metadata": j.get("metadata")}, out)
        probe(http, "coinmarketcap_nokey", "https://pro-api.coinmarketcap.com/v1/cryptocurrency/listings/latest?limit=10",
              lambda j: {"body": str(j)[:300]}, out)
    with open("mcap_sources_output.json", "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2, default=str)
    for k, v in out.items():
        if k == "started_utc":
            continue
        print(k, "->", {kk: vv for kk, vv in v.items() if kk in ("status", "error", "n", "top10", "body_head", "metadata", "btc_idr", "ratelimit_headers", "info")})


if __name__ == "__main__":
    main()

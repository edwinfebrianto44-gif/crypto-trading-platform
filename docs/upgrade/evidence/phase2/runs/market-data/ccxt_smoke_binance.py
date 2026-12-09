"""ccxt smoke test (asyncio): Binance spot via data-api.binance.vision and ccxt.pro via data-stream.binance.vision.

api.binance.com / stream.binance.com are blocked on the dev PC, so the public URLs are overridden to the
market-data-only hosts documented by Binance. Output: ccxt_smoke_binance_output.json
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime

import ccxt.async_support as ccxt_async
import ccxt.pro as ccxt_pro

REST = "https://data-api.binance.vision/api/v3"
WS = "wss://data-stream.binance.vision/ws"


def ts(ms: int | None) -> str | None:
    return datetime.fromtimestamp(ms / 1000, UTC).isoformat(timespec="seconds") if ms else None


async def rest_part(out: dict[str, object]) -> None:
    ex = ccxt_async.binance({"options": {"fetchMarkets": {"types": ["spot"]}, "fetchCurrencies": False}})
    ex.urls["api"]["public"] = REST
    calls: list[str] = []
    original_fetch = ex.fetch

    async def logging_fetch(url, method="GET", headers=None, body=None):  # type: ignore[no-untyped-def]
        calls.append(f"{method} {url.split('?')[0]}")
        return await original_fetch(url, method, headers, body)

    ex.fetch = logging_fetch  # type: ignore[method-assign]
    try:
        t0 = time.perf_counter()
        markets = await ex.load_markets()
        out["load_markets_s"] = round(time.perf_counter() - t0, 2)
        spot_usdt_active = [m for m in markets.values() if m["spot"] and m["quote"] == "USDT" and m["active"]]
        out["markets_total"] = len(markets)
        out["spot_usdt_active"] = len(spot_usdt_active)
        out["idr_markets_active"] = sorted(m["symbol"] for m in markets.values() if m["quote"] == "IDR" and m["active"])
        btc = markets["BTC/USDT"]
        out["unified_market_sample"] = {
            k: btc[k] for k in ("id", "symbol", "base", "quote", "type", "active", "precision", "limits")
        }
        t = await ex.fetch_ticker("BTC/USDT")
        out["fetch_ticker"] = {k: t[k] for k in ("symbol", "datetime", "bid", "ask", "last", "baseVolume", "quoteVolume", "percentage")}
        t2 = await ex.fetch_ticker("USDT/IDR")
        out["fetch_ticker_usdt_idr"] = {k: t2[k] for k in ("symbol", "datetime", "bid", "ask", "last", "quoteVolume")}
        tk = await ex.fetch_tickers(["BTC/USDT", "ETH/USDT", "SOL/USDT"])
        out["fetch_tickers_symbols"] = sorted(tk)
        ob = await ex.fetch_order_book("BTC/USDT", limit=5)
        out["fetch_order_book"] = {"bids": ob["bids"][:3], "asks": ob["asks"][:3], "nonce": ob.get("nonce"), "datetime": ob.get("datetime")}
        ohlcv = await ex.fetch_ohlcv("BTC/USDT", "1m", limit=3)
        out["fetch_ohlcv_1m"] = [[ts(r[0])] + r[1:] for r in ohlcv]
        trades = await ex.fetch_trades("BTC/USDT", limit=3)
        out["fetch_trades"] = [{k: tr[k] for k in ("datetime", "side", "price", "amount", "takerOrMaker")} for tr in trades]
        # Rate limiter: 20 quick ticker calls go through ccxt's built-in throttler (rateLimit=50 ms, cost-weighted)
        t0 = time.perf_counter()
        await asyncio.gather(*(ex.fetch_ticker("ETH/USDT") for _ in range(20)))
        out["20_parallel_fetch_ticker_s"] = round(time.perf_counter() - t0, 2)
        out["rateLimit_ms"] = ex.rateLimit
        out["http_calls"] = calls[:12] + ([f"... {len(calls)} total"] if len(calls) > 12 else [])
        out["last_response_headers_weight"] = (ex.last_response_headers or {}).get("x-mbx-used-weight-1m") or (
            ex.last_response_headers or {}
        ).get("X-MBX-USED-WEIGHT-1M")
    except Exception as exc:  # noqa: BLE001
        out["rest_error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
        out["http_calls"] = calls
    finally:
        await ex.close()


async def ws_part(out: dict[str, object]) -> None:
    ex = ccxt_pro.binance({"options": {"fetchMarkets": {"types": ["spot"]}, "fetchCurrencies": False}})
    ex.urls["api"]["public"] = REST
    ws_urls = ex.urls["api"].get("ws", {})
    out["ccxt_pro_ws_url_default_spot"] = ws_urls.get("spot") if isinstance(ws_urls, dict) else ws_urls
    if isinstance(ws_urls, dict):
        ws_urls["spot"] = WS
    try:
        got = []
        t0 = time.perf_counter()
        for _ in range(3):
            tick = await asyncio.wait_for(ex.watch_ticker("BTC/USDT"), timeout=20)
            got.append({"datetime": tick["datetime"], "last": tick["last"], "bid": tick["bid"], "ask": tick["ask"]})
        out["watch_ticker_3_updates"] = got
        out["watch_ticker_s"] = round(time.perf_counter() - t0, 2)
        ob = await asyncio.wait_for(ex.watch_order_book("BTC/USDT", limit=5), timeout=20)
        out["watch_order_book_top"] = {"bid": ob["bids"][0], "ask": ob["asks"][0]}
    except Exception as exc:  # noqa: BLE001
        out["ws_error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
    finally:
        await ex.close()


async def main() -> None:
    out: dict[str, object] = {"started_utc": datetime.now(UTC).isoformat(timespec="seconds")}
    rest: dict[str, object] = {}
    ws: dict[str, object] = {}
    await rest_part(rest)
    await ws_part(ws)
    out["rest"] = rest
    out["ws"] = ws
    with open("ccxt_smoke_binance_output.json", "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2, default=str)
    print(json.dumps(out, indent=2, default=str))


if __name__ == "__main__":
    import sys

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # aiohttp on Windows
    asyncio.run(main())

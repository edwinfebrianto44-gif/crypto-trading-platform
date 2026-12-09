"""Asset discovery via Binance public market data (data-api.binance.vision).

Counts TRADING spot USDT pairs from exchangeInfo, ranks them by 24h quoteVolume, and shows the effect
of filtering stablecoins / fiat-pegged tokens and leveraged tokens. Output: binance_discovery_output.json
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime

import httpx

BASE = "https://data-api.binance.vision"
# Stablecoins / fiat-pegged bases seen on Binance (USD, EUR, gold). Kept explicit on purpose.
STABLE_BASES = {
    "USDC", "FDUSD", "TUSD", "USDP", "DAI", "BUSD", "PYUSD", "USD1", "USDE", "RLUSD", "BFUSD", "XUSD",
    "EUR", "EURI", "AEUR", "EURC", "USDS", "FRAX", "GUSD", "USTC", "UST", "IDRT", "BIDR", "U", "USDD",
    "PAXG", "XAUT",  # gold-backed: not stable in USD terms but not useful for short-term crypto trading
}
LEVERAGED_SUFFIXES = ("UP", "DOWN", "BULL", "BEAR")


def main() -> None:
    out: dict[str, object] = {"fetched_at_utc": datetime.now(UTC).isoformat(timespec="seconds")}
    with httpx.Client(timeout=30.0, headers={"User-Agent": "ctp-research/0.1"}) as http:
        t0 = time.perf_counter()
        r = http.get(f"{BASE}/api/v3/exchangeInfo", params={"permissions": "SPOT"})
        out["exchangeInfo"] = {
            "status": r.status_code,
            "bytes": len(r.content),
            "seconds": round(time.perf_counter() - t0, 2),
            "x-mbx-used-weight-1m": r.headers.get("x-mbx-used-weight-1m"),
            "server_date_header": r.headers.get("date"),
        }
        info = r.json()
        symbols = info["symbols"]
        usdt = [s for s in symbols if s["quoteAsset"] == "USDT"]
        trading_usdt = [s for s in usdt if s["status"] == "TRADING" and s.get("isSpotTradingAllowed")]
        idr_like = sorted(
            {s["symbol"] for s in symbols if any(q in (s["quoteAsset"], s["baseAsset"]) for q in ("IDR", "IDRT", "BIDR"))}
        )
        idr_trading = sorted(
            s["symbol"]
            for s in symbols
            if s["status"] == "TRADING" and any(q in (s["quoteAsset"], s["baseAsset"]) for q in ("IDR", "IDRT", "BIDR"))
        )
        lev = [s["symbol"] for s in trading_usdt if s["baseAsset"].endswith(LEVERAGED_SUFFIXES) and len(s["baseAsset"]) > 4]
        stable = [s["symbol"] for s in trading_usdt if s["baseAsset"] in STABLE_BASES]
        out["counts"] = {
            "symbols_total_spot_permission": len(symbols),
            "status_breakdown": {st: sum(1 for s in symbols if s["status"] == st) for st in {s["status"] for s in symbols}},
            "usdt_quote_all_status": len(usdt),
            "usdt_trading_spot_allowed": len(trading_usdt),
            "usdt_trading_stable_or_pegged_base": len(stable),
            "usdt_trading_leveraged_like_base": len(lev),
            "idr_related_symbols_any_status": idr_like,
            "idr_related_symbols_trading": idr_trading,
        }
        out["stable_or_pegged_trading_usdt"] = sorted(stable)
        out["leveraged_like_trading_usdt"] = sorted(lev)
        tags = {}
        for s in trading_usdt[:1]:
            tags = {k: s.get(k) for k in ("symbol", "permissions", "permissionSets", "orderTypes", "baseAssetPrecision")}
        out["sample_symbol_fields"] = tags

        t0 = time.perf_counter()
        r2 = http.get(f"{BASE}/api/v3/ticker/24hr")
        out["ticker24hr"] = {
            "status": r2.status_code,
            "bytes": len(r2.content),
            "seconds": round(time.perf_counter() - t0, 2),
            "x-mbx-used-weight-1m": r2.headers.get("x-mbx-used-weight-1m"),
        }
        tick = {t["symbol"]: t for t in r2.json()}
        tradable = {s["symbol"]: s for s in trading_usdt}
        rows = []
        for sym, s in tradable.items():
            t = tick.get(sym)
            if t is None:
                continue
            rows.append(
                {
                    "symbol": sym,
                    "base": s["baseAsset"],
                    "quoteVolume": float(t["quoteVolume"]),
                    "lastPrice": float(t["lastPrice"]),
                    "priceChangePercent": float(t["priceChangePercent"]),
                    "count": int(t["count"]),
                    "bid": float(t["bidPrice"]),
                    "ask": float(t["askPrice"]),
                }
            )
        rows.sort(key=lambda x: x["quoteVolume"], reverse=True)
        filtered = [
            x for x in rows if x["base"] not in STABLE_BASES and not (x["base"].endswith(LEVERAGED_SUFFIXES) and len(x["base"]) > 4)
        ]
        for x in filtered:
            mid = (x["bid"] + x["ask"]) / 2
            x["spread_bps"] = round((x["ask"] - x["bid"]) / mid * 1e4, 2) if mid > 0 and x["ask"] > x["bid"] else None
        out["top20_by_quoteVolume_raw"] = [(x["symbol"], round(x["quoteVolume"])) for x in rows[:20]]
        out["top30_filtered"] = [
            (x["symbol"], round(x["quoteVolume"]), x["spread_bps"], x["count"]) for x in filtered[:30]
        ]
        thresholds = [1e6, 5e6, 1e7, 5e7, 1e8]
        out["filtered_pairs_with_quoteVolume_at_least"] = {
            f"{int(t):,} USDT": sum(1 for x in filtered if x["quoteVolume"] >= t) for t in thresholds
        }
        out["filtered_total"] = len(filtered)

        # Lighter alternative: MINI ticker payload size for comparison
        r3 = http.get(f"{BASE}/api/v3/ticker/24hr", params={"type": "MINI"})
        out["ticker24hr_mini"] = {"status": r3.status_code, "bytes": len(r3.content)}
        # bookTicker for spread on all symbols (weight 4)
        r4 = http.get(f"{BASE}/api/v3/ticker/bookTicker")
        out["bookTicker_all"] = {
            "status": r4.status_code,
            "bytes": len(r4.content),
            "x-mbx-used-weight-1m": r4.headers.get("x-mbx-used-weight-1m"),
        }

    path = "binance_discovery_output.json"
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2)
    print(json.dumps({k: out[k] for k in ("fetched_at_utc", "exchangeInfo", "counts", "ticker24hr", "filtered_total")}, indent=2))
    print("top30_filtered:", out["top30_filtered"])
    print("thresholds:", out["filtered_pairs_with_quoteVolume_at_least"])
    print("stable:", out["stable_or_pegged_trading_usdt"])
    print("leveraged:", out["leveraged_like_trading_usdt"])
    print("mini:", out["ticker24hr_mini"], "book:", out["bookTicker_all"])


if __name__ == "__main__":
    main()

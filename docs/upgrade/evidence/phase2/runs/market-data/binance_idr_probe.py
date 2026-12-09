"""Probe Binance IDR spot pairs (USDTIDR etc.) and odd USDT symbols via data-api.binance.vision.

Output: binance_idr_probe_output.json
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx

BASE = "https://data-api.binance.vision"
IDR_SYMBOLS = ["USDTIDR", "USDCIDR", "BTCIDR", "ETHIDR", "SOLIDR", "XRPIDR", "BNBIDR"]
ODD = ["NVDABUSDT", "SOXLBUSDT", "ANTBUSDT", "SPCXBUSDT", "RWUSDUSDT", "BTCUSDT", "SYRUPUSDT", "BTCUPUSDT"]


def main() -> None:
    out: dict[str, object] = {"fetched_at_utc": datetime.now(UTC).isoformat(timespec="seconds")}
    with httpx.Client(timeout=30.0) as http:
        syms = json.dumps(IDR_SYMBOLS + ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT"], separators=(",", ":"))
        t = http.get(f"{BASE}/api/v3/ticker/24hr", params={"symbols": syms}).json()
        b = http.get(f"{BASE}/api/v3/ticker/bookTicker", params={"symbols": syms}).json()
        tick = {x["symbol"]: x for x in t}
        book = {x["symbol"]: x for x in b}
        rows = {}
        for s in tick:
            bid, ask = float(book[s]["bidPrice"]), float(book[s]["askPrice"])
            mid = (bid + ask) / 2
            rows[s] = {
                "last": float(tick[s]["lastPrice"]),
                "bid": bid,
                "ask": ask,
                "spread_bps": round((ask - bid) / mid * 1e4, 2) if mid else None,
                "quoteVolume24h": round(float(tick[s]["quoteVolume"])),
                "volume24h": float(tick[s]["volume"]),
                "trades24h": int(tick[s]["count"]),
                "closeTime": datetime.fromtimestamp(tick[s]["closeTime"] / 1000, UTC).isoformat(timespec="seconds"),
            }
        out["tickers"] = rows
        # Implied USDT/IDR from cross rates (mid prices)
        implied = {}
        for base in ("BTC", "ETH", "SOL", "XRP", "BNB"):
            i, u = rows.get(f"{base}IDR"), rows.get(f"{base}USDT")
            if i and u:
                implied[base] = round(((i["bid"] + i["ask"]) / 2) / ((u["bid"] + u["ask"]) / 2), 2)
        out["implied_usdt_idr_from_cross_mid"] = implied
        usdt = rows.get("USDTIDR")
        if usdt:
            out["usdtidr_mid"] = round((usdt["bid"] + usdt["ask"]) / 2, 2)

        info = http.get(f"{BASE}/api/v3/exchangeInfo", params={"symbols": json.dumps(ODD + ["USDTIDR"], separators=(",", ":"))})
        if info.status_code == 200:
            fields = {}
            for s in info.json()["symbols"]:
                fields[s["symbol"]] = {
                    k: s.get(k)
                    for k in ("status", "baseAsset", "quoteAsset", "permissionSets", "isSpotTradingAllowed", "isMarginTradingAllowed")
                }
                fields[s["symbol"]]["filters"] = [f["filterType"] for f in s.get("filters", [])]
                fields[s["symbol"]]["other_keys"] = sorted(set(s) - {"filters", "symbol"})
            out["exchangeInfo_odd"] = fields
        else:
            out["exchangeInfo_odd"] = {"status": info.status_code, "body": info.text[:300]}

        # Klines for USDTIDR 1m (last 5) to confirm intraday granularity
        k = http.get(f"{BASE}/api/v3/klines", params={"symbol": "USDTIDR", "interval": "1m", "limit": 5})
        out["usdtidr_klines_1m_last5"] = [
            [datetime.fromtimestamp(r[0] / 1000, UTC).isoformat(timespec="minutes"), r[1], r[2], r[3], r[4], r[5], r[8]]
            for r in k.json()
        ]
        d = http.get(f"{BASE}/api/v3/klines", params={"symbol": "USDTIDR", "interval": "1d", "limit": 1000})
        rows_d = d.json()
        out["usdtidr_daily_history"] = {
            "first_day": datetime.fromtimestamp(rows_d[0][0] / 1000, UTC).date().isoformat() if rows_d else None,
            "days": len(rows_d),
        }

    with open("binance_idr_probe_output.json", "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2)
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()

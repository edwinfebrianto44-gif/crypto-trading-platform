"""Offline parsing test of ccxt.indodax: HTTP is replaced by the sample responses from the official
Indodax Public REST API docs (indodax.com is blocked on the dev PC). Shows which URL ccxt would call and
how it maps the payload to the unified structures. Output: ccxt_indodax_offline_output.json
"""

from __future__ import annotations

import json

import ccxt

PAIRS = [
    {
        "id": "btcidr", "symbol": "BTCIDR", "base_currency": "idr", "traded_currency": "btc",
        "traded_currency_unit": "BTC", "description": "BTC/IDR", "ticker_id": "btc_idr", "volume_precision": 0,
        "price_precision": 1000, "price_round": 8, "pricescale": 1000, "quantity_increment": "0.00000001",
        "trade_min_base_currency": 50000, "trade_min_traded_currency": 0.0001, "has_memo": False,
        "memo_name": False, "trade_fee_percent": 0.3, "trade_fee_percent_taker": 0.3, "trade_fee_percent_maker": 0.1,
        "is_maintenance": 0, "is_market_suspended": 0,
    }
]
TICKER = {"ticker": {"high": "120009000", "low": "116735000", "vol_btc": "218.31103295", "vol_idr": "25831203178",
                     "last": "117136000", "buy": "116938000", "sell": "117136000", "server_time": 1571206340}}
DEPTH = {"buy": [[116938000, "0.5"], [116900000, "1.2"]], "sell": [[117136000, "0.3"], [117200000, "2.0"]]}
TRADES = [{"date": "1571207255", "price": "117136000", "amount": "0.0123", "tid": "1623490", "type": "sell"},
          {"date": "1571207236", "price": "117100000", "amount": "0.0200", "tid": "1623489", "type": "buy"}]
OHLC = [{"Time": 1699328700, "Open": 117000000, "High": 117200000, "Low": 116900000, "Close": 117136000,
         "Volume": "1.23400000"}]

calls: list[str] = []


def fake_fetch(url, method="GET", headers=None, body=None):  # type: ignore[no-untyped-def]
    calls.append(f"{method} {url}")
    path = url.split("indodax.com", 1)[-1]
    if path.startswith("/api/pairs"):
        return PAIRS
    if path.startswith("/api/ticker_all"):
        return {"tickers": {"btc_idr": TICKER["ticker"]}}
    if path.startswith("/api/ticker/"):
        return TICKER
    if path.startswith("/api/depth/"):
        return DEPTH
    if path.startswith("/api/trades/"):
        return TRADES
    if path.startswith("/tradingview/history_v2"):
        return OHLC
    raise AssertionError(f"unexpected url {url}")


def main() -> None:
    ex = ccxt.indodax()
    ex.fetch = fake_fetch  # type: ignore[method-assign]
    out: dict[str, object] = {"ccxt_version": ccxt.__version__}
    markets = ex.load_markets()
    m = markets["BTC/IDR"]
    out["market"] = {k: m.get(k) for k in ("id", "symbol", "base", "quote", "active", "taker", "maker", "precision", "limits")}
    t = ex.fetch_ticker("BTC/IDR")
    out["ticker"] = {k: t[k] for k in ("symbol", "timestamp", "bid", "ask", "last", "high", "low", "baseVolume", "quoteVolume")}
    ob = ex.fetch_order_book("BTC/IDR")
    out["order_book"] = {"bids": ob["bids"], "asks": ob["asks"]}
    tr = ex.fetch_trades("BTC/IDR")
    out["trades"] = [{k: x[k] for k in ("id", "timestamp", "side", "price", "amount", "cost")} for x in tr]
    o = ex.fetch_ohlcv("BTC/IDR", "1m", since=1699328700000, limit=1)
    out["ohlcv"] = o
    try:
        ex.fetch_ohlcv("BTC/IDR", "5m", limit=1)
        out["ohlcv_5m"] = "accepted"
    except Exception as exc:  # noqa: BLE001
        out["ohlcv_5m"] = f"{type(exc).__name__}: {str(exc)[:160]}"
    tks = ex.fetch_tickers()
    out["fetch_tickers_symbols"] = sorted(tks)
    out["urls_called"] = calls
    with open("ccxt_indodax_offline_output.json", "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2, default=str)
    print(json.dumps(out, indent=2, default=str))


if __name__ == "__main__":
    main()

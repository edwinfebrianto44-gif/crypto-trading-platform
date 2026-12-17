"""Regenerate the Binance fixtures of tests/unit/test_universe_*.py (not run by the test suite).

The fixtures are trimmed copies of one recording of Binance's public market-data API
(``https://data-api.binance.vision``, recorded 2026-12-15 01:09 UTC, see README.md):

    python backend/tests/unit/data/universe/make_fixtures.py --fetch RAW_DIR   # record once (weight ~230)
    python backend/tests/unit/data/universe/make_fixtures.py RAW_DIR           # trim RAW_DIR into this folder

``--fetch`` stores the full ``exchangeInfo`` (about 18 MB), ``ticker/24hr`` and ``ticker/bookTicker``
responses and the first daily kline (``klines?interval=1d&startTime=0&limit=1``) of every TRADING USDT pair
with at least US$5 million 24 h quote volume. Trimming keeps the symbols in ``SYMBOLS`` only; from each
``exchangeInfo`` entry it drops ``filters`` and the ``TRD_GRP_*`` names in ``permissionSets`` (size),
everything else is unchanged.
A new recording changes volumes, spreads and ranks, so the expectations in the tests must be updated with it.
The Indodax ``ticker_all`` fixture is written by hand (the host is blocked on the dev PC), see README.md.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

import httpx

BASE = "https://data-api.binance.vision"
KLINE_MIN_QUOTE_VOLUME = 5_000_000.0

SYMBOLS: dict[str, tuple[str, ...]] = {
    # Pass every filter with the default rules (volume >= US$10 M, spread <= 10 bps, listed >= 30 days).
    "pass": (
        "BTCUSDT",
        "ETHUSDT",
        "SOLUSDT",
        "ZECUSDT",
        "XRPUSDT",
        "HYPEUSDT",
        "EDENUSDT",
        "NEARUSDT",
        "BNBUSDT",
        "INITUSDT",
        "DOGEUSDT",
        "STRKUSDT",
        "TRXUSDT",
        "MIRAUSDT",
        "UNIUSDT",
        "LTCUSDT",
        "TAOUSDT",
        "LINKUSDT",
        "SAPIENUSDT",
        "SUIUSDT",
        "ADAUSDT",
        "WLDUSDT",
    ),
    # Volume above the minimum, spread above 10 bps (ENA: 10.12 bps, just above).
    "spread": ("TRUMPUSDT", "ENAUSDT", "PEPEUSDT"),
    # Below US$10 M; PREDICT and MON were listed less than 30 days before the recording.
    "volume": (
        "PREDICTUSDT",
        "MONUSDT",
        "AVAXUSDT",
        "ALGOUSDT",
        "BTTCUSDT",
        "JUPUSDT",
        "SYRUPUSDT",
        "1000CHEEMSUSDT",
    ),
    "stable_or_pegged": (
        "USDCUSDT",
        "USD1USDT",
        "RLUSDUSDT",
        "UUSDT",
        "XUSDUSDT",
        "FDUSDUSDT",
        "USDEUSDT",
        "TUSDUSDT",
        "EURUSDT",
        "EURIUSDT",
        "PAXGUSDT",
        "XAUTUSDT",
        "WBTCUSDT",
        "WBETHUSDT",
        "BNSOLUSDT",
    ),
    # Tokenized stocks and ETFs; XIAOMIB has other permission groups than the rest, USDEB looks like a
    # stablecoin.
    "stock_token": (
        "NVDABUSDT",
        "SOXLBUSDT",
        "ANTBUSDT",
        "SPCXBUSDT",
        "MSTRBUSDT",
        "GOOGLBUSDT",
        "EWYBUSDT",
        "USDEBUSDT",
        "XIAOMIBUSDT",
    ),
    # Leveraged tokens, all delisted (status BREAK) since 2024.
    "leveraged": ("BTCUPUSDT", "BTCDOWNUSDT", "ETHUPUSDT", "BNBBULLUSDT", "XRPBEARUSDT", "BULLUSDT"),
    "break": ("BUSDUSDT", "USDPUSDT"),
    # Base assets that are no valid asset symbol (2-15 of A-Z, 0-9).
    "symbol": ("\u5e01\u5b89\u4eba\u751fUSDT", "SUSDT"),
    "other_quote": ("ETHBTC", "BTCFDUSD", "BTCUSDC"),
}
# In ticker/24hr and bookTicker, but not in exchangeInfo.
TICKER_ONLY = ("NBTUSDT",)


def fetch(raw: Path) -> None:
    raw.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=60.0, headers={"User-Agent": "ctp-research/0.1"}) as http:
        bodies: dict[str, Any] = {}
        for name, path in (
            ("exchange_info", "/api/v3/exchangeInfo"),
            ("ticker_24hr", "/api/v3/ticker/24hr"),
            ("book_ticker", "/api/v3/ticker/bookTicker"),
        ):
            response = http.get(f"{BASE}{path}")
            response.raise_for_status()
            (raw / f"{name}.json").write_bytes(response.content)
            bodies[name] = response.json()
        volume = {row["symbol"]: float(row["quoteVolume"]) for row in bodies["ticker_24hr"]}
        klines: dict[str, Any] = {}
        for entry in bodies["exchange_info"]["symbols"]:
            symbol = entry["symbol"]
            if entry["quoteAsset"] != "USDT" or entry["status"] != "TRADING":
                continue
            if volume.get(symbol, 0.0) < KLINE_MIN_QUOTE_VOLUME:
                continue
            params: dict[str, str | int] = {"symbol": symbol, "interval": "1d", "startTime": 0, "limit": 1}
            response = http.get(f"{BASE}/api/v3/klines", params=params)
            response.raise_for_status()
            klines[symbol] = {"body": response.json()}
            time.sleep(0.2)
        (raw / "first_klines.json").write_text(json.dumps(klines, indent=1), encoding="utf-8")


def trim(raw: Path, target: Path) -> None:
    info = json.loads((raw / "exchange_info.json").read_bytes())
    tickers = json.loads((raw / "ticker_24hr.json").read_bytes())
    books = json.loads((raw / "book_ticker.json").read_bytes())
    klines = json.loads((raw / "first_klines.json").read_bytes())
    wanted = [symbol for group in SYMBOLS.values() for symbol in group]
    by_symbol = {entry["symbol"]: entry for entry in info["symbols"]}
    missing = [symbol for symbol in wanted if symbol not in by_symbol]
    if missing:
        raise SystemExit(f"not in exchangeInfo: {', '.join(missing)}")
    entries = []
    for symbol in wanted:
        entry = {key: value for key, value in by_symbol[symbol].items() if key != "filters"}
        entry["permissionSets"] = [
            [name for name in names if not name.startswith("TRD_GRP_")] for names in entry["permissionSets"]
        ]
        entries.append(entry)
    trimmed_info = {key: value for key, value in info.items() if key != "symbols"} | {"symbols": entries}
    rows = set(wanted) | set(TICKER_ONLY)
    trimmed_tickers = [row for row in tickers if row["symbol"] in rows]
    trimmed_books = [row for row in books if row["symbol"] in rows]
    trimmed_klines = {symbol: klines[symbol]["body"] for symbol in wanted if symbol in klines}
    outputs = {
        "binance_exchange_info.json": trimmed_info,
        "binance_ticker_24hr.json": trimmed_tickers,
        "binance_book_ticker.json": trimmed_books,
        "binance_first_klines.json": trimmed_klines,
    }
    for name, payload in outputs.items():
        text = json.dumps(payload, indent=1) + "\n"
        (target / name).write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {name}: {len(text.encode()):,} bytes")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("raw", type=Path, help="folder with the full recorded responses")
    parser.add_argument("--fetch", action="store_true", help="record the responses into RAW first")
    args = parser.parse_args()
    if args.fetch:
        fetch(args.raw)
    trim(args.raw, Path(__file__).parent)


if __name__ == "__main__":
    main()

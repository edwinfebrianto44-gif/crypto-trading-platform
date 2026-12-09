"""Download and verify the historical datasets used by the Phase 2 experiments.

Source: Binance public bulk data (data.binance.vision), spot monthly klines + .CHECKSUM.
Usage:  python docs/upgrade/evidence/phase2/fetch_klines.py   (stdlib only)
Writes results/datasets.md.
"""

from __future__ import annotations

from common import DATA_DIR, load_ohlcv, monthly_klines, save_text, utc

DATASETS = [
    ("BTCUSDT", "1h", ["2026-08", "2026-09", "2026-10", "2026-11"]),
    *[(s, "15m", ["2026-09", "2026-10", "2026-11"]) for s in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT")],
]
STEP_MS = {"15m": 900_000, "1h": 3_600_000}


def main() -> None:
    lines = [
        "# Dataset Phase 2 (Binance spot monthly klines, data.binance.vision)",
        "",
        f"Cache lokal: `{DATA_DIR}` (di luar repo). Setiap zip dicek SHA-256 terhadap file `.CHECKSUM`.",
        "",
        "| Simbol | TF | Bulan | Baris | Candle pertama (UTC) | Candle terakhir (UTC) | Unit open_time | Celah | SHA-256 |",
        "|---|---|---|---:|---|---|---|---:|---|",
    ]
    for symbol, interval, months in DATASETS:
        raw_first = monthly_klines(symbol, interval, months[0])[0][0]
        unit = "mikrodetik (16 digit)" if len(raw_first) >= 16 else "milidetik (13 digit)"
        data = load_ohlcv(symbol, interval, months)
        t = data["time_ms"]
        gaps = sum(1 for a, b in zip(t, t[1:], strict=False) if b - a != STEP_MS[interval])
        lines.append(
            f"| {symbol} | {interval} | {months[0]}..{months[-1]} | {len(t)} | {utc(t[0])} | {utc(t[-1])} "
            f"| {unit} | {gaps} | cocok |"
        )
        print(lines[-1], flush=True)
    lines += [
        "",
        "Kolom CSV (tanpa header): open_time, open, high, low, close, volume, close_time, quote_volume,",
        "trades, taker_buy_base_volume, taker_buy_quote_volume, ignore.",
    ]
    save_text("datasets.md", "\n".join(lines) + "\n")


if __name__ == "__main__":
    main()

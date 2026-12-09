"""yfinance smoke test: USD/IDR (IDR=X) intraday and daily, plus BTC-USD for comparison.

Output: yfinance_smoke_output.json
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime

import yfinance as yf


def frame_summary(df):  # type: ignore[no-untyped-def]
    if df is None or len(df) == 0:
        return {"rows": 0}
    last = df.tail(1)
    idx = last.index[0]
    return {
        "rows": int(len(df)),
        "first": str(df.index[0]),
        "last": str(idx),
        "last_close": float(last["Close"].iloc[0]),
        "columns": [str(c) for c in df.columns],
    }


def main() -> None:
    out: dict[str, object] = {"yfinance": yf.__version__, "started_utc": datetime.now(UTC).isoformat(timespec="seconds")}
    cases = [("IDR=X", "1d", "1m"), ("IDR=X", "5d", "5m"), ("IDR=X", "1mo", "1h"), ("IDR=X", "1mo", "1d"), ("BTC-USD", "1d", "1m")]
    for sym, period, interval in cases:
        key = f"{sym} period={period} interval={interval}"
        t0 = time.perf_counter()
        try:
            df = yf.Ticker(sym).history(period=period, interval=interval, raise_errors=True)
            out[key] = frame_summary(df) | {"seconds": round(time.perf_counter() - t0, 2)}
        except Exception as exc:  # noqa: BLE001
            out[key] = {"error": f"{type(exc).__name__}: {str(exc)[:300]}", "seconds": round(time.perf_counter() - t0, 2)}
        time.sleep(1.0)
    try:
        fi = yf.Ticker("IDR=X").fast_info
        out["IDR=X fast_info"] = {"last_price": fi.get("lastPrice"), "currency": fi.get("currency"), "exchange": fi.get("exchange")}
    except Exception as exc:  # noqa: BLE001
        out["IDR=X fast_info"] = {"error": f"{type(exc).__name__}: {str(exc)[:300]}"}
    with open("yfinance_smoke_output.json", "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2, default=str)
    print(json.dumps(out, indent=2, default=str))


if __name__ == "__main__":
    main()

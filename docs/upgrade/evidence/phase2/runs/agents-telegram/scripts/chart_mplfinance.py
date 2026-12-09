"""Same chart with mplfinance 0.12.10b0 (needs pandas). Reports import errors instead of crashing."""

from __future__ import annotations

import io
import json
import os
import sys
import time
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import chart_common as cc  # noqa: E402

t0 = time.perf_counter()
try:
    import matplotlib

    matplotlib.use("Agg")
    import mplfinance as mpf
    import pandas as pd
except Exception as exc:  # noqa: BLE001
    print(json.dumps({"lib": "mplfinance", "import_error": f"{type(exc).__name__}: {exc}"}))
    sys.exit(2)
import_s = time.perf_counter() - t0


def render(df, ema20, ema50, s, r) -> bytes:  # noqa: ANN001
    buf = io.BytesIO()
    mpf.plot(df, type="candle", style="yahoo", volume=True, figsize=(10, 6),
             addplot=[mpf.make_addplot(ema20, color="#1e88e5", width=1.3),
                      mpf.make_addplot(ema50, color="#fb8c00", width=1.3)],
             hlines=dict(hlines=[s, r], colors=["#2e7d32", "#c62828"], linestyle="--", linewidths=1),
             title="BTCUSDT 1j - 100 candle terakhir", savefig=dict(fname=buf, dpi=100, format="png"))
    return buf.getvalue()


def main() -> int:
    d = cc.load()
    df = pd.DataFrame({"Open": d["o"], "High": d["h"], "Low": d["l"], "Close": d["c"], "Volume": d["v"]},
                      index=pd.DatetimeIndex([t.replace(tzinfo=None) for t in d["t"]], name="Date"))
    s, r = cc.levels(d)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        t1 = time.perf_counter()
        png = render(df, cc.ema(d["c"], 20), cc.ema(d["c"], 50), s, r)
        first_s = time.perf_counter() - t1
        t2 = time.perf_counter()
        for _ in range(5):
            png = render(df, cc.ema(d["c"], 20), cc.ema(d["c"], 50), s, r)
        warm_s = (time.perf_counter() - t2) / 5
    out = cc.out_dir() / f"mplfinance_{os.environ.get('CHART_TAG', 'local')}.png"
    out.write_bytes(png)
    print(json.dumps({
        "lib": f"mplfinance {mpf.__version__} pandas {pd.__version__} matplotlib {matplotlib.__version__}",
        "import_s": round(import_s, 3), "first_render_s": round(first_s, 3), "warm_render_s": round(warm_s, 3),
        "png_bytes": len(png), "peak_rss_mb": round(cc.peak_rss_mb() or 0, 1),
        "warnings": sorted({f"{w.category.__name__}: {str(w.message)[:120]}" for w in caught})[:6], "out": str(out),
    }))
    return 0


if __name__ == "__main__":
    sys.exit(main())

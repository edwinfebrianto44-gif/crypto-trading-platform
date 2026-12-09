"""Candlestick PNG with plain matplotlib (Agg): 100 BTCUSDT 1h candles, EMA20/EMA50, S/R lines, volume."""

from __future__ import annotations

import io
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import chart_common as cc  # noqa: E402

t0 = time.perf_counter()
import matplotlib  # noqa: E402

auto_backend = matplotlib.get_backend()  # what matplotlib picks without MPLBACKEND / use()
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib import font_manager  # noqa: E402
from matplotlib.ticker import FuncFormatter  # noqa: E402

import_s = time.perf_counter() - t0


def render(d: dict) -> bytes:
    x = list(range(len(d["c"])))
    up = [c >= o for o, c in zip(d["o"], d["c"], strict=True)]
    colors = ["#26a69a" if u else "#ef5350" for u in up]
    fig, (ax, axv) = plt.subplots(2, 1, figsize=(10, 6), dpi=100, sharex=True,
                                  gridspec_kw={"height_ratios": [3.2, 1], "hspace": 0.05})
    ax.vlines(x, d["l"], d["h"], colors=colors, linewidth=0.8)
    bottoms = [min(o, c) for o, c in zip(d["o"], d["c"], strict=True)]
    heights = [max(abs(c - o), 1e-9) for o, c in zip(d["o"], d["c"], strict=True)]
    ax.bar(x, heights, bottom=bottoms, width=0.62, color=colors, edgecolor=colors, linewidth=0.5)
    ax.plot(x, cc.ema(d["c"], 20), color="#1e88e5", linewidth=1.3, label="EMA20")
    ax.plot(x, cc.ema(d["c"], 50), color="#fb8c00", linewidth=1.3, label="EMA50")
    s, r = cc.levels(d)
    for level, name, col in ((s, "S", "#2e7d32"), (r, "R", "#c62828")):
        ax.axhline(level, color=col, linestyle="--", linewidth=1)
        ax.text(len(x) + 0.5, level, f"{name} {level:,.0f}", color=col, va="center", fontsize=8)
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:,.0f}"))
    ax.set_title("BTCUSDT 1j - 100 candle terakhir (sumber: data.binance.vision)", fontsize=11)
    ax.legend(loc="upper left", fontsize=8, frameon=False)
    ax.grid(alpha=0.25)
    axv.bar(x, d["v"], width=0.62, color=colors)
    axv.grid(alpha=0.25)
    ticks = x[::12]
    axv.set_xticks(ticks, [d["t"][i].strftime("%d/%m %H:%M") for i in ticks], fontsize=8)
    ax.set_xlim(-1, len(x) + 7)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=100, bbox_inches="tight")
    plt.close(fig)
    return buf.getvalue()


def main() -> int:
    d = cc.load()
    t1 = time.perf_counter()
    png = render(d)
    first_s = time.perf_counter() - t1
    t2 = time.perf_counter()
    for _ in range(5):
        png = render(d)
    warm_s = (time.perf_counter() - t2) / 5
    out = cc.out_dir() / f"mpl_{os.environ.get('CHART_TAG', 'local')}.png"
    out.write_bytes(png)
    print(json.dumps({
        "lib": "matplotlib " + matplotlib.__version__, "auto_backend": auto_backend, "backend": matplotlib.get_backend(),
        "font": Path(font_manager.findfont("DejaVu Sans")).name, "font_in_mpl_data": "mpl-data" in font_manager.findfont("DejaVu Sans"),
        "mplconfigdir": matplotlib.get_configdir(), "cachedir": matplotlib.get_cachedir(),
        "import_s": round(import_s, 3), "first_render_s": round(first_s, 3), "warm_render_s": round(warm_s, 3),
        "png_bytes": len(png), "peak_rss_mb": round(cc.peak_rss_mb() or 0, 1), "out": str(out),
    }))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Same chart drawn with Pillow only (no numpy/matplotlib): candles, EMA20/EMA50, dashed S/R, volume, labels."""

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
import PIL  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402

import_s = time.perf_counter() - t0
W, H, L, R, T, B, VOL_H = 1000, 600, 12, 110, 36, 46, 110
UP, DOWN = (38, 166, 154), (239, 83, 80)


def render(d: dict) -> bytes:
    img = Image.new("RGB", (W, H), "white")
    dr = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=13)
    small = ImageFont.load_default(size=11)
    n = len(d["c"])
    e20, e50 = cc.ema(d["c"], 20), cc.ema(d["c"], 50)
    s, r = cc.levels(d)
    lo, hi = min(min(d["l"]), s), max(max(d["h"]), r)
    pad = (hi - lo) * 0.04
    lo, hi = lo - pad, hi + pad
    price_bottom = H - B - VOL_H - 8
    step = (W - L - R) / n

    def px(i: float) -> float:
        return L + step * (i + 0.5)

    def py(p: float) -> float:
        return T + (hi - p) / (hi - lo) * (price_bottom - T)

    for k in range(6):  # grid + price labels
        p = lo + (hi - lo) * k / 5
        y = py(p)
        dr.line([(L, y), (W - R, y)], fill=(235, 235, 235))
        dr.text((W - R + 6, y - 7), f"{p:,.0f}", fill=(90, 90, 90), font=small)
    vmax = max(d["v"])
    for i in range(n):
        o, h, low, c = d["o"][i], d["h"][i], d["l"][i], d["c"][i]
        col = UP if c >= o else DOWN
        x = px(i)
        dr.line([(x, py(h)), (x, py(low))], fill=col, width=1)
        y1, y2 = sorted((py(o), py(c)))
        dr.rectangle([x - step * 0.31, y1, x + step * 0.31, max(y2, y1 + 1)], fill=col)
        vh = d["v"][i] / vmax * VOL_H
        dr.rectangle([x - step * 0.31, H - B - vh, x + step * 0.31, H - B], fill=col)
    dr.line([(px(i), py(v)) for i, v in enumerate(e20)], fill=(30, 136, 229), width=2, joint="curve")
    dr.line([(px(i), py(v)) for i, v in enumerate(e50)], fill=(251, 140, 0), width=2, joint="curve")
    for level, name, col in ((s, "S", (46, 125, 50)), (r, "R", (198, 40, 40))):
        y, x = py(level), L
        while x < W - R:  # dashed line
            dr.line([(x, y), (min(x + 8, W - R), y)], fill=col, width=1)
            x += 14
        dr.text((W - R + 6, y - 7), f"{name} {level:,.0f}", fill=col, font=small)
    for i in range(0, n, 12):
        dr.text((px(i) - 30, H - B + 8), d["t"][i].strftime("%d/%m %H:%M"), fill=(90, 90, 90), font=small)
    dr.text((L, 8), "BTCUSDT 1j - 100 candle terakhir (sumber: data.binance.vision)", fill=(20, 20, 20), font=font)
    dr.text((L + 4, T + 4), "EMA20", fill=(30, 136, 229), font=small)
    dr.text((L + 56, T + 4), "EMA50", fill=(251, 140, 0), font=small)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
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
    out = cc.out_dir() / f"pillow_{os.environ.get('CHART_TAG', 'local')}.png"
    out.write_bytes(png)
    from PIL import features

    print(json.dumps({"lib": "pillow " + PIL.__version__, "freetype": features.check("freetype2"),
                      "import_s": round(import_s, 3), "first_render_s": round(first_s, 3),
                      "warm_render_s": round(warm_s, 3), "png_bytes": len(png),
                      "peak_rss_mb": round(cc.peak_rss_mb() or 0, 1), "out": str(out)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())

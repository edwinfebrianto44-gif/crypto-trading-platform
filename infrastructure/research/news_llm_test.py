"""Apakah label sentimen berita (LLM vs aturan) mendahului pergerakan harga?

Masukan: JSON lines dari news_items + llm_calls. Harga publik Binance 5 menit.
Titik masuk = harga pembukaan 5m pertama SETELAH label LLM jadi (bukan saat berita terbit).
"""

import json, sys, time, urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import numpy as np

rows = [json.loads(x) for x in open(sys.argv[1]) if x.startswith("{")]
ts = lambda s: datetime.fromisoformat(s).timestamp()
A = ["BTC", "ETH", "SOL", "BNB", "XRP"]
SG = {"positive": 1, "negative": -1}
print(
    "berlabel",
    len(rows),
    Counter(r["ls"] for r in rows),
    "| waktu label ada",
    sum(r["done"] is not None for r in rows),
)
t0 = min(ts(r["seen"]) for r in rows) - 7200


def get(a):
    out, s = [], int(t0 * 1000)
    while True:
        u = f"https://data-api.binance.vision/api/v3/klines?symbol={a}USDT&interval=5m&limit=1000&startTime={s}"
        k = json.load(urllib.request.urlopen(u, timeout=20))
        out += [(x[0] / 1000, float(x[1])) for x in k]
        if len(k) < 1000:
            return np.array(out)
        s = k[-1][0] + 1


with ThreadPoolExecutor(3) as ex:
    P = list(ex.map(get, A))
n = min(map(len, P))
T = P[0][:n, 0]
R = {
    "BTC": P[0][:n, 1],
    "rata-rata 5 aset": np.mean([p[:n, 1] / p[0, 1] for p in P], axis=0),
}
lag = [ts(r["done"]) - ts(r["seen"]) for r in rows if r["done"]]
if lag:
    print(
        "jeda berita masuk -> label, menit: median %.1f p90 %.1f"
        % tuple(np.percentile(lag, [50, 90]) / 60)
    )
rng = np.random.default_rng(7)
for name, p in R.items():
    for h in (1, 4, 24):
        k = h * 12
        first = np.searchsorted(T, t0 + 7200)
        drift = np.mean(p[first + k :] / p[first:-k] - 1)
        d = defaultdict(list)
        for r in rows:
            s = SG.get(r["ls"], 0)
            i = np.searchsorted(T, max(ts(r["seen"]), ts(r["done"] or r["seen"])))
            if s and i + k < n:
                x = p[i + k] / p[i] - 1
                d[int(T[i] // 86400)].append((s * x, s * (x - drift)))
        days = list(d.values())
        f = np.array([v for q in days for v in q])
        b = [
            np.concatenate(
                [days[i] for i in rng.integers(0, len(days), len(days))]
            ).mean(axis=0)
            for _ in range(2000)
        ]
        lo, hi = np.percentile(b, [2.5, 97.5], axis=0)
        print(
            f"{name:16s} {h:2d}j n={len(f)} hari={len(days)} searah {np.mean(f[:, 0] > 0):.0%} mentah {f[:, 0].mean():+.2%} "
            f"tanpa arah pasar {f[:, 1].mean():+.2%} CI[{lo[1]:+.2%},{hi[1]:+.2%}] (pasar {drift:+.2%})"
        )

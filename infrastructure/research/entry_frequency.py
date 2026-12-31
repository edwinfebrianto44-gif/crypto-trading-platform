"""Would checking for entries more often than once an hour improve virtual account 4?

Usage: python entry_frequency.py CACHE_DIR fetch | features | report   (numpy, scipy)

Same model, thresholds, exits, fills and costs as app.virtual.active; only the entry check differs. Between
full hours the features use the last closed 60-minute windows ending at that minute, so they keep the scale
the model was trained on. The model is refitted every quarter on hourly trades finished before the quarter.
Plan and decision rule: docs/paper-trading/FREKUENSI_ENTRY.md, committed before any result.
"""

import concurrent.futures as cf
import io
import json
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import numpy as np
from scipy.ndimage import maximum_filter1d, minimum_filter1d
from scipy.signal import lfilter

A = ["BTC", "ETH", "BNB", "XRP", "SOL"]
C = Path(sys.argv[1])
MIN, HR, DAY = 60_000, 3_600_000, 86_400_000
TP, SL, HOLD = 0.05, 0.03, 96
FIRST, LAST = "2021-06", "2026-12"  # LAST is exclusive: the monthly file of December does not exist yet
KEPT = {
    "ajaib": 0.999 * (1 - 0.0051) / (1.001 * 1.003),
    "indodax": 0.999 * (1 - 0.0041) / (1.001 * 1.002),
    "nol": 1.0,
}
KEPT["stress"] = KEPT["ajaib"] - 0.003
PERIODS = {"pilih": ("2022-01-01", "2024-01-01"), "uji": ("2024-01-01", "2026-12-01")}


def ms(s):
    return int(np.datetime64(s, "ms").astype("int64"))


T0, T1 = ms(FIRST), ms(LAST)
N = (T1 - T0) // MIN


def fetch_month(asset, month):
    url = f"https://data.binance.vision/data/spot/monthly/klines/{asset}USDT/1m/{asset}USDT-1m-{month}.zip"
    for k in range(5):
        try:
            body = urllib.request.urlopen(url, timeout=60).read()
            with zipfile.ZipFile(io.BytesIO(body)) as z:
                x = np.loadtxt(io.TextIOWrapper(z.open(z.namelist()[0])), delimiter=",", usecols=range(6))
            x[:, 0] = np.where(x[:, 0] > 1e14, x[:, 0] // 1000, x[:, 0])  # microseconds since 2025
            return x
        except urllib.error.HTTPError:
            raise
        except OSError:
            if k == 4:
                raise
            time.sleep(3)


def fetch(asset):
    out = C / f"min-{asset}.npy"
    if out.exists():
        return
    months = [str(m) for m in np.arange(np.datetime64(FIRST), np.datetime64(LAST))]
    grid = np.full((N, 5), np.nan)
    for month in months:
        x = fetch_month(asset, month)
        grid[((x[:, 0] - T0) // MIN).astype(int)] = x[:, 1:]
    gaps = np.isnan(grid[:, 3])
    # A minute without trades or during an exchange outage: the last price, no volume.
    at = np.maximum.accumulate(np.where(gaps, 0, np.arange(N)))
    grid[gaps, :4] = grid[at[gaps], 3][:, None]
    grid[gaps, 4] = 0
    assert not np.isnan(grid).any()
    np.save(out, grid)
    print(asset, "menit", N, "kosong", int(gaps.sum()), flush=True)


def smooth(x, w):
    return lfilter([w], [1, w - 1], x, zi=[(1 - w) * x[0]])[0]


def lag(x, n):
    return np.r_[np.full(n, np.nan), x[:-n]]


def hourly_features(o, h, l, c, v):
    """The 13 own-price features of app.virtual.active, and the 24-hour change."""
    pc = np.r_[c[0], c[:-1]]
    d = c - pc
    up, dn = smooth(np.maximum(d, 0), 1 / 14), smooth(np.maximum(-d, 0), 1 / 14)
    at = smooth(np.maximum(h - l, np.maximum(abs(h - pc), abs(l - pc))), 1 / 14) / c
    # Trailing 48-hour windows that end one hour earlier.
    hi = lag(maximum_filter1d(h, 48, origin=23), 1)
    lo = lag(minimum_filter1d(l, 48, origin=23), 1)
    s = np.cumsum(v)
    vr = v / (lag((s - lag(s, 48)) / 48, 1) + 1e-9)
    f = [np.log(c / lag(c, n)) / (at * n**0.5) for n in (1, 4, 24, 72, 168)]
    f.append((100 * up / (up + dn + 1e-12) - 50) / 20)
    f += [(c / smooth(c, 2 / (n + 1)) - 1) / at / k for n, k in ((50, 5), (200, 10), (1200, 20))]
    f += [(c / hi - 1) / at, (c / lo - 1) / at / 5, np.log(at * 100), np.log(vr + 0.01)]
    return np.column_stack(f), np.log(c / lag(c, 24))


def windows(x, phase):
    """60-minute candles that start ``phase`` minutes after the hour."""
    n = (N - phase) // 60
    y = x[phase : phase + n * 60].reshape(n, 60, 5)
    return y[:, 0, 0], y[:, :, 1].max(1), y[:, :, 2].min(1), y[:, -1, 3], y[:, :, 4].sum(1)


def outcomes(o, h, l, c):
    """Hourly triple barrier of active_backtest.py, for training only."""
    n = len(o)
    e = np.r_[o[1:], np.nan]
    g, w, x, live = np.full(n, np.nan), np.zeros(n, bool), np.full(n, n), ~np.isnan(e)
    for k in range(1, HOLD + 1):
        i = np.flatnonzero(live[: n - k])
        q, p = i + k, e[i]
        s = l[q] <= p * (1 - SL)
        t = (h[q] >= p * (1 + TP)) & ~s
        g[i[s]] = np.minimum(o[q[s]], p[s] * (1 - SL)) / p[s]
        g[i[t]] = 1 + TP
        w[i[t]] = True
        done = s | t
        x[i[done]] = q[done]
        live[i[done]] = False
        if k == HOLD:
            r = ~done
            g[i[r]] = c[q[r]] / p[r]
            x[i[r]] = q[r]
    return g, w, x


def quarters():
    q = [np.datetime64("2022-01") + np.timedelta64(3 * i, "M") for i in range(21)]
    return [(ms(a), min(ms(b), T1)) for a, b in zip(q, q[1:])]


def fit_models():
    """Quarterly models from the full hourly history (since December 2020), as in the first backtest."""
    raw = {a: np.load(C / f"full-{a}.npy") for a in A}
    F, G, W, X = [], [], [], []
    btc = raw["BTC"]
    r24 = hourly_features(*btc[:, 1:6].T)[1]
    for a in A:
        x = raw[a]
        f, _ = hourly_features(*x[:, 1:6].T)
        j = np.clip(np.searchsorted(btc[:, 0], x[:, 0]), 0, len(btc) - 1)
        g, w, end = outcomes(*x[:, 1:5].T)
        F.append(np.column_stack([f, r24[j] * 20]).clip(-5, 5))
        G.append(g)
        W.append(w)
        X.append(np.r_[x[:, 0], np.inf][end] + HR)
    F, G, W, X = np.vstack(F), np.concatenate(G), np.concatenate(W).astype(float), np.concatenate(X)
    ok = ~np.isnan(F).any(1) & ~np.isnan(G)
    models = []
    for a, _ in quarters():
        tr = np.flatnonzero(ok & (X <= a))[::3]
        m, s = F[tr].mean(0), F[tr].std(0) + 1e-9
        Z, y = np.c_[np.ones(len(tr)), (F[tr] - m) / s], W[tr]
        w = np.zeros(Z.shape[1])
        w[0] = np.log(y.mean() / (1 - y.mean()))
        for _ in range(6):
            p = 1 / (1 + np.exp(-Z @ w))
            w += np.linalg.solve(
                (Z * (p * (1 - p))[:, None]).T @ Z + np.eye(len(w)) * 50,
                Z.T @ (y - p) - 50 * np.r_[0, w[1:]],
            )
        models.append((w, m, s, G[tr][y == 1].mean(), G[tr][y == 0].mean()))
    return models


def features():
    """Expected net result at every minute, for each asset."""
    models = fit_models()
    change = np.full(N + 1, np.nan)  # BTC's 24-hour change, by decision minute
    for a in A:
        x = np.load(C / f"min-{a}.npy")
        ev = np.full(N + 1, -1.0, np.float32)
        for phase in range(60):
            f, r24 = hourly_features(*windows(x, phase))
            at = phase + 60 * np.arange(1, len(r24) + 1)  # the minute at which the window has closed
            if a == "BTC":
                change[at] = r24
            f = np.column_stack([f, change[at] * 20]).clip(-5, 5)
            when = T0 + at * MIN
            for (q0, q1), (w, m, s, win, other) in zip(quarters(), models):
                i = np.flatnonzero((when >= q0) & (when < q1))
                p = 1 / (1 + np.exp(-(w[0] + ((f[i] - m) / s) @ w[1:])))
                ev[at[i]] = (p * win + (1 - p) * other) * KEPT["ajaib"] - 1
        assert not np.isnan(ev).any()
        np.save(C / f"ev-{a}.npy", ev)
        print(a, "peluang positif per menit", f"{(ev > 0).mean():.3%}", flush=True)
    # Parity: at full hours the minute data must give what the hourly candles give.
    x = np.load(C / "full-ETH.npy")
    x = x[(x[:, 0] >= T0) & (x[:, 0] < T1)]
    y = np.load(C / "min-ETH.npy")
    f = hourly_features(*x[:, 1:6].T)[0]
    g = hourly_features(*windows(y, 0))[0][((x[:, 0] - T0) // HR).astype(int)]
    late = x[:, 0] > ms("2022-01-01")
    d = abs(f - g)[late].max(1)
    print("selisih fitur dengan candle 1 jam: median", np.median(d), "p99", np.quantile(d, 0.99))


def simulate(x, wanted, start, end):
    """(entry, exit, gross) in minutes. As the account: decide at a full minute, fill at the next minute's
    open; a touched candle is seen when it has closed and is sold at the open one minute after that."""
    o, h, l = x
    trades = []
    picks = np.flatnonzero(wanted[start:end]) + start
    free = start
    while True:
        j = np.searchsorted(picks, free)
        if j >= len(picks):
            break
        entry = picks[j] + 1
        price = o[entry]
        stop = min(entry + HOLD * 60, len(o) - 2)
        hit = np.flatnonzero((l[entry:stop] <= price * (1 - SL)) | (h[entry:stop] >= price * (1 + TP)))
        out = (entry + hit[0] + 1 if len(hit) else stop) + 1
        if out >= end:
            break
        trades.append((entry, out, o[out] / price))
        free = out  # it may buy again from the minute of the sale
    return np.array(trades).reshape(-1, 3)


def summary(per_asset, start, end, kept):
    days = (end - start) // 1440 + 1
    total, returns = np.zeros(days), []
    for t in per_asset:
        r = t[:, 2] * kept - 1
        day = ((t[:, 1] - start) // 1440).astype(int)
        total += np.exp(np.cumsum(np.bincount(day, np.log1p(r), days))) / len(A)
        returns.append(r)
    r = np.concatenate(returns)
    daily = np.diff(total) / total[:-1]
    loss = -r[r < 0].sum()
    out = {
        "n": len(r),
        "hasil": total[-1] - 1,
        "expectancy": r.mean() if len(r) else 0.0,
        "win": (r > 0).mean() if len(r) else 0.0,
        "pf": r[r > 0].sum() / loss if loss > 0 else 0.0,
        "dd": (1 - total / np.maximum.accumulate(total)).max(),
        "sharpe": daily.mean() / daily.std() * 365**0.5 if daily.std() > 0 else 0.0,
    }
    return {k: float(v) for k, v in out.items()}, np.log(total)


def weekly(curve):
    return np.diff(np.r_[0, curve[6::7]])


def rules(ev):
    good = ev > 0
    n = np.arange(len(ev))
    held = np.convolve(good, np.ones(15, int))[: len(ev)] == 15
    found = {f"tiap jam, menit {p:02d}": good & (n % 60 == p) for p in range(60)}
    found["tiap 15 menit"] = good & (n % 15 == 0)
    found["tiap 5 menit"] = good & (n % 5 == 0)
    found["tiap menit"] = good
    found["tiap menit, bertahan 15 menit"] = held
    return found


def report():
    data = {a: tuple(np.load(C / f"min-{a}.npy", mmap_mode="r")[:, k].copy() for k in range(3)) for a in A}
    wanted = {a: rules(np.load(C / f"ev-{a}.npy")) for a in A}
    names = list(wanted["BTC"])
    curves = {}
    for period, (a, b) in PERIODS.items():
        s, e = (ms(a) - T0) // MIN, (ms(b) - T0) // MIN
        noise = []
        for name in names:
            t = [simulate(data[k], wanted[k][name], s, e) for k in A]
            res = {}
            for cost, kept in KEPT.items():
                res[cost], curve = summary(t, s, e, kept)
                if cost == "ajaib":
                    curves[period, name] = curve
            if name.startswith("tiap jam"):
                noise.append(res["ajaib"])
            if not name.startswith("tiap jam") or name.endswith("00"):
                print(json.dumps({"periode": period, "aturan": name, **res}))
        for key in ("n", "hasil", "expectancy", "sharpe", "dd"):
            v = np.quantile([x[key] for x in noise], [0, 0.05, 0.5, 0.95, 1])
            print(
                json.dumps(
                    {"periode": period, "sebaran 60 menit mulai": key, "min p5 median p95 maks": v.tolist()}
                )
            )
        rng = np.random.default_rng(0)
        for name in names[60:]:
            d = weekly(curves[period, name]) - weekly(curves[period, names[0]])
            k = len(d) // 2  # blocks of two weeks: a trade lasts up to four days
            blocks = d[: 2 * k].reshape(k, 2).sum(1)
            boot = blocks[rng.integers(0, k, (10_000, k))].mean(1) * 26
            print(
                json.dumps(
                    {
                        "periode": period,
                        "selisih log tahunan terhadap tiap jam": name,
                        "rata": float(blocks.mean() * 26),
                        "ci95": np.quantile(boot, [0.025, 0.975]).tolist(),
                    }
                )
            )


if __name__ == "__main__":
    step = sys.argv[2]
    if step == "fetch":
        with cf.ProcessPoolExecutor(3) as ex:
            list(ex.map(fetch, A))
    elif step == "features":
        features()
    else:
        report()

"""Does following the trend of fast-moving coins for days or weeks pay, after the quick trades did not?

Usage: python fast_trend.py CACHE_DIR check | report   (numpy; after ``volatile_coins.py CACHE_DIR daily``)

Daily candles of every Binance USDT pair, also the ones that were delisted later. Everything is decided at a
daily close and filled at the next open. Plan and decision rule: docs/paper-trading/TREN_KOIN_CEPAT.md,
committed before any result.
"""

import itertools
import json
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np

C = Path(sys.argv[1])
DAY = 86_400_000
PERIODS = {"pilih": ("2021-01-01", "2024-01-01"), "uji": ("2024-01-01", "2027-01-01")}
SLOTS, MIN_VOLUME, MIN_AGE = 5, 5e6, 60
FEE, TAX = 0.002111, 0.0021
SLIPS = {"utama": 0.004, "seperti BTC": 0.001, "terukur semua": 0.0115}
COSTS = {k: (1 - s) * (1 - FEE - TAX) / ((1 + s) * (1 + FEE)) for k, s in SLIPS.items()}
COSTS |= {"nol": 1.0, "stress": COSTS["utama"] - 0.003}
ENTRIES = ("breakout 20 hari", "breakout 55 hari", "breakout 20 hari + volume", "terkuat 28 hari")
EXITS = ("di bawah low 10 hari", "turun 25% dari puncak")
FILTERS = ("tanpa filter", "hanya saat BTC di atas rata-rata 100 hari")
COINS = ("semua koin ramai", "separuh paling liar")
RANDOM_RUNS = 200


def ms(s):
    return int(np.datetime64(s, "ms").astype("int64"))


def btc():
    out = C / "btc-day.npy"
    if not out.exists():
        rows, start = [], ms("2020-01-01")
        while start < ms("2027-01-01"):
            url = (
                "https://data-api.binance.vision/api/v3/klines?symbol=BTCUSDT&interval=1d&limit=1000"
                f"&startTime={start}&endTime={ms('2027-01-01') - 1}"
            )
            with urllib.request.urlopen(url, timeout=25) as r:
                page = json.load(r)
            if not page:
                break
            rows += [(float(b[0]), float(b[4])) for b in page]
            start = int(page[-1][0]) + DAY
        np.save(out, np.array(rows))
    return np.load(out)


def stretches(x):
    """Unbroken trading stretches. A stop of more than two days, or an opening price over five times or under
    a fifth of the last close, is a new coin under an old name (LUNA in May 2022) and no profit or loss."""
    jump = x[1:, 1] / x[:-1, 4]
    cuts = np.flatnonzero((np.diff(x[:, 0]) > 3 * DAY) | (jump > 5) | (jump < 0.2)) + 1
    return np.split(x, cuts)


def load():
    data = dict(np.load(C / "alt-daily.npz"))
    first = min(x[0, 0] for x in data.values())
    days = int((ms("2027-01-01") - first) // DAY)
    names, cols = [], []
    for name, x in sorted(data.items()):
        for part in stretches(x):
            if len(part) < MIN_AGE:
                continue
            i = ((part[:, 0] - first) // DAY).astype(int)
            full = np.full((days, 5), np.nan)
            full[i] = part[:, [1, 2, 3, 4, 6]]
            for d in range(i[0] + 1, i[-1]):
                if np.isnan(full[d, 3]):
                    full[d, :4], full[d, 4] = full[d - 1, 3], 0
            names.append(name)
            cols.append(full)
    cube = np.stack(cols, 1)  # day, coin, field
    b = btc()
    change = dict(zip(b[:, 0].astype(int).tolist(), b[:, 1].tolist()))
    close = np.array([change.get(int(first + DAY * d), np.nan) for d in range(-100, days)])
    return names, first, cube, close


def rolling(x, n, f):
    """``f`` over the last n rows including this one; NaN until n rows exist or where one is missing."""
    out = np.full(x.shape, np.nan)
    w = np.lib.stride_tricks.sliding_window_view(x, n, axis=0)
    for a in range(0, len(w), 200):
        out[n - 1 + a : n - 1 + a + 200] = f(w[a : a + 200], axis=-1)
    return out


def lag(x, n):
    return np.concatenate([np.full((n, *x.shape[1:]), np.nan), x[:-n]])


def prepare(cube, btc_close):
    o, h, low, c, v = np.moveaxis(cube, 2, 0)
    with np.errstate(all="ignore"):
        move = np.log(c / lag(c, 1))
        wild = rolling(move, 30, np.std)
        volume = rolling(v, 30, np.median)
        aged = ~np.isnan(lag(c, MIN_AGE - 1))
        liquid = aged & (volume >= MIN_VOLUME)
        middle = np.nanmedian(np.where(liquid, wild, np.nan), axis=1)[:, None]
        momentum = c / lag(c, 28) - 1
        fresh = {}
        for n in (20, 55):
            top = lag(rolling(h, n, np.max), 1)
            above = c > top
            fresh[n] = above & ~np.r_[np.zeros((1, c.shape[1]), bool), above[:-1]]
        loud = v > 2 * lag(rolling(v, 20, np.mean), 1)
        order = np.where(liquid & (momentum > 0), momentum, -np.inf)
        cut = -np.sort(-order, axis=1)[:, SLOTS - 1][:, None]
        weekly = np.arange(len(c))[:, None] % 7 == 0
        entry = {
            ENTRIES[0]: fresh[20],
            ENTRIES[1]: fresh[55],
            ENTRIES[2]: fresh[20] & loud,
            ENTRIES[3]: weekly & (order >= cut) & np.isfinite(order),
        }
        below = c < lag(rolling(low, 10, np.min), 1)
        average = np.convolve(btc_close, np.ones(100) / 100, "valid")[1:]
        up = btc_close[100:] > average
    return dict(
        o=o, c=c, entry=entry, below=below, up=up, momentum=np.nan_to_num(momentum, nan=-9.0),
        coins={COINS[0]: liquid, COINS[1]: liquid & (wild >= middle)},
    )  # fmt: skip


def simulate(p, signal, rank, exit_rule, filtered, a, b, kept):
    """Five equal places of one account. ``a`` is the first decision day, nothing is held after day ``b``."""
    o, c, below, up = p["o"], p["c"], p["below"], p["up"]
    cash, held, trades, curve = 1.0, {}, [], []
    for d in range(a, b):
        last = d == b - 1
        for k, (size, paid, peak, since) in list(held.items()):
            peak = max(peak, c[d, k])
            held[k] = (size, paid, peak, since)
            gone = np.isnan(c[d + 1, k]) if d + 1 < len(c) else True
            out = below[d, k] if exit_rule == EXITS[0] else c[d, k] < 0.75 * peak
            if gone or last or out or (filtered and not up[d]):
                price = c[d, k] if gone or last else o[d + 1, k]
                value = size * price / paid * kept
                trades.append((since, d + 1, k, value / size - 1, value - size))
                cash += value
                del held[k]
        if not last and len(held) < SLOTS and (up[d] or not filtered):
            new = [k for k in np.flatnonzero(signal[d]) if k not in held and not np.isnan(o[d + 1, k])]
            total = cash + sum(s * c[d, k] / q for k, (s, q, _, _) in held.items())
            for k in sorted(new, key=lambda k: -rank[d, k])[: SLOTS - len(held)]:
                size = min(cash, total / SLOTS)
                if size <= 1e-9:
                    break
                cash -= size
                held[k] = (size, o[d + 1, k], o[d + 1, k], d + 1)
        # Value at this close; a coin bought at the next open still counts at its cost.
        curve.append(cash + sum(s * (c[d, k] / q if t <= d else 1) for k, (s, q, _, t) in held.items()))
    return np.array(trades).reshape(-1, 5), np.array(curve)


def measure(trades, curve, a):
    v, gain = trades[:, 3], trades[:, 4]
    change = np.diff(np.r_[1, curve]) / np.r_[1, curve[:-1]]
    out = dict(n=len(v), hasil=curve[-1] - 1)
    if len(v) < 2:
        return out | dict(expectancy=0.0, sharpe=0.0)
    loss = -gain[gain < 0].sum()
    ends = np.r_[1, curve[90::91], curve[-1]]
    top5 = np.sort(gain)[::-1][:5].sum()
    week = np.unique(trades[:, 0] // 7, return_inverse=True)[1]
    total, count = np.bincount(week, v), np.bincount(week)
    z = np.random.default_rng(0).integers(0, len(count), (4000, len(count)))
    out |= dict(
        expectancy=v.mean(),
        ci95=np.quantile(total[z].sum(1) / count[z].sum(1), [0.025, 0.975]).round(4).tolist(),
        menang=(v > 0).mean(),
        median=np.median(v),
        pf=gain[gain > 0].sum() / loss if loss else 0.0,
        dd=(1 - curve / np.maximum.accumulate(np.r_[1, curve])[1:]).max(),
        sharpe=change.mean() / change.std() * 365**0.5,
        kuartal=(np.diff(ends) > 0).mean(),
        hari_dipegang=(trades[:, 1] - trades[:, 0]).mean(),
        tanpa_5_terbaik=curve[-1] - 1 - top5,
    )
    for y in range((len(curve) + 364) // 365):
        part = curve[y * 365 : (y + 1) * 365 + 1]
        out[f"tahun_{y + 1}"] = part[-1] / (1 if y == 0 else part[0]) - 1
    return {k: round(float(x), 4) if not isinstance(x, list) else x for k, x in out.items()}


def report():
    names, first, cube, close = load()
    p = prepare(cube, close)
    span = {k: [(ms(x) - first) // DAY for x in v] for k, v in PERIODS.items()}
    span = {k: (int(a), int(b)) for k, (a, b) in span.items()}
    liquid = p["coins"][COINS[0]]
    print("kolom koin", len(names), "koin ramai per hari", liquid[span["uji"][0] :].sum(1).mean().round(1))
    rows = []
    for e, x, f, u in itertools.product(ENTRIES, EXITS, FILTERS, COINS):
        signal = p["entry"][e] & p["coins"][u]
        run = {
            k: measure(*simulate(p, signal, p["momentum"], x, f == FILTERS[1], a, b, COSTS["utama"]), a)
            for k, (a, b) in span.items()
        }
        rows.append(((e, x, f, u), run))
    rows.sort(key=lambda r: -(r[1]["pilih"]["sharpe"] if r[1]["pilih"]["n"] >= 40 else -99))
    for rule, run in rows:
        print(json.dumps({"aturan": rule, **run}))
    (e, x, f, u), run = rows[0]
    print("KANDIDAT", e, "|", x, "|", f, "|", u)
    signal, filtered, (a, b) = p["entry"][e] & p["coins"][u], f == FILTERS[1], span["uji"]
    for name, kept in COSTS.items():
        print(name, json.dumps(measure(*simulate(p, signal, p["momentum"], x, filtered, a, b, kept), a)))
    share = signal[a:b].sum() / p["coins"][u][a:b].sum()
    rng, results = np.random.default_rng(1), []
    for _ in range(RANDOM_RUNS):
        luck = rng.random(signal.shape)
        t, curve = simulate(p, p["coins"][u] & (luck < share), luck, x, filtered, a, b, COSTS["utama"])
        results.append((curve[-1] - 1, len(t)))
    r = np.array(results)
    print("acak: median, p95, maks", np.quantile(r[:, 0], [0.5, 0.95, 1]).round(4), "transaksi", r[:, 1].mean())
    sharpe = np.array([[run[k]["sharpe"] for k in span] for _, run in rows])
    print("korelasi sharpe pilih-uji", np.corrcoef(sharpe.T)[0, 1].round(3))
    print("aturan untung di uji", sum(run["uji"]["hasil"] > 0 for _, run in rows), "dari", len(rows))


def check():
    """The simulator on made-up prices, and no use of later days on the real ones (prints no result)."""
    n = 300
    c = np.r_[np.full(100, 100.0), 100 * 1.02 ** np.arange(1, 101), 100 * 1.02**100 * 0.9 ** np.arange(1, 101)]
    coin = np.column_stack([c, c * 1.001, c * 0.999, c, np.full(n, 1e7)])
    p = prepare(np.stack([coin] * 6, 1), np.r_[np.arange(1.0, 101), np.arange(101.0, 101 + n)])
    signal = p["entry"][ENTRIES[0]] & p["coins"][COINS[0]]
    for rule, sold in ((EXITS[0], 202), (EXITS[1], 203)):
        t, curve = simulate(p, signal, p["momentum"], rule, False, 70, 290, 1.0)
        assert len(t) == SLOTS and t[0, 0] == 101, t
        assert t[0, 1] == sold and np.isclose(t[0, 3], c[int(t[0, 1])] / c[101] - 1), t
        assert np.isclose(curve[-1], 1 + t[:, 4].sum())
    _, _, cube, close = load()
    begin = cube.shape[0] - 500
    full, part = prepare(cube, close), prepare(cube[:-200], close[:-200])
    for e in ENTRIES:
        for u in COINS:
            a, b = (q["entry"][e][begin:-200] & q["coins"][u][begin:-200] if q is full else
                    q["entry"][e][begin:] & q["coins"][u][begin:] for q in (full, part))  # fmt: skip
            assert (a == b).all(), (e, u)
    assert (full["below"][begin:-200] == part["below"][begin:]).all()
    assert (full["up"][begin:-200] == part["up"][begin:]).all()
    print("ok")


if __name__ == "__main__":
    start = time.time()
    {"check": check, "report": report}[sys.argv[2]]()
    print("detik", round(time.time() - start))

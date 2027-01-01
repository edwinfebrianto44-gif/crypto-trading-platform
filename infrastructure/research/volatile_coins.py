"""Would fast-moving coins instead of the five majors make quick trading pay?

Usage: python volatile_coins.py CACHE_DIR daily | hourly | report   (numpy, scipy)

Every month the 20 most volatile coins are chosen from what was known then: every Binance USDT pair counts,
also the ones that were delisted later. Plan and rule: docs/paper-trading/KOIN_VOLATIL.md, committed first.
"""

import concurrent.futures as cf
import json
import re
import sys
import time
import urllib.parse
import urllib.request

import numpy as np
from entry_frequency import C, DAY, HR, hourly_features, ms

API = "https://data-api.binance.vision/api/v3/"
FIRST, END = "2020-10-01", "2027-01-01"
PERIODS = {"pilih": ("2022-01-01", "2024-01-01"), "uji": ("2024-01-01", END)}
MAJORS = {"BTC", "ETH", "BNB", "XRP", "SOL"}
# Money, gold and wrapped coins do not belong to the question; leveraged tokens are not coins.
NOT_COINS = set(
    "USDC BUSD TUSD USDP PAX USDS USDSB FDUSD DAI SUSD UST USTC EUR GBP AUD AEUR EURI XUSD USD1 USDE BFUSD RLUSD"
    " USDD PAXG XAUT WBTC WBETH BETH BNSOL STETH U KGST FRAX".split()
)
LEVERAGED = re.compile(r".+(UP|DOWN|BULL|BEAR)$")
KEEP_ANYWAY = {"JUP", "SYRUP", "PUP"}
TOP, MIN_VOLUME, MIN_AGE = 20, 5e6, 60
SLOTS = 5
BARS = {
    "5/3/24": (0.05, 0.03, 24),
    "8/4/48": (0.08, 0.04, 48),
    "15/7/72": (0.15, 0.07, 72),
    "25/10/168": (0.25, 0.10, 168),
}
FEE, TAX = 0.00211, 0.0021
SLIPS = {"utama": 0.004, "seperti BTC": 0.001, "terukur semua": 0.0115, "nol": None}
COSTS = {k: 1.0 if s is None else (1 - s) * (1 - FEE - TAX) / ((1 + s) * (1 + FEE)) for k, s in SLIPS.items()}
COSTS["stress"] = COSTS["utama"] - 0.003


def get(path):
    for k in range(12):
        try:
            with urllib.request.urlopen(API + path, timeout=25) as r:
                return json.load(r)
        except Exception:
            if k == 11:
                raise
            time.sleep(2 + 4 * k)  # also outlives a short network outage


def klines(symbol, interval, step, start, end):
    rows = []
    while start < end:
        page = get(
            f"klines?symbol={urllib.parse.quote(symbol)}&interval={interval}&startTime={start}&endTime={end - 1}&limit=1000"
        )
        rows += [[float(x) for x in (*b[:6], b[7])] for b in page]
        if len(page) < 1000:
            break
        start = int(page[-1][0]) + step
    return np.array(rows).reshape(-1, 7)


def daily():
    names = [s["baseAsset"] for s in get("exchangeInfo")["symbols"] if s["quoteAsset"] == "USDT"]
    names = sorted(
        {n for n in names if n not in MAJORS | NOT_COINS and (n in KEEP_ANYWAY or not LEVERAGED.match(n))}
    )
    (C / "alt-day").mkdir(exist_ok=True)

    def one(name):
        out = C / "alt-day" / f"{name}.npy"
        if not out.exists():
            np.save(out, klines(name + "USDT", "1d", DAY, ms(FIRST), ms(END)))
        return np.load(out)

    with cf.ThreadPoolExecutor(2) as ex:
        data = list(ex.map(one, names))
    np.savez(C / "alt-daily.npz", **{n: x for n, x in zip(names, data, strict=True) if len(x)})
    print("koin", sum(len(x) > 0 for x in data), flush=True)


def months():
    m = [np.datetime64("2021-01") + np.timedelta64(i, "M") for i in range(73)]
    return [(ms(a), ms(b)) for a, b in zip(m, m[1:])]


def universe():
    """{month start: coins}, from the 30 days before the month."""
    data = dict(np.load(C / "alt-daily.npz"))
    chosen = {}
    for begin, _ in months():
        found = []
        for name, x in data.items():
            past = x[x[:, 0] < begin]
            if len(past) < MIN_AGE or past[-1, 0] != begin - DAY:
                continue
            recent = past[-MIN_AGE:]
            if recent[-1, 0] - recent[0, 0] != (MIN_AGE - 1) * DAY:  # stopped and relisted meanwhile
                continue
            last = past[-31:]
            if np.median(last[1:, 6]) >= MIN_VOLUME:
                found.append((np.diff(np.log(last[:, 4])).std(), name))
        chosen[begin] = [n for _, n in sorted(found, reverse=True)[:TOP]]
    return chosen


def hourly():
    wanted = {}
    for begin, names in universe().items():
        for n in names:
            a, b = wanted.get(n, (begin, begin))
            wanted[n] = (min(a, begin), max(b, begin))
    (C / "alt-hour").mkdir(exist_ok=True)

    def one(item):
        name, (a, b) = item
        out = C / "alt-hour" / f"{name}.npy"
        if not out.exists():
            x = klines(name + "USDT", "1h", HR, a - 100 * DAY, min(b + 40 * DAY, ms(END)))
            np.save(out, x)

    with cf.ThreadPoolExecutor(2) as ex:
        list(ex.map(one, wanted.items()))
    print("koin per jam", len(wanted), flush=True)


def series(name):
    """The hourly candles as unbroken stretches: short gaps are filled, a stop of two days ends the stretch."""
    x = np.load(C / "alt-hour" / f"{name}.npy")
    cuts = np.flatnonzero(np.diff(x[:, 0]) > 48 * HR) + 1
    for part in np.split(x, cuts):
        if len(part) < 300:
            continue
        i = ((part[:, 0] - part[0, 0]) // HR).astype(int)
        full = np.full((i[-1] + 1, 7), np.nan)
        full[i] = part
        gap = np.isnan(full[:, 4])
        at = np.maximum.accumulate(np.where(gap, 0, np.arange(len(full))))
        full[gap, 1:5] = full[at[gap], 4][:, None]
        full[gap, 5:] = 0
        full[:, 0] = part[0, 0] + HR * np.arange(len(full))
        yield full


def outcomes(x, rows, bar):
    """Gross factor, target reached and exit time of buying at the next open. A coin whose trading ends is
    sold at its last price."""
    tp, sl, hold = bar
    o, h, low, c = x[:, 1:5].T
    n = len(o)
    g, w, out = np.full(len(rows), np.nan), np.zeros(len(rows), bool), np.zeros(len(rows), int)
    live = np.flatnonzero(rows + 1 < n)
    for k in range(1, hold + 1):
        q = rows[live] + k
        gone = q >= n
        i = live[gone]
        g[i], out[i] = c[-1] / o[rows[i] + 1], n - 1
        live, q = live[~gone], q[~gone]
        p = o[rows[live] + 1]
        s = low[q] <= p * (1 - sl)
        t = (h[q] >= p * (1 + tp)) & ~s
        g[live[s]] = np.minimum(o[q[s]], p[s] * (1 - sl)) / p[s]
        g[live[t]] = 1 + tp
        w[live[t]] = True
        out[live[s | t]] = q[s | t]
        keep = ~(s | t)
        if k == hold:
            g[live[keep]] = c[q[keep]] / p[keep]
            out[live[keep]] = q[keep]
        live = live[keep]
    return g, w, x[0, 0] + HR * (out + 1)


def crossed(a, level):
    b = np.r_[np.nan, a[:-1]]
    return (a > level) & (b <= level)


def table():
    """One row per coin and hour of the months in which the coin was chosen."""
    btc = np.load(C / "full-BTC.npy")
    change = dict(zip(btc[:, 0].astype(int).tolist(), hourly_features(*btc[:, 1:6].T)[1].tolist()))
    extra = klines("BTCUSDT", "1h", HR, int(btc[-1, 0]) - 48 * HR, ms(END))
    change |= dict(zip(extra[24:, 0].astype(int).tolist(), np.log(extra[24:, 4] / extra[:-24, 4]).tolist()))
    member = {}
    for begin, names in universe().items():
        for n in names:
            member.setdefault(n, []).append(begin)
    ends = dict(months())
    parts = []
    for k, (name, begins) in enumerate(sorted(member.items())):
        for x in series(name):
            t = x[:, 0]
            mask = np.zeros(len(t), bool)
            for b in begins:
                mask |= (t + HR >= b) & (t + HR < ends[b])
            f, _ = hourly_features(*x[:, 1:6].T)
            f = np.column_stack([f, [change.get(int(v), np.nan) * 20 for v in t]])
            rows = np.flatnonzero(mask & ~np.isnan(f).any(1))
            if not len(rows):
                continue
            rsi = f[:, 5] * 20 + 50
            raw = {
                "masuk terus": np.ones(len(t), bool),
                "beli saat turun": crossed(rsi, 30),
                "beli saat turun, tren naik": crossed(rsi, 35) & (f[:, 8] > 0),
                "breakout 48 jam + volume": crossed(f[:, 9], 0) & (f[:, 12] > np.log(1.5)) & (f[:, 7] > 0),
            }
            entry = dict(
                coin=np.full(len(rows), k),
                t=t[rows] + HR,
                f=f[rows].clip(-5, 5).astype(np.float32),
                rank=f[rows, 12],
            )
            for n, v in raw.items():
                entry["r:" + n] = v[rows]
            for n, bar in BARS.items():
                entry["g:" + n], entry["w:" + n], entry["x:" + n] = outcomes(x, rows, bar)
            parts.append(entry)
    return {k: np.concatenate([p[k] for p in parts]) for k in parts[0]}


def expected(d, bar, kept):
    """Walk-forward logistic model on the chosen coins, refitted each quarter on finished trades."""
    g, w, x = d["g:" + bar], d["w:" + bar].astype(float), d["x:" + bar]
    ev, prob, base = np.full(len(g), -1.0), np.full(len(g), np.nan), np.full(len(g), np.nan)
    q = [ms(np.datetime64("2022-01") + np.timedelta64(3 * i, "M")) for i in range(21)]
    third = (d["t"] // HR) % 3 == 0
    for a, b in zip(q, q[1:]):
        tr = np.flatnonzero((x <= a) & ~np.isnan(g) & third)
        te = np.flatnonzero((d["t"] >= a) & (d["t"] < b))
        m, s = d["f"][tr].mean(0), d["f"][tr].std(0) + 1e-9
        z, y = np.c_[np.ones(len(tr)), (d["f"][tr] - m) / s], w[tr]
        c = np.zeros(z.shape[1])
        c[0] = np.log(y.mean() / (1 - y.mean()))
        for _ in range(6):
            p = 1 / (1 + np.exp(-z @ c))
            c += np.linalg.solve(
                (z * (p * (1 - p))[:, None]).T @ z + np.eye(len(c)) * 50, z.T @ (y - p) - 50 * np.r_[0, c[1:]]
            )
        p = 1 / (1 + np.exp(-np.c_[np.ones(len(te)), (d["f"][te] - m) / s] @ c))
        prob[te], base[te] = p, y.mean()
        ev[te] = (p * g[tr][y == 1].mean() + (1 - p) * g[tr][y == 0].mean()) * kept - 1
    return ev, prob, base


def portfolio(d, bar, chosen, rank, start, end, kept):
    """Five equal places; a full account skips signals, at the same hour the highest rank goes first."""
    i = np.flatnonzero(chosen & (d["t"] >= start) & (d["x:" + bar] < end) & ~np.isnan(d["g:" + bar]))
    i = i[np.lexsort((-rank[i], d["t"][i]))]
    t, x, g, coin = d["t"][i], d["x:" + bar][i], d["g:" + bar][i], d["coin"][i]
    held, cash, trades = {}, 1.0, []
    for j in range(len(i)):
        for c in [c for c, v in held.items() if v[0] <= t[j]]:
            cash += held.pop(c)[1]
        if len(held) >= SLOTS or coin[j] in held:
            continue
        # A place is a fifth of the account at cost; open results are not reinvested before they close.
        size = min(cash, (cash + sum(v[2] for v in held.values())) / SLOTS)
        value = size * g[j] * kept
        held[coin[j]] = (x[j], value, size)
        cash -= size
        trades.append((t[j], x[j], g[j] * kept - 1, value - size))
    r = np.array(trades).reshape(-1, 4)
    days = int((end - start) // DAY)
    curve = 1 + np.cumsum(np.bincount(((r[:, 1] - start) // DAY).astype(int), r[:, 3], days))
    change = np.diff(np.r_[1, curve]) / np.r_[1, curve[:-1]]
    v = r[:, 2]
    quarter = (r[:, 0] // (91.3125 * DAY)).astype(int)
    loss = -v[v < 0].sum()
    out = dict(
        n=len(v),
        hasil=curve[-1] - 1,
        expectancy=v.mean() if len(v) else 0,
        win=(v > 0).mean() if len(v) else 0,
        pf=v[v > 0].sum() / loss if loss else 0,
        dd=(1 - curve / np.maximum.accumulate(np.r_[1, curve])[1:]).max(),
        sharpe=change.mean() / change.std() * 365**0.5 if change.std() else 0,
        kuartal=np.mean([v[quarter == z].sum() > 0 for z in np.unique(quarter)]) if len(v) else 0,
    )
    if len(v) > 10:
        _, week = np.unique(r[:, 0] // (7 * DAY), return_inverse=True)
        total, count = np.bincount(week, v), np.bincount(week)
        z = np.random.default_rng(0).integers(0, len(count), (4000, len(count)))
        out["ci95"] = np.quantile(total[z].sum(1) / count[z].sum(1), [0.025, 0.975]).round(4).tolist()
    return {k: round(float(v), 4) if not isinstance(v, list) else v for k, v in out.items()}


def auc(p, y):
    r = np.argsort(np.argsort(p))
    return float((r[y].mean() - (y.sum() - 1) / 2) / (~y).sum())


def report():
    d = table()
    print("baris", len(d["t"]), "koin", len(np.unique(d["coin"])), flush=True)
    data = dict(np.load(C / "alt-daily.npz"))
    for period, (a, b) in PERIODS.items():
        moves, gone = [], 0
        for begin, names in universe().items():
            if ms(a) <= begin < ms(b):
                stop = dict(months())[begin]
                for n in names:
                    x = data[n]
                    x = x[(x[:, 0] >= begin) & (x[:, 0] < stop)]
                    moves.append(x[-1, 4] / x[0, 1] - 1 if len(x) else 0)
                    gone += data[n][-1, 0] < ms(END) - 2 * DAY
        m = np.array(moves).reshape(-1, TOP) if len(moves) % TOP == 0 else np.array(moves)[None]
        print(
            json.dumps(
                {
                    "periode": period,
                    "pegang 20 koin per bulan": float(np.prod(1 + m.mean(1)) - 1),
                    "median koin per bulan": float(np.median(moves)),
                    "porsi kini sudah dihapus": gone / len(moves),
                }
            )
        )
    rows = []
    for bar in BARS:
        ev, prob, base = expected(d, bar, COSTS["utama"])
        ok = (d["t"] >= ms("2024-01-01")) & ~np.isnan(d["g:" + bar]) & ~np.isnan(prob)
        y = d["w:" + bar][ok]
        gross = d["g:" + bar][ok] - 1
        print(
            json.dumps(
                {
                    "target": bar,
                    "auc uji": auc(prob[ok], y),
                    "brier lebih baik": float(
                        1 - ((prob[ok] - y) ** 2).mean() / ((base[ok] - y) ** 2).mean()
                    ),
                    "rata kotor semua jam": float(gross.mean()),
                    "peluang target": float(y.mean()),
                }
            ),
            flush=True,
        )
        rules = {n[2:]: (v, d["rank"]) for n, v in d.items() if n.startswith("r:")}
        rules["model, hasil > 0"] = (ev > 0, ev)
        rules["model, hasil > 1%"] = (ev > 0.01, ev)
        for name, (chosen, rank) in rules.items():
            res = {
                p: {c: portfolio(d, bar, chosen, rank, ms(a), ms(b), k) for c, k in COSTS.items()}
                for p, (a, b) in PERIODS.items()
            }
            rows.append((bar, name, res))
    rows.sort(key=lambda r: -r[2]["pilih"]["utama"]["sharpe"])
    for bar, name, res in rows:
        print(
            json.dumps(
                {
                    "target": bar,
                    "aturan": name,
                    "pilih": res["pilih"]["utama"],
                    "uji": res["uji"]["utama"],
                    **{
                        "uji " + c: [res["uji"][c][k] for k in ("hasil", "expectancy", "pf")]
                        for c in COSTS
                        if c != "utama"
                    },
                }
            )
        )


if __name__ == "__main__":
    {"daily": daily, "hourly": hourly, "report": report}[sys.argv[2]]()

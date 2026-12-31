"""Would limit orders at Indodax's maker fee make the rule of virtual account 4 pay?

Usage: python limit_orders.py CACHE_DIR   (after ``entry_frequency.py CACHE_DIR fetch`` and ``features``)

Same model, hourly entry check and barriers as account 4; only the orders differ. A limit order is filled only
when a later candle trades clearly THROUGH its price, because touching it says nothing about the queue. Stops
and time limits stay market orders. Plan and rule: docs/paper-trading/ORDER_LIMIT.md, committed first.
"""

import json

import numpy as np
from entry_frequency import A, C, HOLD, KEPT, MIN, PERIODS, SL, T0, TP, ms, summary, weekly

EXCHANGE = 0.000111  # exchange fee per side
TAX = 0.0021  # on sales
MAKER, TAKER = 0.001 + EXCHANGE, 0.002 + EXCHANGE
SLIP = 0.001  # half spread and slippage of a market order
THROUGH = 0.0005
# name: (discount of the limit buy or None for a market buy, minutes to wait, market buy after that, limit target)
RULES = {
    "pasar semua": (None, 0, False, False),
    "beli pasar, target limit": (None, 0, False, True),
    "beli limit -0,05% 60 menit": (0.0005, 60, False, True),
    "beli limit -0,3% 60 menit": (0.003, 60, False, True),
    "beli limit -0,05% 15 menit lalu pasar": (0.0005, 15, True, True),
}
BASE = "pasar semua"


def bought(maker):
    return 1 / (1 + MAKER) if maker else 1 / ((1 + SLIP) * (1 + TAKER))


def sold(maker):
    return 1 - MAKER - TAX if maker else (1 - SLIP) * (1 - TAKER - TAX)


def simulate(x, wanted, start, end, rule, extra=0.0):
    """Trades as (entry, exit, net factor), and the result each missed order would have had as a market buy."""
    o, h, low = x
    discount, wait, fallback, limit_target = rule
    picks = np.flatnonzero(wanted[start:end]) + start
    trades, missed = [], []
    free = start
    while True:
        j = np.searchsorted(picks, free)
        if j >= len(picks):
            break
        first = picks[j] + 1
        if first + wait + HOLD * 60 + 3 >= end:
            break
        entry, price, maker = first, o[first], False
        if discount is not None:
            price *= 1 - discount
            hit = np.flatnonzero(low[first : first + wait] <= price * (1 - THROUGH))
            if len(hit):
                entry, maker = first + hit[0], True
            elif fallback:
                entry = first + wait
                price = o[entry]
            else:
                out, value, _ = leave(o, h, low, first, o[first], False, limit_target)
                missed.append(value)
                free = first + wait
                continue
        out, value, limit_exit = leave(o, h, low, entry, price, maker, limit_target)
        trades.append((entry, out, value * bought(maker) * sold(limit_exit) - extra))
        free = out
    return np.array(trades).reshape(-1, 3), missed


def leave(o, h, low, entry, price, inside, limit_target):
    """(exit minute, gross factor, sold by limit order). ``inside``: bought within the candle ``entry``, so
    that candle can still hit the stop but its high may be older than the purchase."""
    end = entry + HOLD * 60
    stop = np.flatnonzero(low[entry:end] <= price * (1 - SL))
    reach = price * (1 + TP) * (1 + THROUGH if limit_target else 1)
    begin = entry + inside
    top = np.flatnonzero(h[begin:end] >= reach)
    s = entry + stop[0] if len(stop) else end
    t = begin + top[0] if len(top) else end
    if t < s and limit_target:
        return t + 1, 1 + TP, True
    out = min(s, t) + (2 if min(s, t) < end else 1)
    return out, o[out] / price, False


def gate(ev, rule, own_cost):
    """The account's own threshold, or the one that fits the fees of this rule (exit at the market price)."""
    if not own_cost:
        return ev > 0
    return ev > KEPT["ajaib"] / (bought(rule[0] is not None and not rule[2]) * sold(False)) - 1


def main():
    data = {a: tuple(np.load(C / f"min-{a}.npy", mmap_mode="r")[:, k].copy() for k in range(3)) for a in A}
    ev = {a: np.load(C / f"ev-{a}.npy") for a in A}
    minute = np.arange(len(ev["BTC"])) % 60
    for period, (a, b) in PERIODS.items():
        s, e = (ms(a) - T0) // MIN, (ms(b) - T0) // MIN
        base = None
        for own_cost in (False, True):
            for name, rule in RULES.items():
                good = {k: gate(ev[k], rule, own_cost) for k in A}
                results = []
                for phase in range(60):
                    runs = [simulate(data[k], good[k] & (minute == phase), s, e, rule) for k in A]
                    res, curve = summary([t for t, _ in runs], s, e, 1.0)
                    results.append(res)
                    if phase == 0:
                        main_res, main_curve = res, curve
                        missed = [v for _, m in runs for v in m]
                        gross = [v - 1 for t, _ in runs for v in t[:, 2]]
                if base is None:
                    base = main_curve
                stress = [simulate(data[k], good[k] & (minute == 0), s, e, rule, 0.003)[0] for k in A]
                d = weekly(main_curve) - weekly(base)
                k = len(d) // 2
                blocks = d[: 2 * k].reshape(k, 2).sum(1)
                rng = np.random.default_rng(0)
                boot = blocks[rng.integers(0, k, (10_000, k))].mean(1) * 26
                r = np.array(gross)
                own = r[rng.integers(0, len(r), (10_000, len(r)))].mean(1) if len(r) else np.zeros(1)
                spread = {
                    q: np.quantile([x[q] for x in results], [0.05, 0.5, 0.95]).round(4).tolist()
                    for q in ("hasil", "expectancy", "sharpe")
                }
                print(
                    json.dumps(
                        {
                            "periode": period,
                            "ambang": "sesuai biaya" if own_cost else "akun 4",
                            "aturan": name,
                            **{q: round(v, 4) for q, v in main_res.items()},
                            "expectancy ci95": np.quantile(own, [0.025, 0.975]).round(4).tolist(),
                            "stress": round(summary(stress, s, e, 1.0)[0]["expectancy"], 4),
                            "tak terisi": len(missed),
                            "tak terisi, hasil kotor": round(float(np.mean(missed)) - 1, 4)
                            if missed
                            else None,
                            "selisih tahunan": [
                                round(float(v), 4)
                                for v in (blocks.mean() * 26, *np.quantile(boot, [0.025, 0.975]))
                            ],
                            "60 menit mulai p5/median/p95": spread,
                            "untung dari 60": sum(x["hasil"] > 0 for x in results),
                        }
                    ),
                    flush=True,
                )


if __name__ == "__main__":
    main()

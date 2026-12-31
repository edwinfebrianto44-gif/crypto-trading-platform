"""Does the news reading add anything? The same hours, the same model form, with and without LLM features.

Part of the locked protocol: arms, horizons, looks and pass criteria were fixed before the first result
(docs/paper-trading/PENGAMAT_LLM.md). History (news stored since 17 December 2026) only trains and explores.
Every hour after the start of the live observation is out of sample from the first day. Verdicts exist only at
the planned looks; the numbers between them are shown as provisional.

Pure Python on purpose: the project environment has no numerical library, and the sample is small.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
import sys
import time
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import httpx

from app.observer.analysis import ASSETS
from app.observer.baseline import HISTORY, KEPT, Bar, Baseline, day_change, features, outcome
from app.observer.features import (
    HOUR_MS,
    SPECIFIC,
    Effect,
    Keyword,
    first_of_cluster,
    keyword_features,
    llm_features,
    protocol_hash,
)
from app.observer.store import DB_NAME, STATE_DIR, effects, keywords, read_only, valid_hours

KLINES: Final = "https://data-api.binance.vision/api/v3/klines"
DAY_MS: Final = 24 * HOUR_MS
FIVE_MS: Final = 300_000
BLOCK_MS: Final = 4 * DAY_MS  # one label lasts up to 96 hours: shorter blocks would not be independent
BLOCK_MIN_HOURS: Final = 48
LOOKS: Final = (6, 10, 15, 20, 30)  # independent live blocks at which a verdict may be given
LOOK_ALPHA: Final = 0.01  # one-sided, per look: 5 % over all five
FUTILITY_FROM: Final = 10
MIN_GAIN: Final = 0.01  # smallest relative Brier gain worth having
RIDGE: Final = 0.05
WARM_UP_MS: Final = DAY_MS  # the first day of history starts without earlier news
# Horizon in hours and the block length in days whose results are treated as independent.
HORIZONS: Final = ((1, 1), (4, 1), (12, 1), (24, 2), (72, 4), (168, 8))
MAIN_HORIZON: Final = 24
MIN_EVENTS: Final = 100
MIN_GROUP: Final = 20
MIN_TRADES: Final = 30
ARMS: Final = {
    "statistik": (),
    "statistik+LLM": (0, 1, 2, 3),
    "statistik+non-LLM": (4, 5, 6, 7),
    "statistik+non-LLM+LLM": (0, 1, 2, 3, 4, 5, 6, 7),
}
A, B, C, D = ARMS


# --- statistics


def _beta_fraction(a: float, b: float, x: float) -> float:
    c, d = 1.0, 1 - (a + b) * x / (a + 1)
    d = 1 / (d if abs(d) > 1e-30 else 1e-30)
    h = d
    for m in range(1, 300):
        for top in (
            m * (b - m) * x / ((a + 2 * m - 1) * (a + 2 * m)),
            -(a + m) * (a + b + m) * x / ((a + 2 * m) * (a + 2 * m + 1)),
        ):
            d = 1 + top * d
            c = 1 + top / c
            d = 1 / (d if abs(d) > 1e-30 else 1e-30)
            c = c if abs(c) > 1e-30 else 1e-30
            h *= d * c
        if abs(d * c - 1) < 1e-12:
            break
    return h


def t_quantile(p: float, df: int) -> float:
    """Upper quantile of Student's t for ``p`` > 0.5."""

    def cdf(t: float) -> float:
        x, a, b = df / (df + t * t), df / 2, 0.5
        front = math.exp(
            math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x)
        )
        if x < (a + 1) / (a + b + 2):
            tail = front * _beta_fraction(a, b, x) / a
        else:
            tail = 1 - front * _beta_fraction(b, a, 1 - x) / b
        return 1 - tail / 2

    low, high = 1e-9, 1e6
    for _ in range(200):
        middle = math.sqrt(low * high)
        low, high = (middle, high) if cdf(middle) < p else (low, middle)
    return high


@dataclass(frozen=True, slots=True)
class Interval:
    mean: float
    low: float
    high: float
    n: int
    blocks: int

    def json(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in ("mean", "low", "high", "n", "blocks")}


def interval(values: Iterable[tuple[int, float]], alpha: float = 0.025) -> Interval | None:
    """Mean of (block, value) pairs with a two-sided ``1 - 2 * alpha`` interval that treats a block, not a
    value, as one observation. None below three blocks."""
    sums: dict[int, list[float]] = defaultdict(lambda: [0.0, 0.0])
    for block, value in values:
        sums[block][0] += value
        sums[block][1] += 1
    k = len(sums)
    if k < 3:
        return None
    n = sum(c for _, c in sums.values())
    mean = sum(s for s, _ in sums.values()) / n
    error = math.sqrt(k / (k - 1) * sum((s - mean * c) ** 2 for s, c in sums.values())) / n
    width = t_quantile(1 - alpha, k - 1) * error
    return Interval(mean, mean - width, mean + width, int(n), k)


def _solve(matrix: list[list[float]], right: list[float]) -> list[float]:
    n = len(right)
    rows = [[*r, v] for r, v in zip(matrix, right, strict=True)]
    for i in range(n):
        pivot = max(range(i, n), key=lambda r: abs(rows[r][i]))
        rows[i], rows[pivot] = rows[pivot], rows[i]
        for r in range(i + 1, n):
            factor = rows[r][i] / rows[i][i]
            for c in range(i, n + 1):
                rows[r][c] -= factor * rows[i][c]
    result = [0.0] * n
    for i in reversed(range(n)):
        result[i] = (rows[i][n] - sum(rows[i][c] * result[c] for c in range(i + 1, n))) / rows[i][i]
    return result


def _probability(z: float) -> float:
    return 1 / (1 + math.exp(-max(-30.0, min(30.0, z))))


def fit(xs: Sequence[Sequence[float]], ys: Sequence[bool]) -> Callable[[Sequence[float]], float]:
    """Ridge logistic regression on standardised inputs; the intercept is not shrunk."""
    n, k = len(xs), len(xs[0])
    mean = [sum(x[j] for x in xs) / n for j in range(k)]
    spread = [math.sqrt(sum((x[j] - mean[j]) ** 2 for x in xs) / n) for j in range(k)]
    # A feature that never varied in training carries no information; it must not explode later.
    scale = [1 / s if s > 1e-9 else 0.0 for s in spread]
    rows = [[1.0, *((x[j] - mean[j]) * scale[j] for j in range(k))] for x in xs]
    weights = [0.0] * (k + 1)
    for _ in range(8):
        gradient = [0.0] * (k + 1)
        hessian = [[0.0] * (k + 1) for _ in range(k + 1)]
        for row, y in zip(rows, ys, strict=True):
            p = _probability(sum(map(float.__mul__, weights, row)))
            error, curve = p - y, p * (1 - p)
            for i, value in enumerate(row):
                gradient[i] += error * value
                part = curve * value
                line = hessian[i]
                for j in range(i + 1):
                    line[j] += part * row[j]
        for i in range(k + 1):
            for j in range(i):
                hessian[j][i] = hessian[i][j]
            penalty = RIDGE * n if i else 1e-9
            gradient[i] += penalty * weights[i]
            hessian[i][i] += penalty
        step = _solve(hessian, gradient)
        weights = [w - s for w, s in zip(weights, step, strict=True)]
        if max(map(abs, step)) < 1e-7:
            break

    def predict(x: Sequence[float]) -> float:
        z = sum(w * (v - m) * s for w, v, m, s in zip(weights[1:], x, mean, scale, strict=True))
        return _probability(weights[0] + z)

    return predict


# --- data


def klines(client: httpx.Client, asset: str, interval_: str, step: int, start: int, end: int) -> list[Bar]:
    """Closed public candles in [start, end)."""
    found: list[Bar] = []
    while start < end:
        params: dict[str, str | int] = {
            "symbol": f"{asset}USDT",
            "interval": interval_,
            "startTime": start,
            "limit": 1000,
        }
        response = client.get(KLINES, params=params)
        response.raise_for_status()
        rows: list[list[Any]] = response.json()
        found += [Bar(int(r[0]), *(float(v) for v in r[1:6])) for r in rows if int(r[0]) + step <= end]
        if len(rows) < 1000:
            break
        start = int(rows[-1][0]) + step
    return found


@dataclass(slots=True)
class Row:
    asset: str
    at_ms: int
    score: float
    extra: list[float]
    won: bool
    gross: float
    exit_ms: int
    live: bool
    predicted: dict[str, float] = field(default_factory=dict)


@dataclass(slots=True)
class Data:
    live_from: int
    hours: set[int]
    effects: list[Effect]
    news: list[Keyword]
    snapshots: dict[str, list[tuple[int, float]]]


def load(live: sqlite3.Connection, history: sqlite3.Connection | None) -> Data:
    """Both databases as one stream. A story already in the history is not counted again when the live
    feeds still show it on the first day."""
    live_from = int(live.execute("SELECT value FROM meta WHERE key = 'started_ms'").fetchone()[0])
    hours, found, news = valid_hours(live), effects(live), keywords(live)
    snapshots: dict[str, list[tuple[int, float]]] = defaultdict(list)
    if history is not None:
        old = {u for (u,) in history.execute("SELECT url FROM items")}
        again = {c for u, c in live.execute("SELECT url, cluster FROM items WHERE id = cluster") if u in old}
        found = [e for e in found if e.cluster not in again]
        news = [k for k in news if k.cluster not in again]
        shift = 1_000_000_000
        found = [_moved(e, shift) for e in effects(history)] + found
        news = [
            Keyword(k.cluster + shift, k.assets, k.sign, k.at_ms, k.seen_ms) for k in keywords(history)
        ] + news
        hours |= {h for h in valid_hours(history) if h < live_from}
    for db in (history, live):
        if db is not None:
            for ts, name, value in db.execute("SELECT ts_ms, name, value FROM snapshots ORDER BY ts_ms"):
                snapshots[name].append((ts, value))
    return Data(live_from, hours, first_of_cluster(found), news, snapshots)


def _moved(e: Effect, shift: int) -> Effect:
    return Effect(
        *(e.cluster + shift, e.asset, e.link, e.sign, e.strength, e.duration, e.novelty),
        *(e.event_type, e.at_ms, e.ready_ms),
    )


def _latest(series: Sequence[tuple[int, float]], at_ms: int, neutral: float) -> float:
    """Last value known at ``at_ms``, not older than two days."""
    i = bisect_left(series, (at_ms, math.inf)) - 1
    return series[i][1] if i >= 0 and at_ms - series[i][0] < 2 * DAY_MS else neutral


def build(data: Data, candles: dict[str, list[Bar]], model: Baseline, cache: dict[str, float]) -> list[Row]:
    """One row per asset and valid hour whose result is known. The decision is at the hour; the last candle
    used is the one that has just closed, and the entry is the next candle's open."""
    rows = []
    index = {a: {b.open_ms: i for i, b in enumerate(bars)} for a, bars in candles.items()}
    mine = {a: [e for e in data.effects if e.asset == a] for a in ASSETS}
    for hour in sorted(data.hours):
        btc_at = index["BTC"].get(hour)
        if btc_at is None or btc_at < 1500:
            continue
        btc = day_change(candles["BTC"][btc_at - 25 : btc_at])
        for asset in ASSETS:
            i = index[asset].get(hour)
            # Only hours whose full 96 hours have passed: of the later ones, just the quick results are known.
            if i is None or i + model.max_hours > len(candles[asset]):
                continue
            result = outcome(model, candles[asset], i)
            if result is None:
                continue
            key = f"{asset}:{hour}"
            if key not in cache:
                try:
                    cache[key] = model.score(features(candles[asset][max(0, i - HISTORY) : i], btc))
                except ValueError:
                    continue
            tone, count = keyword_features(data.news, asset, hour)
            fear = _latest(data.snapshots.get("fear_greed", ()), hour, 50.0) / 50 - 1
            funding = _latest(data.snapshots.get(f"funding:{asset}", ()), hour, 0.0) * 1e4
            gross, won, end = result
            extra = [*llm_features(mine[asset], hour), tone, count, fear, max(-3.0, min(3.0, funding))]
            exit_ms = candles[asset][end].open_ms + HOUR_MS
            rows.append(Row(asset, hour, cache[key], extra, won, gross, exit_ms, hour >= data.live_from))
    return rows


# --- predictions


def _inputs(row: Row, arm: str, extra: Sequence[float] | None = None) -> list[float]:
    values = row.extra if extra is None else extra
    return [row.score, *(values[i] for i in ARMS[arm])]


def _block(at_ms: int, start: int) -> int:
    return (at_ms - start) // BLOCK_MS


def _trainable(rows: Sequence[Row]) -> bool:
    return len(rows) >= 200 and 20 <= sum(r.won for r in rows) <= len(rows) - 20


def predict_live(rows: list[Row], live_from: int, arms: Sequence[str] = tuple(ARMS)) -> None:
    """Walk forward: each live block uses a model of rows whose 96 hours ended before the block began."""
    blocks: dict[int, list[Row]] = defaultdict(list)
    for row in rows:
        if row.live:
            blocks[_block(row.at_ms, live_from)].append(row)
    for number, block in sorted(blocks.items()):
        start = live_from + number * BLOCK_MS
        known = [r for r in rows if r.at_ms + BLOCK_MS <= start]
        if _trainable(known):
            _apply(known, block, arms)


def predict_history(rows: list[Row], start: int) -> None:
    """Exploration only: leave out one block, and every row whose result overlaps it."""
    old = [r for r in rows if not r.live]
    for number in sorted({_block(r.at_ms, start) for r in old}):
        begin, end = start + number * BLOCK_MS, start + (number + 1) * BLOCK_MS
        block = [r for r in old if begin <= r.at_ms < end]
        known = [r for r in old if r.at_ms + BLOCK_MS <= begin or r.at_ms >= end + BLOCK_MS]
        if _trainable(known):
            _apply(known, block, tuple(ARMS))


def _apply(known: Sequence[Row], block: Sequence[Row], arms: Sequence[str]) -> None:
    ys = [r.won for r in known]
    for arm in arms:
        model = fit([_inputs(r, arm) for r in known], ys)
        for row in block:
            row.predicted[arm] = model(_inputs(row, arm))


# --- results


def calibration(pairs: Sequence[tuple[float, bool]]) -> float:
    """Expected calibration error over ten equally filled bins."""
    ordered = sorted(pairs)
    n = len(ordered)
    total = 0.0
    for i in range(10):
        part = ordered[i * n // 10 : (i + 1) * n // 10]
        if part:
            total += abs(sum(p for p, _ in part) - sum(y for _, y in part))
    return total / n


def ranking(pairs: Sequence[tuple[float, bool]]) -> float | None:
    """AUC: chance that a hit had the higher probability."""
    ordered = sorted(pairs)
    hits = sum(y for _, y in ordered)
    if not hits or hits == len(ordered):
        return None
    total, i = 0.0, 0
    while i < len(ordered):
        j = i
        while j < len(ordered) and ordered[j][0] == ordered[i][0]:
            j += 1
        total += (i + j + 1) / 2 * sum(y for _, y in ordered[i:j])
        i = j
    return (total - hits * (hits + 1) / 2) / (hits * (len(ordered) - hits))


def trade(rows: Sequence[Row], arm: str, model: Baseline, cost: str) -> dict[str, Any]:
    """Replay of the account rule: one position per asset, buy when the expected result after costs is
    positive. Five equal parts; the draw-down is measured at closed trades."""
    results: list[tuple[int, str, float]] = []
    for asset in ASSETS:
        free = 0
        for row in rows:
            if row.asset != asset or row.at_ms < free or arm not in row.predicted:
                continue
            if model.expected(row.predicted[arm]) > 0:
                results.append((row.exit_ms, asset, row.gross * KEPT[cost] - 1))
                free = row.exit_ms
    parts = dict.fromkeys(ASSETS, 1.0)
    peak, drop = 1.0, 0.0
    for _, asset, value in sorted(results):
        parts[asset] *= 1 + value
        level = sum(parts.values()) / len(parts)
        peak = max(peak, level)
        drop = max(drop, 1 - level / peak)
    gains = sum(v for _, _, v in results if v > 0)
    losses = -sum(v for _, _, v in results if v < 0)
    n = len(results)
    return {
        "n": n,
        "expectancy": sum(v for _, _, v in results) / n if n else None,
        "profit_factor": gains / losses if losses else None,
        "win": sum(v > 0 for _, _, v in results) / n if n else None,
        "drawdown": drop,
        "return": sum(parts.values()) / len(parts) - 1,
    }


def _brier(row: Row, arm: str) -> float:
    return (row.predicted[arm] - row.won) ** 2


def compare(rows: Sequence[Row], start: int, model: Baseline, alpha: float) -> dict[str, Any]:
    """Every arm on exactly the same hours, and the paired Brier gain of the LLM features."""
    scored = [r for r in rows if len(r.predicted) == len(ARMS)]
    if not scored:
        return {"n": 0, "blocks": 0}
    hours: dict[int, set[int]] = defaultdict(set)
    for r in scored:
        hours[_block(r.at_ms, start)].add(r.at_ms)
    full = {b for b, h in hours.items() if len(h) >= BLOCK_MIN_HOURS}
    scored = [r for r in scored if _block(r.at_ms, start) in full]
    if not scored:
        return {"n": 0, "blocks": 0}
    arms = {}
    for arm in ARMS:
        pairs = [(r.predicted[arm], r.won) for r in scored]
        arms[arm] = {
            "brier": sum(_brier(r, arm) for r in scored) / len(scored),
            "ece": calibration(pairs),
            "auc": ranking(pairs),
            "trades": {cost: trade(scored, arm, model, cost) for cost in KEPT},
        }
    raw = [(_probability(r.score), r.won) for r in scored]

    def gain(better: str, base: str) -> dict[str, Any] | None:
        found = interval(
            ((_block(r.at_ms, start), _brier(r, base) - _brier(r, better)) for r in scored), alpha
        )
        return found.json() if found else None

    per_asset = {}
    for asset in ASSETS:
        own = [r for r in scored if r.asset == asset]
        if own:
            per_asset[asset] = sum(_brier(r, A) - _brier(r, B) for r in own) / len(own)
    return {
        "n": len(scored),
        "blocks": len(full),
        "from_ms": min(r.at_ms for r in scored),
        "to_ms": max(r.at_ms for r in scored),
        "base_rate": sum(r.won for r in scored) / len(scored),
        "original": {"brier": sum((p - y) ** 2 for p, y in raw) / len(raw), "ece": calibration(raw)},
        "arms": arms,
        "gain": gain(B, A),
        "gain_over_non_llm": gain(D, C),
        "gain_per_asset": per_asset,
    }


def impact(
    found: Sequence[Effect], prices: dict[str, list[Bar]], since: int, until: int, alpha: float = 0.025
) -> dict[str, Any]:
    """Price moves after a reading was available, in the direction the model stated.

    A move is measured from the first 5-minute open after the reading. News specific to another asset than BTC
    is measured against BTC, and the average move of the period is taken out, so a rising market is not
    mistaken for good reading. ``before``: the move from one hour before publication until the reading."""
    opens = {a: [b.open for b in bars] for a, bars in prices.items()}
    first = prices["BTC"][0].open_ms
    last = min(len(o) for o in opens.values())

    def at(ms: int) -> int:
        return -((first - ms) // FIVE_MS)

    begin, stop = max(0, at(since)), min(last, at(until))
    events = [e for e in found if e.sign and e.strength and since <= e.ready_ms < until]
    groups: dict[str, list[Effect]] = defaultdict(list)
    for e in events:
        kind = "langsung" if e.link in SPECIFIC else "tidak langsung"
        for name in ("semua", kind, f"aset:{e.asset}", f"jenis:{e.event_type}", f"durasi:{e.duration}"):
            groups[name].append(e)
    drift: dict[tuple[str, bool, int], float] = {}

    def move(e: Effect, i: int, j: int) -> float:
        own = opens[e.asset][j] / opens[e.asset][i] - 1
        relative = e.link in SPECIFIC and e.asset != "BTC"
        length = j - i
        key = (e.asset, relative, length)
        if key not in drift:
            total, count = 0.0, 0
            for k in range(begin, stop - length, 12):
                value = opens[e.asset][k + length] / opens[e.asset][k] - 1
                if relative:
                    value -= opens["BTC"][k + length] / opens["BTC"][k] - 1
                total, count = total + value, count + 1
            drift[key] = total / count if count else 0.0
        if relative:
            own -= opens["BTC"][j] / opens["BTC"][i] - 1
        return own - drift[key]

    result: dict[str, Any] = {}
    moves: dict[str, list[tuple[Effect, float]]] = {}
    for hours, _ in HORIZONS:
        step = hours * 12
        kept = [(e, i) for e in events if (i := at(e.ready_ms)) >= 0 and i + step < last]
        moves[str(hours)] = [(e, e.sign * move(e, i, i + step)) for e, i in kept]
    before = [(e, i, j) for e in events if 0 <= (i := at(e.at_ms) - 12) < (j := at(e.ready_ms)) < last]
    # The window before differs per item; the drift of a few hours is negligible against the move.
    moves["before"] = [
        (
            e,
            e.sign
            * (
                opens[e.asset][j] / opens[e.asset][i]
                - (opens["BTC"][j] / opens["BTC"][i] if e.link in SPECIFIC and e.asset != "BTC" else 1.0)
            ),
        )
        for e, i, j in before
    ]
    lengths = {**{str(h): d for h, d in HORIZONS}, "before": 1}
    for name, chosen in sorted(groups.items(), key=lambda g: (":" in g[0], g[0])):
        members = set(map(id, chosen))
        if len(chosen) < (MIN_GROUP if ":" in name else 1):
            continue
        entry: dict[str, Any] = {"events": len(chosen)}
        for horizon, values in moves.items():
            days = lengths[horizon]
            found_ = interval(
                ((e.ready_ms // (days * DAY_MS), v) for e, v in values if id(e) in members), alpha
            )
            entry[horizon] = found_.json() if found_ else None
        result[name] = entry
    return result


def placebo(rows: list[Row], live_from: int, real: float) -> float:
    """Share of time-shifted LLM features that gain at least as much as the real ones. A shift keeps the
    shape of the features and breaks only their link with what happened next."""
    per_asset = {a: [r for r in rows if r.asset == a] for a in ASSETS}
    count = min(len(r) for r in per_asset.values())
    shifts = [96 + (count - 192) * k // 39 for k in range(40)] if count > 400 else []
    if not shifts:
        return 1.0
    beaten = 0
    for shift in shifts:
        moved: list[Row] = []
        for own in per_asset.values():
            for i, r in enumerate(own):
                source = own[(i + shift) % len(own)].extra
                copy = Row(r.asset, r.at_ms, r.score, source, r.won, r.gross, r.exit_ms, r.live)
                copy.predicted[A] = r.predicted.get(A, -1.0)
                moved.append(copy)
        predict_live(moved, live_from, (B,))
        used = [r for r in moved if B in r.predicted and r.predicted[A] >= 0]
        gain = sum(_brier(r, A) - _brier(r, B) for r in used) / max(1, len(used))
        beaten += gain >= real
    return (1 + beaten) / (1 + len(shifts))


def criteria(live: dict[str, Any], effect: dict[str, Any], chance: float) -> list[dict[str, Any]]:
    """The pass criteria, all required. ``ok`` is None while there are too few data to judge."""
    base, new = live["arms"][A], live["arms"][B]
    gain, over = live["gain"], live["gain_over_non_llm"]
    main = effect.get("semua", {}).get(str(MAIN_HORIZON))
    money, stress = new["trades"]["ajaib"], new["trades"]["stress"]
    old = base["trades"]["ajaib"]
    enough = money["n"] >= MIN_TRADES
    rows: list[tuple[str, str, bool | None]] = [
        (
            f"Informasi baru: harga bergerak searah {MAIN_HORIZON} jam setelah dibaca, batas bawah > 0",
            f"{main['mean']:+.2%} (batas bawah {main['low']:+.2%}, {main['n']} dampak)" if main else "-",
            main["low"] > 0 if main and main["n"] >= MIN_EVENTS else None,
        ),
        (
            f"Brier membaik minimal {MIN_GAIN:.0%} dan batas bawah > 0",
            f"{gain['mean'] / base['brier']:+.2%} (batas bawah {gain['low'] / base['brier']:+.2%})"
            if gain
            else "-",
            gain["low"] > 0 and gain["mean"] >= MIN_GAIN * base["brier"] if gain else None,
        ),
        (
            "Kalibrasi: ECE maksimal 10 poin, tidak lebih buruk dari tanpa LLM + 1 poin",
            f"{new['ece']:.1%} dibanding {base['ece']:.1%}",
            new["ece"] <= 0.10 and new["ece"] <= base["ece"] + 0.01,
        ),
        (
            "Membaik pada minimal 3 dari 5 aset",
            f"{sum(v > 0 for v in live['gain_per_asset'].values())} aset",
            sum(v > 0 for v in live["gain_per_asset"].values()) >= 3,
        ),
        (
            "Tetap membantu di atas data non-LLM (kata kunci, Fear & Greed, funding)",
            f"{over['mean'] / live['arms'][C]['brier']:+.2%}" if over else "-",
            over["mean"] > 0 if over else None,
        ),
        ("Uji plasebo: p maksimal 0,05", f"p = {chance:.2f}", chance <= 0.05),
        (
            f"Expectancy bersih > 0 dan tidak kalah dari tanpa LLM (minimal {MIN_TRADES} transaksi)",
            f"{money['expectancy']:+.2%}, {money['n']} transaksi" if money["n"] else "0 transaksi",
            money["expectancy"] > 0 and (old["n"] < 10 or money["expectancy"] >= old["expectancy"])
            if enough
            else None,
        ),
        (
            "Expectancy tetap > 0 dengan biaya +0,3%",
            f"{stress['expectancy']:+.2%}" if stress["n"] else "-",
            stress["expectancy"] > 0 if enough else None,
        ),
        (
            "Profit factor minimal 1,2",
            f"{money['profit_factor']:.2f}" if money["profit_factor"] else "-",
            (money["profit_factor"] is None or money["profit_factor"] >= 1.2) if enough else None,
        ),
        (
            "Drawdown maksimal 20%",
            f"{money['drawdown']:.1%}",
            money["drawdown"] <= 0.20 if enough else None,
        ),
    ]
    return [{"name": n, "value": v, "ok": ok} for n, v, ok in rows]


def verdict(checks: Sequence[dict[str, Any]], live: dict[str, Any], blocks: int) -> str:
    """``lulus``, ``gagal`` or ``lanjut``. Futility: even the upper bound is below a useful gain."""
    if all(c["ok"] for c in checks):
        return "lulus"
    gain = live["gain"]
    useless = gain is not None and gain["high"] < MIN_GAIN * live["arms"][A]["brier"]
    if blocks >= LOOKS[-1] or (blocks >= FUTILITY_FROM and useless):
        return "gagal"
    return "lanjut"


def _report(number: int, look: dict[str, Any], live: dict[str, Any], effect: dict[str, Any]) -> str:
    """The questions of the study, answered from the numbers of one look."""
    word = {
        "lulus": "LULUS: boleh diuji sebagai akun virtual baru, bukan live trading",
        "gagal": "TIDAK LULUS: LLM tidak dipakai",
        "lanjut": "BELUM CUKUP BUKTI: pengumpulan data dilanjutkan",
    }[look["verdict"]]
    mark = {True: "lolos", False: "gagal", None: "belum bisa dinilai"}

    def cell(x: dict[str, Any] | None) -> str:
        return f"{x['mean']:+.2%} ({x['low']:+.2%} s.d. {x['high']:+.2%})" if x else "-"

    lines = [
        f"# Laporan pengamat LLM, {number} blok independen",
        "",
        f"**Putusan: {word}**",
        "",
        "Interval di laporan ini 98%, karena putusan boleh diambil pada lima waktu. Hanya data baru.",
        "",
        "| Kriteria | Hasil | Status |",
        "|---|---|---|",
        *(f"| {c['name']} | {c['value']} | {mark[c['ok']]} |" for c in look["criteria"]),
        "",
        "## Dampak setelah berita dibaca (searah pernyataan LLM, tanpa arah pasar)",
        "",
        "| Kelompok | Dampak | Sebelum dibaca | " + " | ".join(f"{h} jam" for h, _ in HORIZONS) + " |",
        "|---|---|---|" + "---|" * len(HORIZONS),
        *(
            f"| {name} | {g['events']} | {cell(g['before'])} | "
            + " | ".join(cell(g[str(h)]) for h, _ in HORIZONS)
            + " |"
            for name, g in effect.items()
        ),
        "",
        "Kelompok aset, jenis, dan durasi adalah eksplorasi: dengan sebanyak ini perbandingan, sebagian bisa",
        "terlihat berarti karena kebetulan.",
        "",
        "## Model dengan dan tanpa LLM, jam yang sama",
        "",
        "| Model | Brier | ECE | Transaksi | Expectancy | Profit factor | Drawdown |",
        "|---|---|---|---|---|---|---|",
    ]
    for arm, r in live["arms"].items():
        t = r["trades"]["ajaib"]
        money = f"{t['expectancy']:+.2%}" if t["n"] else "-"
        factor = f"{t['profit_factor']:.2f}" if t["profit_factor"] else "-"
        lines.append(
            f"| {arm} | {r['brier']:.4f} | {r['ece']:.1%} | {t['n']} | {money} | {factor} | "
            f"{t['drawdown']:.1%} |"
        )
    return "\n".join([*lines, ""])


def evaluate(folder: Path, client: httpx.Client, now_ms: int) -> dict[str, Any]:
    history_path = folder / "history.sqlite3"
    with closing(read_only(folder / DB_NAME)) as live_db:
        locked = live_db.execute("SELECT value FROM meta WHERE key = 'protocol'").fetchone()[0]
        if locked != protocol_hash():
            raise SystemExit("protokol berubah setelah pengamatan dimulai; evaluasi dihentikan")
        if history_path.exists():
            with closing(read_only(history_path)) as history_db:
                data = load(live_db, history_db)
        else:
            data = load(live_db, None)
    model = Baseline.load()
    now_hour = now_ms // HOUR_MS * HOUR_MS
    start = min(data.hours, default=now_hour)
    candles = {a: klines(client, a, "1h", HOUR_MS, start - (HISTORY + 1) * HOUR_MS, now_hour) for a in ASSETS}
    five_from = (start - 2 * DAY_MS) // FIVE_MS * FIVE_MS
    prices = {a: klines(client, a, "5m", FIVE_MS, five_from, now_ms // FIVE_MS * FIVE_MS) for a in ASSETS}
    if any(len(b) != (b[-1].open_ms - b[0].open_ms) // FIVE_MS + 1 for b in prices.values()):
        raise SystemExit("candle 5 menit tidak lengkap; dicoba lagi nanti")
    cache_path = folder / "scores.json"
    cache: dict[str, float] = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    rows = [r for r in build(data, candles, model, cache) if r.at_ms >= start + WARM_UP_MS]
    cache_path.write_text(json.dumps(cache))
    predict_history(rows, start + WARM_UP_MS)
    predict_live(rows, data.live_from)
    old, new = [r for r in rows if not r.live], [r for r in rows if r.live]
    result: dict[str, Any] = {
        "generated_ms": now_ms,
        "live_from_ms": data.live_from,
        "history": {
            "models": compare(old, start + WARM_UP_MS, model, 0.025),
            "impact": impact(data.effects, prices, start, data.live_from),
        },
        "live": {
            "models": compare(new, data.live_from, model, 0.025),
            "impact": impact(data.effects, prices, data.live_from, now_ms),
        },
    }
    blocks = result["live"]["models"]["blocks"]
    for number in LOOKS:
        target = folder / f"putusan-{number}.json"
        if blocks < number or target.exists():
            continue
        live = compare(new, data.live_from, model, LOOK_ALPHA)
        effect = impact(data.effects, prices, data.live_from, now_ms, LOOK_ALPHA)
        chance = placebo(rows, data.live_from, live["gain"]["mean"])
        checks = criteria(live, effect, chance)
        look = {"blocks": blocks, "at_ms": now_ms, "criteria": checks}
        look["verdict"] = verdict(checks, live, blocks)
        (folder / f"laporan-{number}-blok.md").write_text(
            _report(number, look, live, effect), encoding="utf-8"
        )
        target.write_text(json.dumps(look), encoding="utf-8")
    result["looks"] = {
        str(n): json.loads(p.read_text(encoding="utf-8"))
        for n in LOOKS
        if (p := folder / f"putusan-{n}.json").exists()
    }
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.observer.evaluate", description=__doc__)
    parser.add_argument("--folder", type=Path, default=STATE_DIR)
    args = parser.parse_args(argv)
    os.umask(0o077)
    with httpx.Client(timeout=30) as client:
        result = evaluate(args.folder, client, int(time.time() * 1000))
    part = args.folder / "results.part"
    part.write_text(json.dumps(result), encoding="utf-8")
    part.replace(args.folder / "results.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())

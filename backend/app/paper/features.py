"""Features of one asset at one decision time, from closed candles only (docs/paper-trading/BLUEPRINT.md §7).

A candle is used only when it closed at or before the decision time (``open_time <= last closed open``), so
nothing from the future can enter a decision. Every input candle goes into ``inputs_sha256``: replaying a
decision from the database must give the same hash and the same action. Values that cannot be computed
stay None; nothing is filled in.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from app.market.timeframes import Timeframe, close_time_for, last_closed_open_time
from app.models.market import candles
from app.paper.config import StrategyParams
from app.repositories.market import dt_to_ms, ms_to_dt
from app.ta.bars import Bar
from app.ta.indicators import atr, bollinger, ema, macd, rsi, sma
from app.ta.patterns import context_checks, detect, passed_count
from app.ta.structure import last_swing, market_structure, nearest_levels, swings, trend_state, volume_ratio

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

FEATURE_TIMEFRAMES = (Timeframe.M5, Timeframe.M15, Timeframe.H1, Timeframe.H4, Timeframe.D1)
PATTERN_TIMEFRAMES = (Timeframe.M15, Timeframe.H1, Timeframe.H4, Timeframe.D1)
REQUIRED_TIMEFRAMES = (Timeframe.H4, Timeframe.D1)
LOOKBACK = 300  # candles per timeframe: EMA200 plus warm-up
MIN_REQUIRED_BARS = 60  # EMA50, MACD(12,26,9), ATR14 and swings need this much on 4h and 1d


@dataclass(frozen=True, slots=True)
class Series:
    timeframe: Timeframe
    bars: list[Bar]
    volumes: list[float]


@dataclass(frozen=True, slots=True)
class Features:
    asset: str
    decision_time: datetime
    timeframes: dict[str, dict[str, Any]]
    patterns: dict[str, list[dict[str, Any]]]
    mtf: dict[str, Any]
    changes: dict[str, float | None]
    strategy: dict[str, Any]
    missing: list[str] = field(default_factory=list)
    data_cutoff: datetime | None = None
    inputs_sha256: str = ""  # 4h and 1d candles: what the decision depends on
    all_inputs_sha256: str = ""  # every timeframe, for the record

    @property
    def required_ok(self) -> bool:
        return not self.missing

    def as_json(self) -> dict[str, Any]:
        cleaned: dict[str, Any] = _clean(
            {
                "asset": self.asset,
                "decision_time": self.decision_time.isoformat(),
                "timeframes": self.timeframes,
                "patterns": self.patterns,
                "mtf": self.mtf,
                "changes": self.changes,
                "strategy": self.strategy,
                "missing": self.missing,
                "data_cutoff": None if self.data_cutoff is None else self.data_cutoff.isoformat(),
                "inputs_sha256": self.inputs_sha256,
                "all_inputs_sha256": self.all_inputs_sha256,
            }
        )
        return cleaned


def _clean(value: Any) -> Any:
    """JSON-safe copy: non-finite floats become None (PostgreSQL JSON has no NaN)."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_clean(v) for v in value]
    return value


def _last(values: Sequence[float | None]) -> float | None:
    return values[-1] if values else None


def _ratio(a: float | None, b: float | None) -> float | None:
    if a is None or b is None or b == 0:
        return None
    return a / b


def timeframe_values(series: Series, params: StrategyParams) -> dict[str, Any]:
    """Indicators, volatility, structure and volume of the newest closed candle of one timeframe."""
    bars = series.bars
    if not bars:
        return {"bars": 0}
    closes = [b.close for b in bars]
    highs = [b.high for b in bars]
    lows = [b.low for b in bars]
    close = closes[-1]
    ema_fast = _last(ema(closes, params.ema_fast))
    ema_slow = _last(ema(closes, params.ema_slow))
    line, signal, hist = (
        macd(closes, params.macd_fast, params.macd_slow, params.macd_signal)
        if len(closes) > params.macd_slow
        else ([], [], [])
    )
    atr_value = _last(atr(highs, lows, closes, params.atr_period)) if len(bars) > params.atr_period else None
    upper, middle, lower = bollinger(closes, 20, 2.0) if len(closes) >= 20 else ([], [], [])
    up, mid, low = _last(upper), _last(middle), _last(lower)
    found = swings(highs, lows, params.swing_left, params.swing_right)
    index = len(bars) - 1
    high_swing = last_swing(found, "high", index)
    low_swing = last_swing(found, "low", index)
    support, resistance = nearest_levels(found, close, index)
    return {
        "bars": len(bars),
        "open_time": ms_to_dt(bars[-1].open_time).isoformat(),
        "close": close,
        "ema20": ema_fast,
        "ema50": ema_slow,
        "ema200": _last(ema(closes, 200)),
        "sma20": _last(sma(closes, 20)),
        "sma50": _last(sma(closes, 50)),
        "sma200": _last(sma(closes, 200)),
        "trend": trend_state(close, ema_fast, ema_slow),
        "rsi14": _last(rsi(closes, 14)) if len(closes) > 14 else None,
        "macd": _last(line),
        "macd_signal": _last(signal),
        "macd_hist": _last(hist),
        "atr14": atr_value,
        "atr14_pct": None if atr_value is None else atr_value / close * 100,
        "bb_upper": up,
        "bb_middle": mid,
        "bb_lower": low,
        "bb_width": None if up is None or low is None or not mid else (up - low) / mid,
        "bb_pct_b": None if up is None or low is None or up == low else (close - low) / (up - low),
        "volume": series.volumes[-1],
        "volume_ratio": volume_ratio(series.volumes, params.volume_lookback),
        "swing_high": None if high_swing is None else high_swing.price,
        "swing_low": None if low_swing is None else low_swing.price,
        "structure": market_structure(found, index),
        "support": support,
        "resistance": resistance,
    }


def pattern_values(series: Series, values: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Patterns completed by the newest closed candle, each with its five context checks."""
    bars = series.bars
    if not bars:
        return []
    found: list[dict[str, Any]] = []
    for hit in detect(bars, len(bars) - 1, atr=values.get("atr14")):
        checks = context_checks(
            hit,
            bar=bars[-1],
            trend=values.get("trend"),
            volume_ratio=values.get("volume_ratio"),
            support=values.get("support"),
            resistance=values.get("resistance"),
            atr=values.get("atr14"),
            timeframe=series.timeframe.value,
        )
        found.append(
            {
                "name": str(hit.name),
                "direction": hit.direction,
                "checks": dict(checks),
                "passed": passed_count(checks),
            }
        )
    return found


def mtf_summary(trends: Mapping[str, str | None]) -> dict[str, Any]:
    """Trend per timeframe and, when they disagree, the reason (BLUEPRINT §7)."""
    day, four, hour = trends.get("1d"), trends.get("4h"), trends.get("1h")
    known = [t for t in trends.values() if t is not None]
    if known and all(t == "up" for t in known):
        note = "aligned_up"
    elif known and all(t == "down" for t in known):
        note = "aligned_down"
    elif day == "down" and four == "down" and hour == "up":
        note = "bounce_in_downtrend"
    elif day == "up" and four == "up" and hour == "down":
        note = "pullback_in_uptrend"
    elif day in ("up", "down") and four in ("up", "down") and day != four:
        note = "higher_timeframes_disagree"
    else:
        note = "unclear"
    return {"trends": dict(trends), "note": note}


def _change(series: Series, steps: int) -> float | None:
    bars = series.bars
    if len(bars) <= steps:
        return None
    before = bars[-1 - steps]
    duration = series.timeframe.duration_ms
    if bars[-1].open_time - before.open_time != steps * duration or before.close == 0:
        return None  # a gap: the change would cover a different period
    return (bars[-1].close / before.close - 1) * 100


def max_close_since(series: Series, since: datetime | None) -> float | None:
    """Highest close among candles that closed after ``since`` (the entry fill)."""
    if since is None:
        return None
    since_ms = dt_to_ms(since)
    closes = [b.close for b in series.bars if close_time_for(b.open_time, series.timeframe) > since_ms]
    return max(closes) if closes else None


def inputs_hash(
    series_by_tf: Mapping[Timeframe, Series], timeframes: Sequence[Timeframe] = REQUIRED_TIMEFRAMES
) -> str:
    """SHA-256 of the candles of ``timeframes``. The decision hash covers 4h and 1d only, the
    timeframes a decision waits for; lower timeframes may still be written seconds later."""
    digest = hashlib.sha256()
    for timeframe in timeframes:
        series = series_by_tf.get(timeframe)
        if series is None:
            continue
        for bar, volume in zip(series.bars, series.volumes, strict=True):
            digest.update(
                f"{timeframe.value},{bar.open_time},{bar.open!r},{bar.high!r},{bar.low!r},"
                f"{bar.close!r},{volume!r}\n".encode()
            )
    return digest.hexdigest()


def compute_features(
    asset: str,
    decision_time: datetime,
    series_by_tf: Mapping[Timeframe, Series],
    params: StrategyParams,
    *,
    entry_time: datetime | None,
) -> Features:
    decision_ms = dt_to_ms(decision_time)
    values: dict[str, dict[str, Any]] = {}
    patterns: dict[str, list[dict[str, Any]]] = {}
    missing: list[str] = []
    cutoff_ms: int | None = None
    for timeframe in FEATURE_TIMEFRAMES:
        series = series_by_tf.get(timeframe, Series(timeframe, [], []))
        if any(b.open_time > last_closed_open_time(decision_ms, timeframe) for b in series.bars):
            raise ValueError(f"{asset} {timeframe.value}: a candle that had not closed at the decision time")
        values[timeframe.value] = timeframe_values(series, params)
        if timeframe in PATTERN_TIMEFRAMES:
            patterns[timeframe.value] = pattern_values(series, values[timeframe.value])
        if series.bars:
            closed = close_time_for(series.bars[-1].open_time, timeframe)
            cutoff_ms = closed if cutoff_ms is None else max(cutoff_ms, closed)
        if timeframe in REQUIRED_TIMEFRAMES:
            expected = last_closed_open_time(decision_ms, timeframe)
            if not series.bars or series.bars[-1].open_time != expected:
                missing.append(f"latest_candle:{timeframe.value}")
            elif len(series.bars) < MIN_REQUIRED_BARS:
                missing.append(f"history:{timeframe.value}")
    four = series_by_tf.get(Timeframe.H4, Series(Timeframe.H4, [], []))
    hours = series_by_tf.get(Timeframe.H1, Series(Timeframe.H1, [], []))
    h4, d1 = values["4h"], values["1d"]
    strategy = {
        "trend_1d": d1.get("trend"),
        "trend_4h": h4.get("trend"),
        "close_4h": h4.get("close"),
        "swing_low_4h": h4.get("swing_low"),
        "swing_high_4h": h4.get("swing_high"),
        "macd_hist_4h": h4.get("macd_hist"),
        "atr_4h": h4.get("atr14"),
        "volume_ratio_4h": h4.get("volume_ratio"),
        "entry_time": None if entry_time is None else entry_time.isoformat(),
        "max_close_since_entry": max_close_since(four, entry_time),
    }
    return Features(
        asset=asset,
        decision_time=decision_time,
        timeframes=values,
        patterns=patterns,
        mtf=mtf_summary({tf.value: values[tf.value].get("trend") for tf in FEATURE_TIMEFRAMES}),
        changes={"24h": _change(hours, 24), "7d": _change(four, 42)},
        strategy=strategy,
        missing=missing,
        data_cutoff=None if cutoff_ms is None else ms_to_dt(cutoff_ms),
        inputs_sha256=inputs_hash(series_by_tf),
        all_inputs_sha256=inputs_hash(series_by_tf, FEATURE_TIMEFRAMES),
    )


async def load_series(
    session: AsyncSession,
    market_id: int,
    timeframe: Timeframe,
    decision_time: datetime,
    limit: int = LOOKBACK,
) -> Series:
    """The ``limit`` newest candles that closed at or before ``decision_time``, oldest first."""
    last_open = ms_to_dt(last_closed_open_time(dt_to_ms(decision_time), timeframe))
    rows = (
        await session.execute(
            select(
                candles.c.open_time,
                candles.c.open,
                candles.c.high,
                candles.c.low,
                candles.c.close,
                candles.c.volume,
            )
            .where(
                candles.c.market_id == market_id,
                candles.c.timeframe == timeframe.value,
                candles.c.open_time <= last_open,
            )
            .order_by(candles.c.open_time.desc())
            .limit(limit)
        )
    ).all()
    rows = list(reversed(rows))
    return Series(
        timeframe,
        [
            Bar(dt_to_ms(r.open_time), float(r.open), float(r.high), float(r.low), float(r.close))
            for r in rows
        ],
        [float(r.volume) for r in rows],
    )


async def build_features(
    session: AsyncSession,
    market_id: int,
    asset: str,
    decision_time: datetime,
    params: StrategyParams,
    *,
    entry_time: datetime | None,
) -> Features:
    series = {tf: await load_series(session, market_id, tf, decision_time) for tf in FEATURE_TIMEFRAMES}
    return compute_features(asset, decision_time, series, params, entry_time=entry_time)

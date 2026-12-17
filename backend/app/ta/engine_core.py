"""The TA engine's decisions (M5, shadow): ``ta_signals`` rows for one closed candle, without database access.

``evaluate_patterns`` records every pattern of app/ta/candles20.py that the candle completes (name
``pattern.<id>``) with its nine context checks (app/ta/context.py), the levels known at the candle's close
(app/ta/levels.py), the ATR% (1h) regime percentile and the warm-up state. ``evaluate_regime`` records the
regime of a timeframe (name ``regime.<state>``, app/ta/regime.py). Both read only candles closed by the
evaluated candle's close, so a later call with more candles gives the same rows (rows are immutable: check 8,
the higher-timeframe confirmation, stays None here and is resolved by its readers with ``context.mtf_check``).
Every row is shadow: the engine sends nothing.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from app.market.timeframes import Timeframe
from app.ta import candles20, context, levels, regime
from app.ta.candles20 import PATTERN_KIND, TALIB_FUNCTION, detect20
from app.ta.context import ContextResult, evaluate_context, indicators_for
from app.ta.frame import CandleFrame
from app.ta.indicators_ext import percentile_rank
from app.ta.levels import Level, LevelSet, level_set
from app.ta.mtf import HIGHER, confirming_open_time
from app.ta.regime import RegimeState, regime_at

DETECTOR = "ta20"
DETECTOR_VERSION = 1
PATTERN_PREFIX = "pattern."
REGIME_PREFIX = "regime."

Direction = Literal["bullish", "bearish", "neutral"]
_REGIME_DIRECTION: dict[RegimeState, Direction] = {
    RegimeState.TREND_UP: "bullish",
    RegimeState.TREND_DOWN: "bearish",
    RegimeState.RANGE: "neutral",
    RegimeState.TRANSITION: "neutral",
}


@dataclass(frozen=True, slots=True)
class TaSignal:
    """One ``ta_signals`` row; ``open_time_ms`` is the evaluated candle's open time."""

    market_id: int
    timeframe: str
    open_time_ms: int
    name: str
    detector_version: int
    direction: Direction
    params_hash: str
    context: dict[str, Any]
    checks_passed: int
    shadow: bool = True


def params_hash() -> str:
    """Short SHA-256 of every parameter of the detector (patterns, checks, levels, regime, warm-up)."""
    params: dict[str, Any] = {
        "detector": DETECTOR,
        "detector_version": DETECTOR_VERSION,
        "talib": "0.8.4 default candle settings",
        "patterns": [pattern.value for pattern in candles20.Pattern20],
        "dark_cloud_penetration": candles20.DARK_CLOUD_PENETRATION,
        "star_penetration": 0.3,
        "tweezer": [candles20.TWEEZER_TOLERANCE, candles20.TWEEZER_RANGE_CANDLES],
        "checks": list(context.CHECK_NAMES),
        "stable_candles": [context.STABLE_CANDLES, context.EMA200_STABLE_CANDLES],
        "near_sr_atr": context.NEAR_SR_ATR,
        "trend": [context.TREND_LAG, context.TREND_SLOPE_ATR],
        "volume": [context.VOLUME_LOOKBACK, context.VOLUME_RATIO],
        "rsi": [
            context.RSI_BULLISH_MAX,
            context.RSI_BULLISH_FROM,
            context.RSI_BEARISH_MIN,
            context.RSI_BEARISH_FROM,
        ],
        "ema_reversal_atr": context.EMA_REVERSAL_ATR,
        "size": [context.SIZE_ATR, sorted(pattern.value for pattern in context.SIZE_PATTERNS)],
        "regime_percentile_max": context.REGIME_PERCENTILE_MAX,
        "levels": [
            [timeframe.value for timeframe in levels.LEVEL_TIMEFRAMES],
            levels.SWING_SIDE,
            levels.MERGE_ATR,
            levels.HALF_LIFE_DAYS,
            levels.ATR_PERIOD,
        ],
        "regime": [regime.ADX_PERIOD, regime.TREND_ADX, regime.RANGE_ADX, regime.VOLATILE_PERCENTILE],
        "higher": {lower.value: higher.value for lower, higher in HIGHER.items()},
    }
    payload = json.dumps(params, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()[:12]


def evaluate_patterns(
    market_id: int,
    timeframe: Timeframe,
    open_time_ms: int,
    frames: Mapping[Timeframe, CandleFrame],
    *,
    atr_pct_history_1h: Sequence[float],
    repaired: bool = False,
) -> list[TaSignal]:
    """The pattern rows of the ``timeframe`` candle opening at ``open_time_ms`` (``frames[timeframe]`` must
    hold it), in ``Pattern20`` order; empty when it completes no pattern.

    ``frames`` may also hold 15m, 1h, 4h (levels) and 1d (pivots) candles and later candles of any timeframe:
    only candles closed by the evaluated candle's close are read. ``atr_pct_history_1h`` is the 90-day ATR%
    (1h) history for check 9; ``repaired`` marks a candle that the ingestor's REST repair stored (R14).
    """
    frame = _frame_with(frames, timeframe, open_time_ms)
    index = len(frame.rows) - 1
    hits = detect20(frame.bars(), index)
    if not hits:
        return []
    as_of_ms = open_time_ms + timeframe.duration_ms
    row = frame.rows[index]
    ind = indicators_for(frame)
    known_levels = level_set(frames, as_of_ms=as_of_ms, price=row.close)
    atr_pct_1h = _atr_pct_1h(frames.get(Timeframe.H1), as_of_ms, known_levels.atr_1h)
    percentile = None if atr_pct_1h is None else percentile_rank(atr_pct_history_1h, atr_pct_1h)
    confirming = None
    if timeframe in HIGHER:
        higher, higher_open = confirming_open_time(timeframe, open_time_ms)
        confirming = {"timeframe": higher.value, "open_time": higher_open}
    shared: dict[str, Any] = {
        "detector": DETECTOR,
        "candle": {
            "open": row.open,
            "high": row.high,
            "low": row.low,
            "close": row.close,
            "volume": row.volume,
        },
        "indicators": {
            "rsi14": ind.rsi14[index],
            "macd_hist": ind.macd_hist[index],
            "ema20": ind.ema20[index],
            "ema50": ind.ema50[index],
            "ema200": ind.ema200[index] if index + 1 >= context.EMA200_STABLE_CANDLES else None,
            "atr14": ind.atr14[index],
            "adx14": ind.adx14[index],
            "volume_ratio20": ind.volume_ratio20[index],
            "taker_buy_ratio": ind.taker_buy_ratio[index],
        },
        "levels": _levels_json(known_levels),
        "regime": {
            "atr_pct_1h": atr_pct_1h,
            "atr_pct_percentile_1h": percentile,
            "history": len(atr_pct_history_1h),
        },
        "mtf_candle": confirming,
        "repaired": repaired,
    }
    hash_ = params_hash()
    signals: list[TaSignal] = []
    for hit in hits:
        result = evaluate_context(
            hit, frame, index, ind=ind, levels=known_levels, regime_percentile=percentile
        )
        signals.append(
            TaSignal(
                market_id=market_id,
                timeframe=timeframe.value,
                open_time_ms=open_time_ms,
                name=PATTERN_PREFIX + hit.pattern.value,
                detector_version=DETECTOR_VERSION,
                direction=hit.direction,
                params_hash=hash_,
                context=_pattern_context(hit, result, index, shared),
                checks_passed=result.passed,
            )
        )
    return signals


def evaluate_regime(
    market_id: int,
    timeframe: Timeframe,
    open_time_ms: int,
    frame: CandleFrame,
    *,
    atr_pct_history: Sequence[float],
) -> TaSignal | None:
    """The regime row of the candle opening at ``open_time_ms`` (``frame`` must hold it), or None before ADX14
    and EMA50 have values. ``atr_pct_history`` is the 90-day ATR% history of the same timeframe."""
    frame = _frame_with({timeframe: frame}, timeframe, open_time_ms)
    index = len(frame.rows) - 1
    found = regime_at(frame, index, atr_pct_history=atr_pct_history)
    if found is None:
        return None
    candles = index + 1
    return TaSignal(
        market_id=market_id,
        timeframe=timeframe.value,
        open_time_ms=open_time_ms,
        name=REGIME_PREFIX + found.state.value,
        detector_version=DETECTOR_VERSION,
        direction=_REGIME_DIRECTION[found.state],
        params_hash=params_hash(),
        context={
            "detector": DETECTOR,
            "state": found.state.value,
            "adx14": found.adx,
            "ema20": found.ema20,
            "ema50": found.ema50,
            "atr_pct": found.atr_pct,
            "atr_pct_percentile": found.atr_pct_percentile,
            "volatile": found.volatile,
            "history": len(atr_pct_history),
            "warmup": {"candles": candles, "stable": candles >= context.STABLE_CANDLES},
        },
        checks_passed=0,
    )


def _frame_with(
    frames: Mapping[Timeframe, CandleFrame], timeframe: Timeframe, open_time_ms: int
) -> CandleFrame:
    """``frames[timeframe]`` cut after the candle opening at ``open_time_ms``."""
    frame = frames.get(timeframe)
    if frame is None:
        raise ValueError(f"no {timeframe.value} frame")
    if frame.timeframe is not timeframe:
        raise ValueError(f"the {timeframe.value} frame holds {frame.timeframe.value} candles")
    if frame.index_of(open_time_ms) is None:
        raise ValueError(f"no {timeframe.value} candle opens at {open_time_ms}")
    return frame.upto(open_time_ms)


def _atr_pct_1h(frame: CandleFrame | None, as_of_ms: int, atr_1h: float | None) -> float | None:
    """100 x ATR14(1h) / close of the newest 1h candle closed at ``as_of_ms``."""
    if frame is None or atr_1h is None:
        return None
    known = frame.closed_by(as_of_ms)
    close = known.rows[-1].close
    return 100.0 * atr_1h / close if close > 0 else None


def _level_json(level: Level | None) -> dict[str, Any] | None:
    if level is None:
        return None
    return {
        "price": level.price,
        "touches": level.touches,
        "strength": level.strength,
        "sources": list(level.sources),
        "last_touch_ms": level.last_touch_ms,
    }


def _levels_json(found: LevelSet) -> dict[str, Any]:
    return {
        "atr_1h": found.atr_1h,
        "support": _level_json(found.support),
        "support2": _level_json(found.support2),
        "resistance": _level_json(found.resistance),
        "resistance2": _level_json(found.resistance2),
        "support_atr": found.support_atr,
        "resistance_atr": found.resistance_atr,
        "count": len(found.levels),
    }


def _pattern_context(
    hit: candles20.Hit20, result: ContextResult, index: int, shared: dict[str, Any]
) -> dict[str, Any]:
    candles = index + 1
    return {
        "pattern": hit.pattern.value,
        "kind": PATTERN_KIND[hit.pattern],
        "talib": TALIB_FUNCTION[hit.pattern],
        "talib_value": hit.talib_value,
        "checks": {
            name: {"passed": check.passed, "value": check.value, "threshold": check.threshold}
            for name, check in result.checks.items()
        },
        "checks_known": result.known,
        "prior_trend": result.prior_trend,
        "warmup": {
            "candles": candles,
            "stable": result.stable,
            "ema200_stable": candles >= context.EMA200_STABLE_CANDLES,
        },
        **shared,
    }

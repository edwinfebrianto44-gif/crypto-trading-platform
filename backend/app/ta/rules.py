"""Signal rule v1: BELI / JUAL / HOLD on closed 4h candles, with explicit numbers (docs/SIGNALS.md).

It replaces the decision that the news service used to ask Gemini for, with the same ideas written as code:

- BELI (buy): RSI14 < 65, and EMA20 > EMA50 or the close is at most 2% above the 7-day support.
- JUAL (sell): RSI14 > 32, and RSI14 >= 68, or the close is at most 2% below the 7-day resistance, or the
  close is below the 7-day support (breakdown). JUAL wins when both apply.
- HOLD otherwise.

The 7-day support and resistance are the lowest low and the highest high of the 42 candles before the
evaluated candle. An evaluation uses only candles up to and including the evaluated candle; acting on it
happens at the next candle's open (app.ta.paper).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any

from app.market.timeframes import Timeframe
from app.ta import indicators
from app.ta.bars import Bar

RULE_NAME = "rule.trend_rsi_sr"
RULE_VERSION = 1
RULE_TIMEFRAME = Timeframe.H4


class Action(StrEnum):
    BUY = "buy"
    SELL = "sell"
    HOLD = "hold"


# Stored in ta_signals.direction, whose vocabulary is shared with pattern signals.
DIRECTIONS: dict[Action, str] = {Action.BUY: "bullish", Action.SELL: "bearish", Action.HOLD: "neutral"}
ACTIONS: dict[str, Action] = {direction: action for action, direction in DIRECTIONS.items()}


@dataclass(frozen=True, slots=True)
class RuleParams:
    rsi_period: int = 14
    ema_fast: int = 20
    ema_slow: int = 50
    sr_window: int = 42  # 7 days of 4h candles
    near_pct: float = 0.02
    buy_rsi_max: float = 65.0  # BELI only below this RSI
    sell_rsi_min: float = 68.0  # JUAL at or above this RSI
    panic_rsi_max: float = 32.0  # never JUAL at or below this RSI (no panic selling)
    min_history: int = 150  # candles before the first evaluation (indicator warm-up)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def params_hash(self) -> str:
        payload = json.dumps(asdict(self), sort_keys=True)
        return hashlib.sha256(payload.encode()).hexdigest()[:12]

    @property
    def first_index(self) -> int:
        """Index of the first candle with enough history for every input."""
        return max(self.min_history - 1, self.ema_slow - 1, self.rsi_period, self.sr_window)


DEFAULT_PARAMS = RuleParams()


@dataclass(frozen=True, slots=True)
class Evaluation:
    open_time: int
    action: Action
    close: float
    rsi: float
    ema_fast: float
    ema_slow: float
    support: float
    resistance: float
    trend_up: bool
    near_support: bool
    near_resistance: bool
    breakdown: bool
    rsi_overbought: bool

    @property
    def direction(self) -> str:
        return DIRECTIONS[self.action]

    @property
    def checks_passed(self) -> int:
        """How many of the action's triggers held (0 for HOLD)."""
        if self.action is Action.BUY:
            return int(self.trend_up) + int(self.near_support)
        if self.action is Action.SELL:
            return int(self.rsi_overbought) + int(self.near_resistance) + int(self.breakdown)
        return 0

    def context(self) -> dict[str, Any]:
        """Every input and condition, stored with the signal so each decision can be checked later."""
        return {
            "action": self.action.value,
            "close": self.close,
            "rsi": self.rsi,
            "ema_fast": self.ema_fast,
            "ema_slow": self.ema_slow,
            "support": self.support,
            "resistance": self.resistance,
            "trend_up": self.trend_up,
            "near_support": self.near_support,
            "near_resistance": self.near_resistance,
            "breakdown": self.breakdown,
            "rsi_overbought": self.rsi_overbought,
        }


def decide(
    *,
    open_time: int,
    close: float,
    rsi: float,
    ema_fast: float,
    ema_slow: float,
    support: float,
    resistance: float,
    params: RuleParams = DEFAULT_PARAMS,
) -> Evaluation:
    trend_up = ema_fast > ema_slow
    near_support = support <= close <= support * (1 + params.near_pct)
    near_resistance = resistance * (1 - params.near_pct) <= close <= resistance
    breakdown = close < support
    overbought = rsi >= params.sell_rsi_min
    sell = rsi > params.panic_rsi_max and (overbought or near_resistance or breakdown)
    buy = rsi < params.buy_rsi_max and (trend_up or near_support)
    action = Action.SELL if sell else Action.BUY if buy else Action.HOLD
    return Evaluation(
        open_time=open_time,
        action=action,
        close=close,
        rsi=rsi,
        ema_fast=ema_fast,
        ema_slow=ema_slow,
        support=support,
        resistance=resistance,
        trend_up=trend_up,
        near_support=near_support,
        near_resistance=near_resistance,
        breakdown=breakdown,
        rsi_overbought=overbought,
    )


def evaluate_series(bars: Sequence[Bar], params: RuleParams = DEFAULT_PARAMS) -> list[Evaluation | None]:
    """One entry per candle; None until the warm-up is complete."""
    closes = [bar.close for bar in bars]
    rsi_values = indicators.rsi(closes, params.rsi_period)
    fast = indicators.ema(closes, params.ema_fast)
    slow = indicators.ema(closes, params.ema_slow)
    out: list[Evaluation | None] = [None] * len(bars)
    for i in range(params.first_index, len(bars)):
        rsi_value, fast_value, slow_value = rsi_values[i], fast[i], slow[i]
        if rsi_value is None or fast_value is None or slow_value is None:
            continue
        window = bars[i - params.sr_window : i]
        out[i] = decide(
            open_time=bars[i].open_time,
            close=bars[i].close,
            rsi=rsi_value,
            ema_fast=fast_value,
            ema_slow=slow_value,
            support=min(bar.low for bar in window),
            resistance=max(bar.high for bar in window),
            params=params,
        )
    return out

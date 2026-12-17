"""The 10 questions of risk_rules v1 (SPEC M4-M11 §B.6, AGENT_DESIGN.md §7.2).

Each answer is ``yes`` (negative evidence), ``no`` or ``unknown``, with the numbers behind it. A question
has one or more conditions joined by "or" (a condition may join parts with "and"); a condition is unknown
when its own inputs are missing or not warmed up. The answer is:

1. ``yes`` when any condition holds on the data at hand: known negative evidence counts even when an input
   of another condition is missing;
2. ``unknown`` when the data of the question's "unknown when" column of the SPEC table is missing, or when
   no condition could be evaluated at all;
3. ``no`` otherwise. A condition that could not be evaluated then counts as not met, as the SPEC states for
   questions 7 (unknown only when all three inputs are missing) and 9 (only without book snapshots).

Units of RiskInputs: prices, ATR14(1h), support and the Bearish level in IDR (the runner converts Binance
USDT values with k = P_idr / close_usdt of the same minute); returns as fractions (-0.03 is -3%), following
the SPEC §D.1 rule that only ``*_pct`` keys are in percent; ``unrealized_pct`` in percent;
``position_cost_share`` as a ratio (0.3 is 30%); spreads and depths in any unit, compared as ratios.
Comparisons with thresholds count values within a relative 1e-12 as equal (app.risk.metrics.at_least).

Evidence follows SPEC §D.1: prices ``*_idr`` as decimal strings, ratios as floats, percentages ``*_pct``
in percent. Template B reads ``support_idr`` (2), ``move_atr`` (3), ``volume_ratio`` (4) and
``portfolio_share_pct`` (10).
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from app.portfolio.valuation import plain
from app.risk.metrics import at_least, at_most, below

RULES_VERSION = 1
QUESTIONS: tuple[str, ...] = (
    "candle_close_drop",
    "support_break",
    "beyond_noise",
    "selling_pressure",
    "higher_tf_weak",
    "weaker_than_market",
    "risk_off",
    "verified_bad_news",
    "liquidity_worse",
    "position_impact",
)

CLOSE_DROP_ATR = 0.5  # 1: last 1h close < previous close - 0.5 x ATR
SUPPORT_BREAK_ATR = 0.25  # 2: 1h close < support - 0.25 x ATR
NOISE_ATR = 2.0  # 3: fall from the highest close of the last 4 h >= 2 x ATR ...
NOISE_WINDOW_H = 4
NOISE_Z = -3.0  # ... or EWMA z of the last 1h return <= -3
MIN_RETURNS_1H = 200  # 3: unknown below this many 1h returns (detectors.MIN_RETURNS)
VOLUME_RATIO = 1.5  # 4: volume >= 1.5 x median of the 20 candles before ...
VOLUME_BASELINE = 20
TAKER_SELL_SHARE = 0.55  # ... and taker-sell share 1 - taker_buy_quote / quote_volume >= 55%
MIN_BARS_4H = 150  # 5: unknown below this many 4h candles
WEAKER_THAN_MARKET = -0.02  # 6: asset 24 h return - benchmark 24 h return <= -2 pp
BTC_RISK_OFF = -0.03  # 7: BTC 24 h <= -3%, ...
UNIVERSE_FALL = -0.02  # ... or >= 70% of the universe down more than 2%, ...
UNIVERSE_SHARE = 0.70
FEAR_GREED_RISK_OFF = 25  # ... or Fear & Greed <= 25 and below the previous day's value
SPREAD_MULTIPLE = 2.0  # 9: spread (median of the last 1 h) >= 2 x its 7-day median, ...
DEPTH_SHARE = 0.5  # ... or bid_depth_1pct <= 50% of its 7-day median
POSITION_LOSS_PCT = -5.0  # 10: unrealized loss >= 5% of the position cost, ...
LARGE_POSITION_SHARE = 0.30  # ... or position >= 30% of the portfolio cost with ...
LARGE_POSITION_LOSS_PCT = -3.0  # ... a loss >= 3%, ...
BEARISH_ATR = 1.0  # ... or price <= Bearish + 1 x ATR

Answer = Literal["yes", "no", "unknown"]


@dataclass(frozen=True, slots=True)
class CheckAnswer:
    number: int  # 1-10
    code: str  # QUESTIONS[number - 1]
    answer: Answer
    evidence: dict[str, Any]


@dataclass(frozen=True, slots=True)
class RiskInputs:
    """Inputs of the 10 questions; series are chronological (oldest first) and hold closed candles only."""

    close_1h: Sequence[float]
    volume_1h: Sequence[float]  # aligned with close_1h
    taker_buy_quote_1h: Sequence[float | None]  # aligned with close_1h
    quote_volume_1h: Sequence[float | None]  # aligned with close_1h
    atr_1h: float | None  # ATR14(1h) of the last closed candle
    ewma_z_1h: float | None  # app.analysis.detectors.return_z of the last 1h return
    close_4h: Sequence[float]
    ema20_4h: Sequence[float | None]  # aligned with close_4h
    ema50_4h: Sequence[float | None]  # aligned with close_4h
    support: float | None  # nearest verified support (>= 2 touches)
    bearish_level: float | None  # the Bearish scenario level
    ret_24h: float | None  # fraction
    btc_ret_24h: float | None  # fraction
    universe_ret_24h: Sequence[float]  # fractions, one per watched asset
    is_btc: bool
    fear_greed: int | None  # latest published value
    fear_greed_prev: int | None  # the previous day's value
    news_bad_24h: bool | None  # None: news service down (no successful feed round in 30 min)
    spread_now: float | None  # median spread of the last hour
    spread_median_7d: float | None
    depth_now: float | None  # bid_depth_1pct of the latest book snapshot
    depth_median_7d: float | None
    unrealized_pct: float | None  # unrealized P/L in percent of the position cost
    position_cost_share: float | None  # position cost / portfolio cost
    quantity_known: bool
    price: float  # primary reference price

    def __post_init__(self) -> None:
        hourly = (self.volume_1h, self.taker_buy_quote_1h, self.quote_volume_1h)
        if any(len(series) != len(self.close_1h) for series in hourly):
            raise ValueError("the 1h series must be aligned with close_1h")
        if len(self.ema20_4h) != len(self.close_4h) or len(self.ema50_4h) != len(self.close_4h):
            raise ValueError("the 4h EMA series must be aligned with close_4h")
        if not (math.isfinite(self.price) and self.price > 0):
            raise ValueError(f"price must be positive and finite, not {self.price}")


def _idr(value: float | None) -> str | None:
    """A float price as a decimal string (its shortest repr)."""
    return None if value is None else plain(Decimal(repr(value)))


def _pct(fraction: float | None) -> float | None:
    return None if fraction is None else fraction * 100


def _both(first: bool | None, second: bool | None) -> bool | None:
    """Three-valued "and": False when either part is False, None when either is unknown, else True."""
    if first is False or second is False:
        return False
    if first is None or second is None:
        return None
    return True


def _answer(
    number: int, conditions: Sequence[bool | None], *, missing: bool, evidence: dict[str, Any]
) -> CheckAnswer:
    answer: Answer = "no"
    if any(condition is True for condition in conditions):
        answer = "yes"
    elif missing or all(condition is None for condition in conditions):
        answer = "unknown"
    return CheckAnswer(number, QUESTIONS[number - 1], answer, evidence)


def _atr(inp: RiskInputs) -> float | None:
    """ATR14(1h) when it can scale a threshold: known, finite and positive."""
    atr = inp.atr_1h
    return atr if atr is not None and math.isfinite(atr) and atr > 0 else None


def _candle_close_drop(inp: RiskInputs) -> CheckAnswer:
    closes, atr = inp.close_1h, _atr(inp)
    evidence: dict[str, Any] = {
        "close_idr": _idr(closes[-1]) if closes else None,
        "prev_close_idr": _idr(closes[-2]) if len(closes) >= 2 else None,
        "atr_idr": _idr(atr),
        "drop_atr": None,
        "threshold_atr": CLOSE_DROP_ATR,
    }
    condition = None
    if len(closes) >= 2 and atr is not None:
        condition = below(closes[-1], closes[-2] - CLOSE_DROP_ATR * atr)
        evidence["drop_atr"] = (closes[-2] - closes[-1]) / atr
    return _answer(1, [condition], missing=len(closes) < 2, evidence=evidence)


def _support_break(inp: RiskInputs) -> CheckAnswer:
    close = inp.close_1h[-1] if inp.close_1h else None
    support, atr = inp.support, _atr(inp)
    evidence: dict[str, Any] = {
        "close_idr": _idr(close),
        "support_idr": _idr(support),
        "atr_idr": _idr(atr),
        "below_support_atr": None,
        "threshold_atr": SUPPORT_BREAK_ATR,
    }
    condition = None
    if close is not None and support is not None and atr is not None:
        condition = below(close, support - SUPPORT_BREAK_ATR * atr)
        evidence["below_support_atr"] = (support - close) / atr
    return _answer(2, [condition], missing=support is None, evidence=evidence)


def _beyond_noise(inp: RiskInputs) -> CheckAnswer:
    closes, atr, z = inp.close_1h, _atr(inp), inp.ewma_z_1h
    returns = max(len(closes) - 1, 0)
    window = closes[-(NOISE_WINDOW_H + 1) :]
    drop = z_low = None
    move_atr = None
    if len(window) >= 2 and atr is not None:
        fall = max(window) - window[-1]
        move_atr = fall / atr
        drop = at_least(fall, NOISE_ATR * atr)
    if returns >= MIN_RETURNS_1H and z is not None:
        z_low = at_most(z, NOISE_Z)
    evidence = {
        "move_atr": move_atr,
        "window_h": NOISE_WINDOW_H,
        "z": z,
        "returns_1h": returns,
        "threshold_atr": NOISE_ATR,
        "threshold_z": NOISE_Z,
    }
    return _answer(3, [drop, z_low], missing=returns < MIN_RETURNS_1H, evidence=evidence)


def _selling_pressure(inp: RiskInputs) -> CheckAnswer:
    volumes = inp.volume_1h
    heavy = ratio = None
    if len(volumes) > VOLUME_BASELINE:
        median = statistics.median(volumes[-(VOLUME_BASELINE + 1) : -1])
        if median > 0:
            ratio = volumes[-1] / median
            heavy = at_least(volumes[-1], VOLUME_RATIO * median)
    bought = inp.taker_buy_quote_1h[-1] if inp.taker_buy_quote_1h else None
    traded = inp.quote_volume_1h[-1] if inp.quote_volume_1h else None
    share = selling = None
    if bought is not None and traded is not None and traded > 0:
        share = 1 - bought / traded
        selling = at_least(share, TAKER_SELL_SHARE)
    evidence = {
        "volume_ratio": ratio,
        "baseline_candles": VOLUME_BASELINE,
        "taker_sell_share": share,
        "threshold_ratio": VOLUME_RATIO,
        "threshold_share": TAKER_SELL_SHARE,
    }
    return _answer(4, [_both(heavy, selling)], missing=bought is None or traded is None, evidence=evidence)


def _higher_tf_weak(inp: RiskInputs) -> CheckAnswer:
    bars = len(inp.close_4h)
    weak_close = weak_trend = falling = None
    close = ema20 = ema50 = None
    if bars >= MIN_BARS_4H:
        close, ema20, ema50 = inp.close_4h[-1], inp.ema20_4h[-1], inp.ema50_4h[-1]
        previous20 = inp.ema20_4h[-2]
        if ema50 is not None:
            weak_close = below(close, ema50)
        if ema20 is not None and previous20 is not None:
            falling = below(ema20, previous20)
        if ema20 is not None and ema50 is not None:
            weak_trend = _both(below(ema20, ema50), falling)
    evidence = {
        "close_4h_idr": _idr(close),
        "ema20_4h_idr": _idr(ema20),
        "ema50_4h_idr": _idr(ema50),
        "ema20_falling": falling,
        "bars_4h": bars,
    }
    return _answer(5, [weak_close, weak_trend], missing=bars < MIN_BARS_4H, evidence=evidence)


def _weaker_than_market(inp: RiskInputs) -> CheckAnswer:
    if inp.is_btc:
        benchmark = statistics.median(inp.universe_ret_24h) if inp.universe_ret_24h else None
        name = "universe_median"
    else:
        benchmark, name = inp.btc_ret_24h, "BTC"
    condition = difference = None
    if inp.ret_24h is not None and benchmark is not None:
        difference = inp.ret_24h - benchmark
        condition = at_most(difference, WEAKER_THAN_MARKET)
    evidence = {
        "ret_24h_pct": _pct(inp.ret_24h),
        "benchmark": name,
        "benchmark_ret_24h_pct": _pct(benchmark),
        "difference_pp": _pct(difference),
        "threshold_pp": WEAKER_THAN_MARKET * 100,
    }
    return _answer(6, [condition], missing=condition is None, evidence=evidence)


def _risk_off(inp: RiskInputs) -> CheckAnswer:
    btc, universe = inp.btc_ret_24h, inp.universe_ret_24h
    btc_down = None if btc is None else at_most(btc, BTC_RISK_OFF)
    share = broad = None
    if universe:
        share = sum(1 for ret in universe if below(ret, UNIVERSE_FALL)) / len(universe)
        broad = at_least(share, UNIVERSE_SHARE)
    fear = None
    if inp.fear_greed is not None:
        falling = None if inp.fear_greed_prev is None else inp.fear_greed < inp.fear_greed_prev
        fear = _both(inp.fear_greed <= FEAR_GREED_RISK_OFF, falling)
    evidence = {
        "btc_ret_24h_pct": _pct(btc),
        "universe_down_share": share,
        "universe_n": len(universe),
        "fear_greed": inp.fear_greed,
        "fear_greed_prev": inp.fear_greed_prev,
    }
    missing = btc is None and not universe and inp.fear_greed is None
    return _answer(7, [btc_down, broad, fear], missing=missing, evidence=evidence)


def _verified_bad_news(inp: RiskInputs) -> CheckAnswer:
    news = inp.news_bad_24h
    return _answer(8, [news], missing=news is None, evidence={"news_bad_24h": news})


def _liquidity_worse(inp: RiskInputs) -> CheckAnswer:
    wide = thin = spread_ratio = depth_ratio = None
    spread, spread_median = inp.spread_now, inp.spread_median_7d
    if spread is not None and spread_median is not None and spread_median > 0:
        spread_ratio = spread / spread_median
        wide = at_least(spread, SPREAD_MULTIPLE * spread_median)
    depth, depth_median = inp.depth_now, inp.depth_median_7d
    if depth is not None and depth_median is not None and depth_median > 0:
        depth_ratio = depth / depth_median
        thin = at_most(depth, DEPTH_SHARE * depth_median)
    evidence = {
        "spread_ratio": spread_ratio,
        "depth_ratio": depth_ratio,
        "threshold_spread": SPREAD_MULTIPLE,
        "threshold_depth": DEPTH_SHARE,
    }
    missing = inp.spread_now is None and inp.depth_now is None
    return _answer(9, [wide, thin], missing=missing, evidence=evidence)


def _position_impact(inp: RiskInputs) -> CheckAnswer:
    atr = _atr(inp)
    loss = inp.unrealized_pct if inp.quantity_known else None
    share = inp.position_cost_share
    losing = None if loss is None else at_most(loss, POSITION_LOSS_PCT)
    large = None
    if inp.quantity_known:
        big = None if share is None else at_least(share, LARGE_POSITION_SHARE)
        large = _both(big, None if loss is None else at_most(loss, LARGE_POSITION_LOSS_PCT))
    near = distance = None
    if inp.bearish_level is not None and atr is not None:
        near = at_most(inp.price, inp.bearish_level + BEARISH_ATR * atr)
        distance = (inp.price - inp.bearish_level) / atr
    evidence = {
        "unrealized_pct": loss,
        "portfolio_share_pct": _pct(share),
        "price_idr": _idr(inp.price),
        "bearish_idr": _idr(inp.bearish_level),
        "bearish_distance_atr": distance,
        "quantity_known": inp.quantity_known,
    }
    return _answer(10, [losing, large, near], missing=not inp.quantity_known, evidence=evidence)


def answer_all(inp: RiskInputs) -> list[CheckAnswer]:
    """The 10 answers in question order."""
    return [
        _candle_close_drop(inp),
        _support_break(inp),
        _beyond_noise(inp),
        _selling_pressure(inp),
        _higher_tf_weak(inp),
        _weaker_than_market(inp),
        _risk_off(inp),
        _verified_bad_news(inp),
        _liquidity_worse(inp),
        _position_impact(inp),
    ]


def answer_counts(answers: Sequence[CheckAnswer]) -> dict[str, int]:
    """{"yes": y, "no": n, "unknown": u}."""
    return {key: sum(1 for answer in answers if answer.answer == key) for key in ("yes", "no", "unknown")}

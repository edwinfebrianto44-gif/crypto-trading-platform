"""Stress scenarios and the three main risks of the paper account (SPEC M4-M11 §B.2, BLUEPRINT.md §8.1).

Pure functions without I/O. Money is ``Decimal`` (50 significant digits, results rounded half-even to the
cent); shocks, reactions and returns are in percent (-20.0 is -20%).

A shock of k percent moves each holding by m_a = beta_a x k (beta to BTC, see app.risk.metrics.beta; None
counts as 1 and is labelled ``asumsi``) to p'_a = max(p_a x (1 + m_a), 0.01 x p_a), and values the account
two ways:

- value_hold = cash + sum(q_a x p'_a)                                (keep holding)
- value_exit = cash + sum(q_a x p'_a) x (1 - s)(1 - f - t)           (sell everything at p'_a)

with the exit factor of app.portfolio.valuation.exit_factor (ajaib_assumed_v1: fee f 0.30%, slippage s
0.10%, tax t 0.21%). The cost model itself is always an assumption: every result carries it under
``detail["costs"]`` with label ``asumsi``. ``ScenarioValue.assumption`` is True when the size of the move
rests on an assumption (a default beta, the -5% news fallback, fewer than 10 sentiment days or none); each
one is listed in ``detail["assumptions"]`` with label ``asumsi``.

Every detail also holds ``value_now_idr`` and ``exit_now_idr`` (the account now, held and liquidated) and
``change_exit_pct`` = value_exit / exit_now - 1 in percent: for the -20% shock the input of the
``scenario_loss`` risk ("-20% exit vs current liquidation").
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from typing import Any, Literal

from app.portfolio.valuation import assumptions, exit_factor, plain
from app.risk.metrics import at_least, at_most, quantile
from app.ta.paper import CostModel

CENT = Decimal("0.01")
PRICE_QUANTUM = Decimal("1e-10")
_CONTEXT = Context(prec=50, rounding=ROUND_HALF_EVEN)
_ONE = Decimal(1)
_ZERO = Decimal(0)
ASSUMED = "asumsi"

PRICE_SHOCKS_PCT: tuple[float, ...] = (-10.0, -20.0, -30.0, 10.0, 20.0)
PRICE_FLOOR = Decimal("0.01")  # a shocked price never falls below 1% of the current price
DEFAULT_BETA = 1.0
VOLATILITY_MULTIPLE = 2.0  # "volatilitas naik 2x": slippage and the X2 stop distance doubled
VOLUME_SLIPPAGE_MULTIPLE = 2.0  # "volume turun 50%": slippage doubled
X2_ATR_MULTIPLE = Decimal(3)  # BLUEPRINT §6 exit X2: highest close since entry - 3 x ATR14(4h)
NEWS_FALLBACK_PCT = -5.0  # SPEC E2-9, labelled "asumsi"
NEWS_MIN_N = 10
SENTIMENT_MIN_N = 10
SENTIMENT_QUANTILES = (0.10, 0.90)
EXTREME_FEAR_MAX = 10  # Fear & Greed at or below: extreme fear (also the sentiment_shock "fear" days)
EXTREME_GREED_MIN = 90  # at or above: extreme greed ("greed" days)
EXTREME_ATR_PERCENTILE = 95.0  # 90-day percentile of ATR% (1d) at or above: extreme volatility


def _check_money(value: object, name: str) -> None:
    """Money, prices and quantities are Decimal (SPEC §D.1); a float or an int is refused."""
    if not isinstance(value, Decimal):
        raise TypeError(f"{name} must be a Decimal, not {type(value).__name__} {value!r}")


@dataclass(frozen=True, slots=True)
class Holding:
    """One holding of the account at its current price."""

    asset: str
    quantity: Decimal
    price_idr: Decimal
    beta: float | None  # to BTC (app.risk.metrics.beta); None counts as 1, labelled "asumsi"

    def __post_init__(self) -> None:
        _check_money(self.quantity, f"{self.asset}: quantity")
        _check_money(self.price_idr, f"{self.asset}: price_idr")
        if not (self.quantity.is_finite() and self.quantity >= 0):
            raise ValueError(f"{self.asset}: quantity must be non-negative, not {self.quantity}")
        if not (self.price_idr.is_finite() and self.price_idr > 0):
            raise ValueError(f"{self.asset}: price must be positive, not {self.price_idr}")
        if self.beta is not None and not math.isfinite(self.beta):
            raise ValueError(f"{self.asset}: beta must be finite, not {self.beta}")


@dataclass(frozen=True, slots=True)
class ScenarioValue:
    """The account value under one scenario, held and after selling everything (exit costs included)."""

    code: str
    value_hold_idr: Decimal
    value_exit_idr: Decimal
    assumption: bool  # the size of the move rests on an assumption (listed in detail["assumptions"])
    detail: dict[str, Any]


def _dec(value: float) -> Decimal:
    if not math.isfinite(value):
        raise ValueError(f"value must be finite, not {value}")
    return Decimal(repr(value))


def _cents(value: Decimal) -> Decimal:
    rounded = value.quantize(CENT)
    return rounded.copy_abs() if rounded == 0 else rounded  # no "-0.00"


def _check_account(holdings: Sequence[Holding], cash_idr: Decimal) -> None:
    _check_money(cash_idr, "cash_idr")
    if not (cash_idr.is_finite() and cash_idr >= 0):
        raise ValueError(f"cash must be non-negative, not {cash_idr}")
    names = [holding.asset for holding in holdings]
    if len(set(names)) != len(names):
        raise ValueError(f"an asset is listed twice: {names}")


def _exit_factor(costs: CostModel, slippage_multiple: Decimal) -> Decimal:
    """valuation.exit_factor with the slippage multiplied: (1 - m x s)(1 - f - t)."""
    if slippage_multiple == _ONE:
        return exit_factor(costs)
    slippage, fee, tax = (_dec(value) for value in (costs.slippage, costs.fee, costs.sell_tax))
    factor = (1 - slippage * slippage_multiple) * (1 - fee - tax)
    if factor <= 0:
        raise ValueError(f"slippage x {slippage_multiple} leaves nothing after costs")
    return factor


def _beta(holding: Holding) -> float:
    return DEFAULT_BETA if holding.beta is None else holding.beta


def _revalue(
    holdings: Sequence[Holding], cash_idr: Decimal, shock: Decimal, factor: Decimal
) -> tuple[Decimal, Decimal, dict[str, Any]]:
    """Unrounded (value_hold, value_exit) after a shock (a fraction) and the per-asset detail."""
    hold = exit_value = cash_idr
    assets: dict[str, Any] = {}
    for holding in holdings:
        move = _dec(_beta(holding)) * shock
        moved = holding.price_idr * (1 + move)
        floor = holding.price_idr * PRICE_FLOOR
        price = max(moved, floor)
        value = holding.quantity * price
        hold += value
        exit_value += value * factor
        assets[holding.asset] = {
            "beta": _beta(holding),
            "beta_label": ASSUMED if holding.beta is None and shock != 0 else None,
            "move_pct": float(move * 100),
            "price_idr": plain(price.quantize(PRICE_QUANTUM)),
            "floored": moved < floor,
            "value_idr": plain(_cents(value)),
        }
    return hold, exit_value, assets


def _scenario(
    code: str,
    holdings: Sequence[Holding],
    cash_idr: Decimal,
    *,
    shock: Decimal,
    costs: CostModel,
    slippage_multiple: Decimal = _ONE,
    extra: Mapping[str, Any],
    assumed: Sequence[dict[str, Any]],
) -> ScenarioValue:
    _check_account(holdings, cash_idr)
    with localcontext(_CONTEXT):
        factor = _exit_factor(costs, slippage_multiple)
        hold, exit_value, assets = _revalue(holdings, cash_idr, shock, factor)
        now_hold, now_exit, _ = _revalue(holdings, cash_idr, _ZERO, exit_factor(costs))
        value_hold, value_exit, exit_now = _cents(hold), _cents(exit_value), _cents(now_exit)
        all_assumed = [*assumed]
        if shock != 0:
            all_assumed += [
                {"field": "beta", "asset": h.asset, "value": DEFAULT_BETA, "label": ASSUMED}
                for h in holdings
                if h.beta is None
            ]
        detail: dict[str, Any] = {
            **extra,
            "shock_pct": float(shock * 100),
            "slippage_multiple": float(slippage_multiple),
            "costs": assumptions(costs),
            "value_now_idr": plain(_cents(now_hold)),
            "exit_now_idr": plain(exit_now),
            "change_exit_pct": float((value_exit / exit_now - 1) * 100) if exit_now > 0 else None,
            "assets": assets,
            "assumptions": all_assumed,
        }
        return ScenarioValue(code, value_hold, value_exit, bool(all_assumed), detail)


def _shock(percent: float) -> Decimal:
    return _dec(percent) / 100


def _price_code(shock_pct: float) -> str:
    size = plain(abs(_dec(shock_pct)))
    if shock_pct < 0:
        return f"price_down_{size}"
    if shock_pct > 0:
        return f"price_up_{size}"
    return "price_flat"


def price_shock(
    holdings: Sequence[Holding], cash_idr: Decimal, shock_pct: float, costs: CostModel
) -> ScenarioValue:
    """BLUEPRINT §8.1 "harga turun 10/20/30%, naik 10/20%" (PRICE_SHOCKS_PCT): every holding moves by
    beta x shock_pct. Code ``price_down_20`` for -20, ``price_up_10`` for +10, ``price_flat`` for 0.

    Raises ValueError for a shock that is not finite, negative cash or an asset listed twice.
    """
    return _scenario(
        _price_code(shock_pct), holdings, cash_idr, shock=_shock(shock_pct), costs=costs, extra={}, assumed=[]
    )


def slippage_stress(
    holdings: Sequence[Holding],
    cash_idr: Decimal,
    *,
    multiple: float,
    costs: CostModel,
    code: str,
    atr_4h_idr: Mapping[str, Decimal] | None = None,
) -> ScenarioValue:
    """Prices unchanged, slippage x ``multiple``: value_exit = cash + sum(q x p) x (1 - m x s)(1 - f - t).

    BLUEPRINT §8.1 uses it twice with multiple 2: ``volatility_x2`` (VOLATILITY_MULTIPLE) and
    ``volume_minus_50`` (VOLUME_SLIPPAGE_MULTIPLE). With ``atr_4h_idr`` (ATR14(4h) in IDR per asset) the
    detail also states, for information, the X2 stop distance times the multiple (6 x ATR14(4h) for 2) per
    held asset, in IDR and in percent of the price. Raises ValueError unless the multiple is positive and
    leaves a positive exit factor, and as price_shock().
    """
    if not (math.isfinite(multiple) and multiple > 0):
        raise ValueError(f"multiple must be positive, not {multiple}")
    times = _dec(multiple)
    with localcontext(_CONTEXT):
        extra: dict[str, Any] = {"slippage_pct": float(_dec(costs.slippage) * times * 100)}
        if atr_4h_idr is not None:
            stops: dict[str, Any] = {}
            for holding in holdings:
                atr = atr_4h_idr.get(holding.asset)
                if atr is None:
                    continue
                _check_money(atr, f"{holding.asset}: atr_4h_idr")
                if not (atr.is_finite() and atr >= 0):
                    raise ValueError(f"{holding.asset}: ATR must be non-negative, not {atr}")
                distance = X2_ATR_MULTIPLE * times * atr
                stops[holding.asset] = {
                    "atr_4h_idr": plain(atr),
                    "atr_multiple": float(X2_ATR_MULTIPLE * times),
                    "distance_idr": plain(distance.quantize(PRICE_QUANTUM)),
                    "distance_pct": float(distance / holding.price_idr * 100),
                }
            extra["x2_stop"] = stops
    return _scenario(
        code,
        holdings,
        cash_idr,
        shock=_ZERO,
        costs=costs,
        slippage_multiple=times,
        extra=extra,
        assumed=[],
    )


def news_shock(
    holdings: Sequence[Holding],
    cash_idr: Decimal,
    reactions: Sequence[float],
    costs: CostModel,
    *,
    fallback_pct: float = NEWS_FALLBACK_PCT,
    min_n: int = NEWS_MIN_N,
) -> ScenarioValue:
    """``news_negative``: the median of ``reactions`` (24 h returns in percent after verified NEGATIVE or
    VERY_NEGATIVE items with a stored reaction) applied through beta like a price shock.

    With fewer than ``min_n`` reactions the move is ``fallback_pct`` (-5%), labelled ``asumsi`` (SPEC
    E2-9). The measured median is used as it is, also when it is positive. Raises ValueError for a reaction
    that is not finite or min_n below 1, and as price_shock().
    """
    if min_n < 1:
        raise ValueError("min_n must be at least 1")
    median = quantile(reactions, 0.5)
    count = len(reactions)
    assumed: list[dict[str, Any]] = []
    if median is not None and count >= min_n:
        move_pct, source = median, "median"
    else:
        move_pct, source = fallback_pct, "fallback"
        assumed.append(
            {"field": "shock_pct", "value": fallback_pct, "n": count, "min_n": min_n, "label": ASSUMED}
        )
    extra = {"n": count, "min_n": min_n, "median_pct": median, "move_source": source}
    return _scenario(
        "news_negative", holdings, cash_idr, shock=_shock(move_pct), costs=costs, extra=extra, assumed=assumed
    )


def sentiment_shock(
    holdings: Sequence[Holding],
    cash_idr: Decimal,
    btc_7d_returns: Sequence[float],
    costs: CostModel,
    *,
    tail: Literal["fear", "greed"],
    min_n: int = SENTIMENT_MIN_N,
) -> ScenarioValue:
    """``sentiment_fear`` / ``sentiment_greed``: BTC 7-day forward returns (percent) on the days with Fear &
    Greed <= 10 (``fear``) or >= 90 (``greed``) since 2018-02-01, applied through beta.

    The values are those of the median; the detail adds the 10th and 90th percentiles (numpy's linear
    method) with the account values at each. Fewer than ``min_n`` days are labelled ``asumsi`` (small
    sample, as BLUEPRINT §8.1 does for news). Without any day (history not loaded) there is nothing to
    measure: the move is 0% (today's values), ``move_source`` is ``no_data`` and the move is labelled
    ``asumsi``, so a caller never reads it as a measured outcome. Raises ValueError for an unknown tail, a
    return that is not finite or min_n below 1, and as price_shock().
    """
    if tail not in ("fear", "greed"):
        raise ValueError(f"tail must be 'fear' or 'greed', not {tail!r}")
    if min_n < 1:
        raise ValueError("min_n must be at least 1")
    median = quantile(btc_7d_returns, 0.5)
    low_q, high_q = SENTIMENT_QUANTILES
    p10, p90 = quantile(btc_7d_returns, low_q), quantile(btc_7d_returns, high_q)
    count = len(btc_7d_returns)
    extra: dict[str, Any] = {
        "tail": tail,
        "fear_greed_rule": f"<= {EXTREME_FEAR_MAX}" if tail == "fear" else f">= {EXTREME_GREED_MIN}",
        "n": count,
        "min_n": min_n,
        "median_pct": median,
        "p10_pct": p10,
        "p90_pct": p90,
        "move_source": "no_data" if median is None else "median",
    }
    for label, percent in (("p10", p10), ("p90", p90)):
        extra[label] = None
        if percent is not None:
            spread = price_shock(holdings, cash_idr, percent, costs)
            extra[label] = {
                "value_hold_idr": plain(spread.value_hold_idr),
                "value_exit_idr": plain(spread.value_exit_idr),
            }
    assumed: list[dict[str, Any]] = []
    if median is None:
        assumed.append({"field": "shock_pct", "value": 0.0, "n": 0, "min_n": min_n, "label": ASSUMED})
    elif count < min_n:
        assumed.append({"field": "sample", "n": count, "min_n": min_n, "label": ASSUMED})
    return _scenario(
        f"sentiment_{tail}",
        holdings,
        cash_idr,
        shock=_shock(0.0 if median is None else median),
        costs=costs,
        extra=extra,
        assumed=assumed,
    )


# --- the three main risks (S7 daily report) ----------------------------------------------------------------

RiskLevelName = Literal["high", "medium", "low"]
RISK_LEVELS: tuple[RiskLevelName, ...] = ("high", "medium", "low")
# Ties between equal levels are broken in this fixed order (SPEC §B.2).
RISK_ORDER: tuple[str, ...] = (
    "extreme_conditions",
    "news_negative",
    "drawdown_excess",
    "liquidity",
    "concentration",
    "volatility",
    "scenario_loss",
)


@dataclass(frozen=True, slots=True)
class RiskItem:
    """A candidate main risk; ``value`` in the unit of its rule (THRESHOLDS, news_risk, extreme_risk)."""

    code: str
    level: RiskLevelName
    value: float | None
    data: dict[str, Any]

    def __post_init__(self) -> None:
        if self.level not in RISK_LEVELS:
            raise ValueError(f"level must be one of {RISK_LEVELS}, not {self.level!r}")


@dataclass(frozen=True, slots=True)
class Threshold:
    high: float
    medium: float
    rising: bool  # True: the risk grows with the value (level when value >= threshold); False: when <=


# v1 thresholds (SPEC §B.2). Units of the value:
# - scenario_loss: change_exit_pct of the -20% price shock (percent, negative is a loss);
# - drawdown_excess: max drawdown of utama minus that of bh_ew5 since T0, percentage points;
# - concentration: largest sleeve in percent of the account market value (metrics.concentration x 100);
# - liquidity: position value in percent of the 7-day median bid_depth_1pct (the largest of the holdings);
# - volatility: 90-day percentile of ATR% (1d), 0-100 (the highest of the holdings).
THRESHOLDS: dict[str, Threshold] = {
    "scenario_loss": Threshold(high=-15.0, medium=-8.0, rising=False),
    "drawdown_excess": Threshold(high=2.0, medium=1.0, rising=True),
    "concentration": Threshold(high=40.0, medium=30.0, rising=True),
    "liquidity": Threshold(high=20.0, medium=5.0, rising=True),
    "volatility": Threshold(high=95.0, medium=90.0, rising=True),
}


def threshold_risk(
    code: str, value: float | None, *, data: Mapping[str, Any] | None = None
) -> RiskItem | None:
    """The candidate ``code`` with its level from THRESHOLDS (boundaries count as reached).

    None when the value is unknown: missing data is not a risk, the snapshot reports it separately. ``data``
    is copied into the item with the two thresholds added. Raises ValueError for a code without a
    threshold rule or a value that is not finite.
    """
    threshold = THRESHOLDS.get(code)
    if threshold is None:
        raise ValueError(f"no threshold rule for {code!r}")
    if value is None:
        return None
    if not math.isfinite(value):
        raise ValueError(f"{code}: value must be finite, not {value}")
    reached = at_least if threshold.rising else at_most
    level: RiskLevelName = "low"
    if reached(value, threshold.high):
        level = "high"
    elif reached(value, threshold.medium):
        level = "medium"
    details = {**(data or {}), "threshold_high": threshold.high, "threshold_medium": threshold.medium}
    return RiskItem(code, level, value, details)


def news_risk(impacts: Sequence[str] | None, *, data: Mapping[str, Any] | None = None) -> RiskItem | None:
    """``news_negative`` from the impacts of the verified relevant items on run assets in the last 24 h.

    High with a VERY_NEGATIVE item, medium with a NEGATIVE one, else low; ``value`` is the number of such
    items (other impacts are ignored). None when the news state is unknown (news service down).
    """
    if impacts is None:
        return None
    very = sum(1 for impact in impacts if impact == "VERY_NEGATIVE")
    negative = sum(1 for impact in impacts if impact == "NEGATIVE")
    level: RiskLevelName = "high" if very else "medium" if negative else "low"
    details = {**(data or {}), "very_negative": very, "negative": negative}
    return RiskItem("news_negative", level, float(very + negative), details)


def extreme_risk(
    *, fear_greed: int | None, atr_percentile: float | None, data: Mapping[str, Any] | None = None
) -> RiskItem | None:
    """``extreme_conditions``: high when the latest published Fear & Greed is <= 10 or >= 90, or the 90-day
    percentile of ATR% (1d) is >= 95; low otherwise.

    ``value`` is None (the two inputs are in ``data``). None when both inputs are unknown; with one of them
    unknown the other decides. Raises ValueError for a Fear & Greed outside 0-100 or a percentile that is
    not finite.
    """
    if fear_greed is None and atr_percentile is None:
        return None
    if fear_greed is not None and not 0 <= fear_greed <= 100:
        raise ValueError(f"Fear & Greed must be within 0-100, not {fear_greed}")
    if atr_percentile is not None and not math.isfinite(atr_percentile):
        raise ValueError(f"percentile must be finite, not {atr_percentile}")
    fear = fear_greed is not None and fear_greed <= EXTREME_FEAR_MAX
    greed = fear_greed is not None and fear_greed >= EXTREME_GREED_MIN
    volatile = atr_percentile is not None and at_least(atr_percentile, EXTREME_ATR_PERCENTILE)
    details = {
        **(data or {}),
        "fear_greed": fear_greed,
        "atr_percentile_1d": atr_percentile,
        "extreme_fear": fear,
        "extreme_greed": greed,
        "extreme_volatility": volatile,
    }
    return RiskItem("extreme_conditions", "high" if fear or greed or volatile else "low", None, details)


def rank_risks(items: Sequence[RiskItem], *, limit: int = 3) -> list[RiskItem]:
    """The ``limit`` main risks: by level (high, medium, low), then in the fixed order RISK_ORDER.

    Codes outside RISK_ORDER come after the known ones of the same level, in input order. Raises
    ValueError for a negative limit.
    """
    if limit < 0:
        raise ValueError("limit must not be negative")
    order = {code: index for index, code in enumerate(RISK_ORDER)}
    rank = {level: index for index, level in enumerate(RISK_LEVELS)}
    ranked = sorted(items, key=lambda item: (rank[item.level], order.get(item.code, len(RISK_ORDER))))
    return ranked[:limit]

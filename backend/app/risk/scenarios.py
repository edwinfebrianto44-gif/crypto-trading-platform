"""Cut-loss scenarios of scenario_rules v1 (SPEC M4-M11 §B.6, AGENT_DESIGN.md §7.4).

Inputs: P (primary reference, IDR), ATR = ATR14(1h), ATR4 = ATR14(4h), sigma_d (stdev of daily log returns
over 30 days), S1 and S2 (supports with >= 2 touches), R1, the position's Q and C, the portfolio cost, the
bid depth within 1% in IDR and the cost model (exit factor (1 - s)(1 - f - t), app.portfolio.valuation).

| Scenario | Level |
|---|---|
| Normal | max(S1, P - ATR4) |
| Bearish (level evaluasi cut-loss) | S1 - 0.5 x ATR |
| Severe | min(S2, P x e^(-3 sigma_d)), at most Bearish |
| Recovery | break-even C / (Q x exit_factor), plus R1 |

Without a verified support: Normal = P - ATR4, Bearish = P - 2 x ATR4, Severe = P x e^(-3 sigma_d) at most
Bearish, labelled "tanpa support terverifikasi". Rules where the SPEC is silent:

- a support at or above P is no longer below the price (it broke, or the IDX price trades under the
  converted Binance level), so it is left out and the next one moves up (source ``ignored_supports``);
- without sigma_d (fewer than 30 daily returns) Severe is S2 alone, and unknown without S2 either;
- every level is kept within [0.01 x P, P] and the chain is clamped from the top, so
  Severe <= Bearish <= Normal <= P holds for every input (property test); levels are rounded down to
  1e-10 IDR, which keeps that order.

Per scenario (ScenarioData): the price and its % from P; P/L after exit costs Q x L x exit_factor - C to
the cent; that P/L in percent of the position cost (``drawdown_pct``) and of the portfolio cost
(``portfolio_share_pct``); the distance (L - P) / ATR; and a ``source`` with the formula, inputs, level
metadata, flags and the cost model labelled ``asumsi``. Q x L above 20% of the depth sets the slippage
warning ("slippage bisa jauh lebih besar"). The template adds the fixed sentence: level bukan jaminan harga
eksekusi; harga bisa melompat; sistem tidak memasang order.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import ROUND_FLOOR, ROUND_HALF_EVEN, Context, Decimal, localcontext
from typing import Any, Literal

from app.notifier.contracts import ScenarioData
from app.portfolio.valuation import assumptions, exit_factor, plain
from app.ta.paper import CostModel

CENT = Decimal("0.01")
LEVEL_QUANTUM = Decimal("1e-10")
BREAK_EVEN_QUANTUM = Decimal("1e-10")  # as app.portfolio.valuation.value_position
_CONTEXT = Context(prec=50, rounding=ROUND_HALF_EVEN)

NORMAL_ATR4 = Decimal(1)  # Normal = max(S1, P - 1 x ATR14(4h)), or P - 1 x ATR14(4h) without a support
BEARISH_ATR = Decimal("0.5")  # Bearish = S1 - 0.5 x ATR14(1h)
NO_SUPPORT_BEARISH_ATR4 = Decimal(2)  # Bearish = P - 2 x ATR14(4h) without a verified support
SEVERE_SIGMAS = Decimal(3)  # Severe = P x e^(-3 sigma_d)
FLOOR_FRACTION = Decimal("0.01")  # no level below 1% of P
DEPTH_WARNING_SHARE = Decimal("0.2")  # Q x L above 20% of the bid depth within 1%

NO_SUPPORT_LABEL = "tanpa support terverifikasi"
CUT_LOSS_LABEL = "level evaluasi cut-loss"
FLOOR_NOTE = "dibatasi 1% dari harga sekarang"
CLAMP_NOTE = "dibatasi di level Bearish"
SEVERE_UNKNOWN_NOTE = "volatilitas harian 30 hari dan S2 belum tersedia"
RECOVERY_UNKNOWN_NOTE = "kuantitas atau modal belum diisi"

ScenarioName = Literal["normal", "bearish", "severe", "recovery"]


@dataclass(frozen=True, slots=True)
class ScenarioInputs:
    price: Decimal  # P, primary reference in IDR
    atr_1h: Decimal  # ATR14(1h) in IDR
    atr_4h: Decimal  # ATR14(4h) in IDR
    sigma_daily: float | None  # stdev of 30 daily log returns; None when fewer are available
    s1: Decimal | None  # nearest verified support (>= 2 touches), IDR
    s2: Decimal | None  # the next one
    r1: Decimal | None  # nearest resistance
    quantity: Decimal | None  # Q; None while the user has not entered it
    cost_basis: Decimal | None  # C, open cost of the position
    portfolio_cost: Decimal | None  # open cost of the whole portfolio
    depth_1pct_idr: Decimal | None  # bid depth within 1% (x USDT/IDR)
    costs: CostModel
    # Optional metadata per level ("s1", "s2", "r1"), e.g. touches, timeframe and age, copied to the source.
    level_info: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        money = ("price", "atr_1h", "atr_4h", "s1", "s2", "r1", "quantity", "cost_basis", "portfolio_cost")
        for name in (*money, "depth_1pct_idr"):
            given: object = getattr(self, name)
            if given is not None and not isinstance(given, Decimal):
                # Money, prices and quantities are Decimal (SPEC §D.1); a float or an int is refused.
                raise TypeError(f"{name} must be a Decimal, not {type(given).__name__} {given!r}")
        if not (self.price.is_finite() and self.price > 0):
            raise ValueError(f"price must be positive, not {self.price}")
        for name in ("atr_1h", "atr_4h"):
            value: Decimal = getattr(self, name)
            if not (value.is_finite() and value >= 0):
                raise ValueError(f"{name} must be non-negative, not {value}")
        if self.sigma_daily is not None and not (math.isfinite(self.sigma_daily) and self.sigma_daily >= 0):
            raise ValueError(f"sigma_daily must be non-negative, not {self.sigma_daily}")
        for name in ("s1", "s2", "r1"):
            level: Decimal | None = getattr(self, name)
            if level is not None and not (level.is_finite() and level > 0):
                raise ValueError(f"{name} must be positive, not {level}")
        for name in ("quantity", "cost_basis", "portfolio_cost", "depth_1pct_idr"):
            amount: Decimal | None = getattr(self, name)
            if amount is not None and not (amount.is_finite() and amount >= 0):
                raise ValueError(f"{name} must be non-negative, not {amount}")


@dataclass(frozen=True, slots=True)
class ScenarioSet:
    scenarios: tuple[ScenarioData, ...]  # normal, bearish, severe, recovery
    slippage_warning: bool
    verified_support: bool


def _text(value: Decimal | None) -> str | None:
    return None if value is None else plain(value)


def _cents(value: Decimal) -> Decimal:
    rounded = value.quantize(CENT)
    return rounded.copy_abs() if rounded == 0 else rounded  # no "-0.00"


def _clamp(raw: Decimal, low: Decimal, high: Decimal) -> Decimal:
    """``raw`` within [low, high], rounded down to LEVEL_QUANTUM (rounding down keeps it <= high)."""
    return min(max(raw, low), high).quantize(LEVEL_QUANTUM, rounding=ROUND_FLOOR)


def _share(amount: Decimal | None, total: Decimal | None) -> float | None:
    if amount is None or total is None or total <= 0:
        return None
    return float(amount / total * 100)


def _supports(inp: ScenarioInputs) -> tuple[list[tuple[str, Decimal]], list[dict[str, Any]]]:
    """Supports below P, nearest first, and the ones left out because they are at or above P."""
    below: list[tuple[str, Decimal]] = []
    ignored: list[dict[str, Any]] = []
    for name, level in (("s1", inp.s1), ("s2", inp.s2)):
        if level is None:
            continue
        if level < inp.price:
            below.append((name, level))
        else:
            ignored.append({"name": name, "price_idr": plain(level), "reason": "at_or_above_price"})
    below.sort(key=lambda item: item[1], reverse=True)
    return below, ignored


def _info(inp: ScenarioInputs, name: str | None) -> dict[str, Any] | None:
    if name is None or name not in inp.level_info:
        return None
    return {"input": name, **inp.level_info[name]}


def _scenario(
    name: ScenarioName,
    level: Decimal | None,
    inp: ScenarioInputs,
    factor: Decimal,
    source: dict[str, Any],
    note: str | None,
) -> ScenarioData:
    pnl = None
    if level is not None and inp.quantity is not None and inp.cost_basis is not None:
        pnl = _cents(inp.quantity * level * factor - inp.cost_basis)
    return ScenarioData(
        name=name,
        price_idr=_text(level),
        pct_from_price=None if level is None else float((level / inp.price - 1) * 100),
        pnl_after_exit_idr=_text(pnl),
        drawdown_pct=_share(pnl, inp.cost_basis),
        portfolio_share_pct=_share(pnl, inp.portfolio_cost),
        distance_atr=None if level is None or inp.atr_1h == 0 else float((level - inp.price) / inp.atr_1h),
        source=source,
        note=note,
    )


@dataclass(frozen=True, slots=True)
class _Level:
    """One scenario level before it becomes ScenarioData."""

    name: ScenarioName
    price: Decimal | None  # clamped and rounded; None when it cannot be computed
    source: dict[str, Any]
    note: str | None


def _downside(inp: ScenarioInputs, costs: dict[str, Any]) -> tuple[_Level, _Level, _Level, bool]:
    """Normal, Bearish and Severe, and whether a verified support below P exists."""
    price, atr, atr4 = inp.price, inp.atr_1h, inp.atr_4h
    floor = price * FLOOR_FRACTION
    supports, ignored = _supports(inp)
    s1_name, s1 = supports[0] if supports else (None, None)
    s2_name, s2 = supports[1] if len(supports) > 1 else (None, None)
    common = {
        "price_idr": plain(price),
        "verified_support": s1 is not None,
        "label": None if s1 is not None else NO_SUPPORT_LABEL,
        "costs": costs,
    }
    if s1 is not None:
        normal_raw = max(s1, price - NORMAL_ATR4 * atr4)
        normal_formula = "max(S1, P - 1 x ATR4)"
        basis = "s1" if s1 >= price - NORMAL_ATR4 * atr4 else "atr_4h"
        bearish_raw = s1 - BEARISH_ATR * atr
        bearish_formula = "S1 - 0.5 x ATR"
    else:
        normal_raw = price - NORMAL_ATR4 * atr4
        normal_formula, basis = "P - 1 x ATR4", "atr_4h"
        bearish_raw = price - NO_SUPPORT_BEARISH_ATR4 * atr4
        bearish_formula = "P - 2 x ATR4"
    sigma_level = None
    if inp.sigma_daily is not None:
        sigma_level = price * (-SEVERE_SIGMAS * Decimal(repr(inp.sigma_daily))).exp()
    candidates = [value for value in (s2, sigma_level) if value is not None]
    severe_raw = min(candidates) if candidates else None

    normal_price = _clamp(normal_raw, floor, price)
    bearish_price = _clamp(bearish_raw, floor, normal_price)
    severe_price = None if severe_raw is None else _clamp(severe_raw, floor, bearish_price)
    severe_floored = severe_raw is not None and severe_raw < floor
    clamped = severe_raw is not None and not severe_floored and severe_raw > bearish_price
    severe_note = FLOOR_NOTE if severe_floored else CLAMP_NOTE if clamped else None

    normal = _Level(
        "normal",
        normal_price,
        {
            **common,
            "formula": normal_formula,
            "basis": basis,
            "s1_idr": _text(s1),
            "atr_4h_idr": plain(atr4),
            "support": _info(inp, s1_name),
            "ignored_supports": ignored,
            "floored": normal_raw < floor,
        },
        FLOOR_NOTE if normal_raw < floor else None,
    )
    bearish = _Level(
        "bearish",
        bearish_price,
        {
            **common,
            "formula": bearish_formula,
            "role": CUT_LOSS_LABEL,
            "s1_idr": _text(s1),
            "atr_1h_idr": plain(atr),
            "atr_4h_idr": plain(atr4),
            "support": _info(inp, s1_name),
            "floored": bearish_raw < floor,
        },
        FLOOR_NOTE if bearish_raw < floor else None,
    )
    severe = _Level(
        "severe",
        severe_price,
        {
            **common,
            "formula": "min(S2, P x e^(-3 sigma_d)), <= Bearish",
            "s2_idr": _text(s2),
            "support": _info(inp, s2_name),
            "sigma_daily": inp.sigma_daily,
            "sigma_level_idr": None if sigma_level is None else plain(sigma_level.quantize(LEVEL_QUANTUM)),
            "clamped_to_bearish": clamped,
            "floored": severe_floored,
        },
        SEVERE_UNKNOWN_NOTE if severe_price is None else severe_note,
    )
    return normal, bearish, severe, s1 is not None


def _recovery(inp: ScenarioInputs, factor: Decimal, costs: dict[str, Any]) -> _Level:
    """Break-even after exit costs, as app.portfolio.valuation computes it, plus R1 above P."""
    price = inp.price
    break_even = None
    if inp.quantity is not None and inp.quantity > 0 and inp.cost_basis is not None:
        break_even = (inp.cost_basis / (inp.quantity * factor)).quantize(BREAK_EVEN_QUANTUM)
    r1 = inp.r1 if inp.r1 is not None and inp.r1 > price else None
    source = {
        "price_idr": plain(price),
        "formula": "C / (Q x exit_factor)",
        "break_even_idr": _text(break_even),
        "exit_factor": plain(factor),
        "r1_idr": _text(r1),
        "r1_pct_from_price": None if r1 is None else float((r1 / price - 1) * 100),
        "resistance": None if r1 is None else _info(inp, "r1"),
        "ignored_resistance": None if inp.r1 is None or r1 is not None else plain(inp.r1),
        "costs": costs,
    }
    return _Level("recovery", break_even, source, None if break_even is not None else RECOVERY_UNKNOWN_NOTE)


def _slippage(inp: ScenarioInputs, level: Decimal | None) -> bool:
    if level is None or inp.quantity is None or inp.depth_1pct_idr is None:
        return False
    return inp.quantity * level > DEPTH_WARNING_SHARE * inp.depth_1pct_idr


def scenarios(inp: ScenarioInputs) -> ScenarioSet:
    """Normal, Bearish, Severe and Recovery for one position (module docstring for the rules)."""
    with localcontext(_CONTEXT):
        factor = exit_factor(inp.costs)
        costs = assumptions(inp.costs)
        normal, bearish, severe, verified = _downside(inp, costs)
        levels = (normal, bearish, severe, _recovery(inp, factor, costs))
        warnings = [_slippage(inp, level.price) for level in levels]
        items = tuple(
            _scenario(
                level.name,
                level.price,
                inp,
                factor,
                {**level.source, "slippage_warning": warning},
                level.note,
            )
            for level, warning in zip(levels, warnings, strict=True)
        )
        return ScenarioSet(scenarios=items, slippage_warning=any(warnings), verified_support=verified)

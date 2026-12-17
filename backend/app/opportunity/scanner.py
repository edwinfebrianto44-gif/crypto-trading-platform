"""Opportunity plans for bullish TA setups (M8, SPEC §B.7 "Scanner", ``opportunity_rules v1``); pure.

The runner maps one ``ta20`` row of ``ta_signals`` to a ``SetupInput``, keeps it when ``eligible`` and the
market is watched, and stores ``plan`` in ``opportunities``. The setup's prices (close, pattern low, ATR,
levels) are in the market's quote currency; ``idr_factor`` converts them to IDR at the entry reference (the
primary IDR price: Indodax, else Binance times USDT/IDR), so ``close * idr_factor`` is the entry reference E.
With ATR = ATR14 of the setup timeframe in IDR (every distance below uses it; ``atr_1h`` belongs to the
levels and is kept for the evidence):

- watch zone ``[max(S1, close - zone_atr * ATR), close]``; S1 counts when it is at or below the close;
- invalidation ``min(pattern low, zone low, S1 if within 1 ATR below the close) - invalidation_atr * ATR``,
  shown as "close {tf} di bawah X" (the zone low keeps the invalidation below the whole zone);
- chase limit ``close + chase_atr * ATR``;
- R1/R2: the resistances above the close, nearest first;
- ``expires_at``: candle close + ``expiry_candles`` times the timeframe. The candle close is the signal open
  time plus one timeframe, so a Binance-style ``close_time_ms`` (last millisecond) gives the same expiry;
- costs of ``app/ta/paper.CostModel``: round trip ``2f + t + 2s`` (about 1.01%), and the break-even
  ``E (1 + s)(1 + f) / ((1 - s)(1 - f - t))``, the exit price with a net return of 0.

IDR prices are rounded to ``PRICE_PLACES`` (``numeric(30,10)``): the invalidation down, the break-even up and
the rest half-even. ``plan`` raises ``ValueError`` when the prices give no valid plan (for example an ATR so
large that the invalidation would not be positive), so every returned plan has
``0 < invalidation < zone_low <= zone_high <= chase_limit`` and ``break_even >= zone_high``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN, Decimal
from typing import TYPE_CHECKING, Any

from app.market.timeframes import Timeframe

if TYPE_CHECKING:
    from app.core.config import OpportunitySettings
    from app.ta.paper import CostModel

RULES_VERSION = "opportunity_rules_v1"
BULLISH = "bullish"
SETUP_KINDS = frozenset({"reversal", "continuation"})
# Check 9 of app/ta/context.CHECK_NAMES; a failed regime check (False) excludes the setup, unknown does not.
REGIME_CHECK = "regime"
# S1 at most this many ATR below the close moves the invalidation below it.
NEAR_SUPPORT_ATR = Decimal(1)
PRICE_PLACES = Decimal("1E-10")


@dataclass(frozen=True, slots=True)
class SetupInput:
    """One ``ta20`` hit. ``context`` is the row's context (``checks``, ``warmup``, ...); ``support``,
    ``support2``, ``resistance``, ``resistance2`` and ``atr_1h`` are its levels (None: unknown); ``atr`` is
    ATR14 of ``timeframe``. Prices in the market's quote currency, ``idr_factor`` converts them to IDR."""

    market_id: int
    asset: str
    timeframe: str
    signal_open_time_ms: int
    close_time_ms: int
    name: str
    detector_version: int
    direction: str
    kind: str
    context: Mapping[str, Any]
    pattern_low: float
    close: float
    atr: float
    support: float | None
    support2: float | None
    resistance: float | None
    resistance2: float | None
    atr_1h: float | None
    idr_factor: Decimal


@dataclass(frozen=True, slots=True)
class OpportunityPlan:
    """IDR prices of one opportunity. ``costs``: the cost model with ``round_trip`` (``2f + t + 2s``),
    ``round_trip_compound`` (``CostModel.round_trip``), ``entry_reference`` and ``break_even`` (decimal
    strings), as stored in ``opportunities.costs``."""

    zone_low: Decimal
    zone_high: Decimal
    invalidation: Decimal
    chase_limit: Decimal
    r1: Decimal | None
    r2: Decimal | None
    expires_at: datetime
    costs: dict[str, Any]
    break_even: Decimal


def eligible(setup: SetupInput, *, timeframes: frozenset[str]) -> bool:
    """The scanner's candidate rule except the runner's parts (a ``ta20`` row of a watched market): bullish,
    reversal or continuation, timeframe in ``timeframes`` (``OPPORTUNITY_TIMEFRAMES``), ``warmup.stable``,
    check 9 (``regime``) not failed, and prices a plan can be made from."""
    return (
        setup.direction == BULLISH
        and setup.kind in SETUP_KINDS
        and setup.timeframe in timeframes
        and _warmed_up(setup.context)
        and check_passed(setup.context, REGIME_CHECK) is not False
        and _plannable(setup)
    )


def plan(setup: SetupInput, *, costs: CostModel, settings: OpportunitySettings) -> OpportunityPlan:
    """Watch zone, invalidation, chase limit, R1/R2, expiry, costs and break-even of ``setup`` in IDR."""
    timeframe = _timeframe(setup.timeframe)
    if timeframe is None or not _plannable(setup):
        raise ValueError(f"{setup.asset} {setup.timeframe} {setup.name}: no valid prices for a plan")
    factor = setup.idr_factor
    close = _idr(setup.close, factor)
    atr = _idr(setup.atr, factor)
    pattern_low = _idr(setup.pattern_low, factor)
    support = _idr_level(setup.support, factor)
    zone_floor = close - _decimal(settings.zone_atr) * atr
    zone_low = max(support, zone_floor) if support is not None and support <= close else zone_floor
    anchors = [pattern_low, zone_low]
    if support is not None and close - NEAR_SUPPORT_ATR * atr <= support <= close:
        anchors.append(support)
    invalidation = min(anchors) - _decimal(settings.invalidation_atr) * atr
    chase_limit = close + _decimal(settings.chase_atr) * atr
    resistances = sorted(
        {
            level
            for level in (_idr_level(setup.resistance, factor), _idr_level(setup.resistance2, factor))
            if level is not None and level > close
        }
    )
    fee, slippage, tax = _decimal(costs.fee), _decimal(costs.slippage), _decimal(costs.sell_tax)
    zone_low, zone_high = _round(zone_low), _round(close)
    invalidation, chase_limit = _round(invalidation, ROUND_FLOOR), _round(chase_limit)
    if not (0 < invalidation < zone_low <= zone_high <= chase_limit):
        raise ValueError(f"{setup.asset} {setup.timeframe} {setup.name}: ATR too large for a plan")
    # Break-even of the entry reference E as stored (the zone high).
    break_even = _round(
        zone_high * (1 + slippage) * (1 + fee) / ((1 - slippage) * (1 - fee - tax)), ROUND_CEILING
    )
    candle_close_ms = setup.signal_open_time_ms + timeframe.duration_ms
    expires_ms = candle_close_ms + settings.expiry_candles * timeframe.duration_ms
    return OpportunityPlan(
        zone_low=zone_low,
        zone_high=zone_high,
        invalidation=invalidation,
        chase_limit=chase_limit,
        r1=_round(resistances[0]) if resistances else None,
        r2=_round(resistances[1]) if len(resistances) > 1 else None,
        expires_at=datetime.fromtimestamp(expires_ms / 1000, UTC),
        costs={
            **costs.as_dict(),
            "round_trip": round(2 * costs.fee + costs.sell_tax + 2 * costs.slippage, 10),
            "round_trip_compound": round(costs.round_trip, 10),
            "entry_reference": str(zone_high),
            "break_even": str(break_even),
        },
        break_even=break_even,
    )


def check_passed(context: Mapping[str, Any], name: str) -> bool | None:
    """``context.checks.<name>.passed`` of a ``ta20`` row: True, False, or None (unknown or missing)."""
    checks = context.get("checks")
    check = checks.get(name) if isinstance(checks, Mapping) else None
    passed = check.get("passed") if isinstance(check, Mapping) else None
    return passed if isinstance(passed, bool) else None


def _warmed_up(context: Mapping[str, Any]) -> bool:
    warmup = context.get("warmup")
    return isinstance(warmup, Mapping) and warmup.get("stable") is True


def _plannable(setup: SetupInput) -> bool:
    return (
        _timeframe(setup.timeframe) is not None
        and all(math.isfinite(value) and value > 0 for value in (setup.close, setup.atr, setup.pattern_low))
        and setup.idr_factor.is_finite()
        and setup.idr_factor > 0
    )


def _timeframe(value: str) -> Timeframe | None:
    try:
        return Timeframe(value)
    except ValueError:
        return None


def _decimal(value: float) -> Decimal:
    return Decimal(repr(float(value)))


def _idr(value: float, factor: Decimal) -> Decimal:
    return _decimal(value) * factor


def _idr_level(value: float | None, factor: Decimal) -> Decimal | None:
    """A level in IDR; None for an unknown, non-finite or non-positive level."""
    if value is None or not math.isfinite(value) or value <= 0:
        return None
    return _idr(value, factor)


def _round(value: Decimal, rounding: str = ROUND_HALF_EVEN) -> Decimal:
    return value.quantize(PRICE_PLACES, rounding=rounding)

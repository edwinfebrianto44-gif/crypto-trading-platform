"""Opportunity scanner (M8, SPEC §B.7): candidate rule and plan prices (app/opportunity/scanner.py)."""

from __future__ import annotations

import math
import random
from dataclasses import replace
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal
from typing import Any

import pytest

from app.core.config import OpportunitySettings
from app.opportunity.scanner import OpportunityPlan, SetupInput, check_passed, eligible, plan
from app.ta.paper import AJAIB_ASSUMED, CostModel

SETTINGS = OpportunitySettings(
    timeframes="1h,4h",
    expiry_candles=4,
    zone_atr=0.5,
    invalidation_atr=0.25,
    chase_atr=0.5,
)
TIMEFRAMES = frozenset({"1h", "4h"})
OPEN_MS = int(datetime(2026, 12, 17, 1, tzinfo=UTC).timestamp() * 1000)
HOUR_MS = 3_600_000
FACTOR = Decimal(16000)


def _context(*, stable: bool | None = True, regime: bool | None = True) -> dict[str, Any]:
    context: dict[str, Any] = {"checks": {"near_sr": {"passed": True, "value": 0.4, "threshold": "<= 0.5"}}}
    if regime is not None:
        context["checks"]["regime"] = {"passed": regime, "value": "trend_up", "threshold": "not against"}
    if stable is not None:
        context["warmup"] = {"candles": 400, "stable": stable, "ema200_stable": False}
    return context


def _setup(**overrides: Any) -> SetupInput:
    setup = SetupInput(
        market_id=7,
        asset="SOL",
        timeframe="1h",
        signal_open_time_ms=OPEN_MS,
        close_time_ms=OPEN_MS + HOUR_MS,
        name="bullish_engulfing",
        detector_version=1,
        direction="bullish",
        kind="reversal",
        context=_context(),
        pattern_low=98.5,
        close=100.0,
        atr=2.0,
        support=99.2,
        support2=95.0,
        resistance=104.0,
        resistance2=108.0,
        atr_1h=1.5,
        idr_factor=FACTOR,
    )
    return replace(setup, **overrides)


def _break_even(entry: Decimal, costs: CostModel = AJAIB_ASSUMED) -> Decimal:
    fee, slippage, tax = (Decimal(repr(v)) for v in (costs.fee, costs.slippage, costs.sell_tax))
    value = entry * (1 + slippage) * (1 + fee) / ((1 - slippage) * (1 - fee - tax))
    return value.quantize(Decimal("1E-10"), rounding=ROUND_CEILING)


# --- eligible ---------------------------------------------------------------------------------------


def test_eligible_bullish_reversal_and_continuation() -> None:
    assert eligible(_setup(), timeframes=TIMEFRAMES)
    assert eligible(_setup(kind="continuation", timeframe="4h"), timeframes=TIMEFRAMES)


def test_eligible_accepts_timeframe_members_of_the_settings() -> None:
    assert eligible(_setup(), timeframes=frozenset(SETTINGS.timeframe_list))


@pytest.mark.parametrize(
    "overrides",
    [
        {"direction": "bearish"},
        {"direction": "neutral"},
        {"kind": "neutral"},
        {"timeframe": "15m"},
        {"timeframe": "1d"},
        {"context": _context(stable=False)},
        {"context": _context(stable=None)},
        {"context": _context(regime=False)},
        {"atr": 0.0},
        {"close": math.nan},
        {"pattern_low": -1.0},
        {"idr_factor": Decimal(0)},
    ],
)
def test_not_eligible(overrides: dict[str, Any]) -> None:
    assert not eligible(_setup(**overrides), timeframes=TIMEFRAMES)


def test_unknown_regime_check_is_not_a_failure() -> None:
    assert check_passed(_context(regime=None), "regime") is None
    assert eligible(_setup(context=_context(regime=None)), timeframes=TIMEFRAMES)
    assert check_passed({}, "regime") is None
    assert check_passed({"checks": {"regime": {"passed": "no"}}}, "regime") is None


def test_unknown_timeframe_is_not_eligible_even_when_listed() -> None:
    assert not eligible(_setup(timeframe="2h"), timeframes=frozenset({"2h"}))


# --- plan -------------------------------------------------------------------------------------------


def test_plan_worked_example() -> None:
    # IDR: close 1,600,000; ATR 32,000; pattern low 1,576,000; S1 1,587,200 (within 0.5 ATR).
    result = plan(_setup(), costs=AJAIB_ASSUMED, settings=SETTINGS)
    assert result.zone_high == Decimal(1_600_000)
    assert result.zone_low == Decimal(1_587_200)  # max(S1, close - 0.5 ATR = 1,584,000)
    assert result.invalidation == Decimal(1_568_000)  # min(pattern low, S1) - 0.25 ATR
    assert result.chase_limit == Decimal(1_616_000)  # close + 0.5 ATR
    assert (result.r1, result.r2) == (Decimal(1_664_000), Decimal(1_728_000))
    assert result.expires_at == datetime(2026, 12, 17, 6, tzinfo=UTC)  # close 02:00 + 4 x 1h
    assert result.break_even == _break_even(Decimal(1_600_000))
    assert abs(AJAIB_ASSUMED.net_return(1_600_000.0, float(result.break_even))) < 1e-12
    assert result.costs == {
        "name": "ajaib_assumed_v1",
        "fee": 0.003,
        "slippage": 0.001,
        "sell_tax": 0.0021,
        "round_trip": 0.0101,
        "round_trip_compound": round(AJAIB_ASSUMED.round_trip, 10),
        "entry_reference": str(result.zone_high),
        "break_even": str(result.break_even),
    }


def test_round_trip_is_about_one_percent() -> None:
    costs = plan(_setup(), costs=AJAIB_ASSUMED, settings=SETTINGS).costs
    assert costs["round_trip"] == pytest.approx(0.0101)
    assert 0.0100 < costs["round_trip_compound"] < costs["round_trip"]


def test_far_support_does_not_move_zone_or_invalidation() -> None:
    result = plan(_setup(support=96.0), costs=AJAIB_ASSUMED, settings=SETTINGS)
    assert result.zone_low == Decimal(1_584_000)  # close - 0.5 ATR
    assert result.invalidation == Decimal(1_568_000)  # pattern low - 0.25 ATR


def test_support_within_one_atr_moves_invalidation_below_it() -> None:
    result = plan(_setup(support=98.8, pattern_low=99.5), costs=AJAIB_ASSUMED, settings=SETTINGS)
    assert result.zone_low == Decimal(1_584_000)  # S1 1,580,800 is below close - 0.5 ATR
    assert result.invalidation == Decimal(1_572_800)  # S1 - 0.25 ATR


def test_invalidation_stays_below_zone_when_pattern_low_is_high() -> None:
    result = plan(_setup(support=None, pattern_low=99.9), costs=AJAIB_ASSUMED, settings=SETTINGS)
    assert result.zone_low == Decimal(1_584_000)
    assert result.invalidation == Decimal(1_576_000)  # zone low - 0.25 ATR


def test_support_above_close_is_ignored() -> None:
    result = plan(_setup(support=101.0), costs=AJAIB_ASSUMED, settings=SETTINGS)
    assert result.zone_low == Decimal(1_584_000)


def test_resistances_are_the_next_ones_above_the_close() -> None:
    result = plan(_setup(resistance=99.0, resistance2=105.0), costs=AJAIB_ASSUMED, settings=SETTINGS)
    assert (result.r1, result.r2) == (Decimal(1_680_000), None)
    result = plan(_setup(resistance=108.0, resistance2=104.0), costs=AJAIB_ASSUMED, settings=SETTINGS)
    assert (result.r1, result.r2) == (Decimal(1_664_000), Decimal(1_728_000))
    result = plan(_setup(resistance=None, resistance2=None), costs=AJAIB_ASSUMED, settings=SETTINGS)
    assert (result.r1, result.r2) == (None, None)


def test_expiry_follows_timeframe_and_settings() -> None:
    settings = OpportunitySettings(expiry_candles=2)
    result = plan(_setup(timeframe="4h"), costs=AJAIB_ASSUMED, settings=settings)
    assert result.expires_at == datetime(2026, 12, 17, 13, tzinfo=UTC)  # close 05:00 + 2 x 4h
    late = plan(_setup(close_time_ms=OPEN_MS + HOUR_MS - 1), costs=AJAIB_ASSUMED, settings=SETTINGS)
    assert late.expires_at == datetime(2026, 12, 17, 6, tzinfo=UTC)


def test_settings_distances_are_used() -> None:
    settings = OpportunitySettings(zone_atr=1.0, invalidation_atr=0.5, chase_atr=0.25)
    result = plan(_setup(support=None), costs=AJAIB_ASSUMED, settings=settings)
    assert result.zone_low == Decimal(1_568_000)
    assert result.invalidation == Decimal(1_552_000)  # min(1,576,000, 1,568,000) - 0.5 ATR
    assert result.chase_limit == Decimal(1_608_000)


def test_idr_factor_converts_quote_prices() -> None:
    result = plan(_setup(idr_factor=Decimal(1)), costs=AJAIB_ASSUMED, settings=SETTINGS)
    assert (result.zone_low, result.zone_high, result.invalidation) == (
        Decimal("99.2"),
        Decimal(100),
        Decimal(98),
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"atr": 250.0, "support": None},  # zone low and invalidation would be negative
        {"atr": 0.0},
        {"close": math.inf},
        {"idr_factor": Decimal(-1)},
        {"timeframe": "2h"},
    ],
)
def test_no_plan_for_invalid_prices(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="plan"):
        plan(_setup(**overrides), costs=AJAIB_ASSUMED, settings=SETTINGS)


def _random_setup(rng: random.Random) -> SetupInput:
    close = 10 ** rng.uniform(-3, 5)

    def level(low: float, high: float) -> float | None:
        return None if rng.random() < 0.25 else close * rng.uniform(low, high)

    return _setup(
        timeframe=rng.choice(["1h", "4h"]),
        signal_open_time_ms=OPEN_MS + rng.randrange(0, 1000) * 4 * HOUR_MS,
        close=close,
        atr=close * rng.uniform(0.001, 0.2),
        pattern_low=close * rng.uniform(0.8, 1.02),
        support=level(0.85, 1.02),
        resistance=level(0.95, 1.3),
        resistance2=level(0.95, 1.5),
        idr_factor=rng.choice([Decimal(1), Decimal(16000), Decimal("16543.21")]),
    )


def test_property_every_plan_is_consistent() -> None:
    rng = random.Random(20261217)
    for _ in range(1000):
        setup = _random_setup(rng)
        assert eligible(setup, timeframes=TIMEFRAMES)
        result = plan(setup, costs=AJAIB_ASSUMED, settings=SETTINGS)
        _assert_consistent(setup, result)


def _assert_consistent(setup: SetupInput, result: OpportunityPlan) -> None:
    assert 0 < result.invalidation < result.zone_low <= result.zone_high <= result.chase_limit
    assert result.zone_high == (Decimal(repr(setup.close)) * setup.idr_factor).quantize(Decimal("1E-10"))
    assert result.break_even > result.zone_high
    assert result.break_even == _break_even(result.zone_high)
    assert result.r1 is None or result.r1 > result.zone_high
    assert result.r2 is None or (result.r1 is not None and result.r2 > result.r1)
    duration = 4 * HOUR_MS if setup.timeframe == "4h" else HOUR_MS
    expected_ms = setup.signal_open_time_ms + 5 * duration
    assert result.expires_at == datetime.fromtimestamp(expected_ms / 1000, UTC)
    assert {"name", "fee", "slippage", "sell_tax", "round_trip", "break_even"} <= result.costs.keys()

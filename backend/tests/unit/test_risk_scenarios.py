"""Cut-loss scenarios (app/risk/scenarios.py): hand calculations and a property test of the level order."""

from __future__ import annotations

import json
import random
from dataclasses import replace
from datetime import UTC, datetime
from decimal import ROUND_FLOOR, Decimal, localcontext
from typing import Any

import pytest

from app.notifier.contracts import ScenarioData
from app.portfolio.prices import Price
from app.portfolio.valuation import value_position
from app.risk.scenarios import (
    CLAMP_NOTE,
    CUT_LOSS_LABEL,
    FLOOR_NOTE,
    NO_SUPPORT_LABEL,
    RECOVERY_UNKNOWN_NOTE,
    SEVERE_UNKNOWN_NOTE,
    ScenarioInputs,
    ScenarioSet,
    scenarios,
)
from app.ta.paper import AJAIB_ASSUMED

D = Decimal
EXIT = D("0.9939051")  # (1 - 0,10%) x (1 - 0,30% - 0,21%)
NOW = datetime(2026, 12, 20, 7, 0, tzinfo=UTC)
# BTC at Rp1.452.000.000; 0,01 BTC bought for Rp15.000.000 in a portfolio of Rp50.000.000.
BASE = ScenarioInputs(
    price=D("1452000000"),
    atr_1h=D("12000000"),
    atr_4h=D("22000000"),
    sigma_daily=0.01,
    s1=D("1440000000"),
    s2=D("1380000000"),
    r1=D("1500000000"),
    quantity=D("0.01"),
    cost_basis=D("15000000"),
    portfolio_cost=D("50000000"),
    depth_1pct_idr=D("2000000000"),
    costs=AJAIB_ASSUMED,
)


def by_name(result: ScenarioSet) -> dict[str, ScenarioData]:
    assert [s["name"] for s in result.scenarios] == ["normal", "bearish", "severe", "recovery"]
    return {s["name"]: s for s in result.scenarios}


def price_of(scenario: ScenarioData) -> Decimal | None:
    return None if scenario["price_idr"] is None else D(scenario["price_idr"])


def test_scenarios_with_two_verified_supports_by_hand() -> None:
    result = scenarios(BASE)
    assert (result.verified_support, result.slippage_warning) == (True, False)
    s = by_name(result)
    # Normal = max(S1 1.440.000.000, P - ATR4 1.430.000.000)
    normal = s["normal"]
    assert normal["price_idr"] == "1440000000"
    assert normal["pct_from_price"] == pytest.approx(-0.826446281, abs=1e-9)
    # 0,01 x 1.440.000.000 x 0,9939051 - 15.000.000 = 14.312.233,44 - 15.000.000
    assert normal["pnl_after_exit_idr"] == "-687766.56"
    assert normal["drawdown_pct"] == pytest.approx(-4.5851104)
    assert normal["portfolio_share_pct"] == pytest.approx(-1.37553312)
    assert normal["distance_atr"] == -1.0
    assert normal["source"]["basis"] == "s1"
    assert normal["note"] is None
    # Bearish = S1 - 0,5 x ATR = 1.440.000.000 - 6.000.000
    bearish = s["bearish"]
    assert bearish["price_idr"] == "1434000000"
    assert bearish["pnl_after_exit_idr"] == "-747400.87"  # -747.400,866
    assert bearish["distance_atr"] == -1.5
    assert bearish["source"]["role"] == CUT_LOSS_LABEL
    # Severe = min(S2 1.380.000.000, P x e^-0,03 = 1.409.086.914,71)
    severe = s["severe"]
    assert severe["price_idr"] == "1380000000"
    assert severe["pnl_after_exit_idr"] == "-1284109.62"
    assert severe["distance_atr"] == -6.0
    assert severe["source"]["clamped_to_bearish"] is False
    assert severe["source"]["sigma_level_idr"] == "1409086914.7124338729"
    # Recovery: 15.000.000 / (0,01 x 0,9939051) = 1.509.198.413,41
    recovery = s["recovery"]
    assert recovery["price_idr"] == "1509198413.4098919504"
    assert recovery["pct_from_price"] == pytest.approx(3.93928467)
    assert recovery["pnl_after_exit_idr"] == "0"
    assert recovery["distance_atr"] == pytest.approx(4.76653445)
    assert recovery["source"]["r1_idr"] == "1500000000"
    assert recovery["source"]["r1_pct_from_price"] == pytest.approx(3.30578512)


def test_the_break_even_is_the_valuation_one() -> None:
    prices = {"IDX": Price("IDX", BASE.price, NOW)}
    valuation = value_position(
        "BTC", quantity=BASE.quantity, cost_basis_idr=BASE.cost_basis, prices=prices, now=NOW
    )
    recovery = by_name(scenarios(BASE))["recovery"]
    assert price_of(recovery) == valuation.break_even_idr


def test_every_scenario_states_its_costs_as_an_assumption_and_is_json() -> None:
    result = scenarios(BASE)
    for scenario in result.scenarios:
        assert scenario["source"]["costs"] == {**AJAIB_ASSUMED.as_dict(), "label": "asumsi"}
        json.dumps(scenario, allow_nan=False)


def test_the_sigma_level_wins_when_it_is_below_s2() -> None:
    severe = by_name(scenarios(replace(BASE, sigma_daily=0.025)))["severe"]
    with localcontext(prec=50):
        expected = (BASE.price * (D("-0.075")).exp()).quantize(D("1e-10"), rounding=ROUND_FLOOR)
    assert price_of(severe) == expected == D("1347083542.1490587994")


def test_without_verified_support_by_hand() -> None:
    result = scenarios(replace(BASE, s1=None, s2=None))
    assert result.verified_support is False
    s = by_name(result)
    assert s["normal"]["price_idr"] == "1430000000"  # P - ATR4
    assert s["bearish"]["price_idr"] == "1408000000"  # P - 2 x ATR4
    # P x e^-0,03 = 1.409.086.914,71 is above Bearish: clamped to it.
    assert s["severe"]["price_idr"] == "1408000000"
    assert s["severe"]["note"] == CLAMP_NOTE
    assert s["severe"]["source"]["clamped_to_bearish"] is True
    for name in ("normal", "bearish", "severe"):
        assert s[name]["source"]["label"] == NO_SUPPORT_LABEL
        assert s[name]["source"]["verified_support"] is False


def test_a_support_at_or_above_the_price_is_left_out() -> None:
    result = scenarios(replace(BASE, s1=D("1460000000")))
    s = by_name(result)
    assert result.verified_support is True  # S2 moves up
    assert s["normal"]["price_idr"] == "1430000000"  # max(1.380.000.000, P - ATR4)
    assert s["normal"]["source"]["basis"] == "atr_4h"
    assert s["normal"]["source"]["ignored_supports"] == [
        {"name": "s1", "price_idr": "1460000000", "reason": "at_or_above_price"}
    ]
    assert s["bearish"]["price_idr"] == "1374000000"  # 1.380.000.000 - 6.000.000
    assert s["severe"]["price_idr"] == "1374000000"  # sigma level 1.409.086.914,71, clamped
    both_above = scenarios(replace(BASE, s1=D("1452000000"), s2=D("1500000000")))
    assert both_above.verified_support is False


def test_severe_without_sigma() -> None:
    s = by_name(scenarios(replace(BASE, sigma_daily=None)))
    assert s["severe"]["price_idr"] == "1380000000"  # S2 alone
    unknown = by_name(scenarios(replace(BASE, sigma_daily=None, s2=None)))["severe"]
    assert unknown["price_idr"] is None
    assert (unknown["pct_from_price"], unknown["pnl_after_exit_idr"], unknown["distance_atr"]) == (
        None,
        None,
        None,
    )
    assert unknown["note"] == SEVERE_UNKNOWN_NOTE


def test_unknown_quantity_or_cost() -> None:
    result = scenarios(replace(BASE, quantity=None, depth_1pct_idr=D("1")))
    s = by_name(result)
    assert s["normal"]["price_idr"] == "1440000000"
    assert (s["normal"]["pnl_after_exit_idr"], s["normal"]["drawdown_pct"]) == (None, None)
    assert s["recovery"]["price_idr"] is None
    assert s["recovery"]["note"] == RECOVERY_UNKNOWN_NOTE
    assert result.slippage_warning is False  # Q x L unknown
    no_cost = by_name(scenarios(replace(BASE, cost_basis=None)))
    assert no_cost["normal"]["pnl_after_exit_idr"] is None
    assert no_cost["recovery"]["price_idr"] is None
    assert by_name(scenarios(replace(BASE, quantity=D("0"))))["recovery"]["price_idr"] is None


def test_a_position_above_twenty_percent_of_the_depth_warns_about_slippage() -> None:
    # 0,01 x 1.440.000.000 = 14.400.000 > 20% x 50.000.000
    result = scenarios(replace(BASE, depth_1pct_idr=D("50000000")))
    assert result.slippage_warning is True
    s = by_name(result)
    assert [
        s[name]["source"]["slippage_warning"] for name in ("normal", "bearish", "severe", "recovery")
    ] == [
        True,
        True,
        True,
        True,
    ]
    edge = scenarios(replace(BASE, depth_1pct_idr=D("75500000")))  # 20% = 15.100.000 > every Q x L
    assert edge.slippage_warning is False


def test_levels_never_fall_below_one_percent_of_the_price() -> None:
    tiny = ScenarioInputs(
        price=D("100"),
        atr_1h=D("5"),
        atr_4h=D("80"),
        sigma_daily=0.5,
        s1=None,
        s2=None,
        r1=None,
        quantity=D("1"),
        cost_basis=D("100"),
        portfolio_cost=D("100"),
        depth_1pct_idr=None,
        costs=AJAIB_ASSUMED,
    )
    s = by_name(scenarios(tiny))
    assert s["normal"]["price_idr"] == "20"
    assert s["bearish"]["price_idr"] == "1"  # P - 2 x ATR4 = -60, floored at 1% of P
    assert s["bearish"]["note"] == FLOOR_NOTE
    assert s["severe"]["price_idr"] == "1"  # 100 x e^-1,5 = 22,31, clamped to Bearish
    assert s["severe"]["note"] == CLAMP_NOTE


def test_level_metadata_and_resistance_below_the_price() -> None:
    info: dict[str, dict[str, Any]] = {
        "s1": {"touches": 3, "timeframe": "1h", "age_s": 120},
        "r1": {"touches": 2},
    }
    s = by_name(scenarios(replace(BASE, level_info=info)))
    assert s["normal"]["source"]["support"] == {"input": "s1", "touches": 3, "timeframe": "1h", "age_s": 120}
    assert s["severe"]["source"]["support"] is None
    assert s["recovery"]["source"]["resistance"] == {"input": "r1", "touches": 2}
    low_r1 = by_name(scenarios(replace(BASE, r1=D("1400000000"))))["recovery"]["source"]
    assert (low_r1["r1_idr"], low_r1["ignored_resistance"]) == (None, "1400000000")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("price", D("0")),
        ("atr_1h", D("-1")),
        ("atr_4h", D("NaN")),
        ("sigma_daily", -0.1),
        ("s1", D("0")),
        ("quantity", D("-1")),
        ("depth_1pct_idr", D("Infinity")),
    ],
)
def test_invalid_inputs_are_refused(field: str, value: Any) -> None:
    with pytest.raises(ValueError, match=field):
        replace(BASE, **{field: value})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("price", 1452000000.0),
        ("atr_4h", 22000000),
        ("s1", 1440000000.0),
        ("quantity", 0.01),
        ("cost_basis", 15000000.0),
        ("depth_1pct_idr", 2e9),
    ],
)
def test_money_inputs_must_be_decimal(field: str, value: Any) -> None:
    with pytest.raises(TypeError, match=field):
        replace(BASE, **{field: value})


def walk_idr(value: Any) -> list[tuple[str, Any]]:
    found: list[tuple[str, Any]] = []
    if isinstance(value, dict):
        for key, inner in value.items():
            if key.endswith("_idr"):
                found.append((key, inner))
            found += walk_idr(inner)
    elif isinstance(value, list):
        for inner in value:
            found += walk_idr(inner)
    return found


def test_money_in_the_scenarios_is_decimal_text() -> None:
    for scenario in scenarios(replace(BASE, s1=None)).scenarios + scenarios(BASE).scenarios:
        pairs = walk_idr(dict(scenario))
        assert {"price_idr", "pnl_after_exit_idr"} <= {key for key, _ in pairs}
        for key, value in pairs:
            assert value is None or isinstance(value, str), key
            if value is not None:
                assert D(value).is_finite(), key


def random_inputs(rng: random.Random) -> ScenarioInputs:
    price = D(repr(rng.uniform(1.0, 10.0))) * D(10) ** rng.randint(-6, 10)

    def maybe(low: float, high: float, missing: float = 0.25) -> Decimal | None:
        return None if rng.random() < missing else price * D(repr(rng.uniform(low, high)))

    quantity = None if rng.random() < 0.1 else D(repr(rng.uniform(0.0, 50.0))) * D(10) ** rng.randint(-8, 2)
    return ScenarioInputs(
        price=price,
        atr_1h=price * D(repr(rng.uniform(0.0, 0.3))),
        atr_4h=price * D(repr(rng.uniform(0.0, 0.8))),
        sigma_daily=None if rng.random() < 0.1 else rng.uniform(0.0, 0.5),
        s1=maybe(0.2, 1.1),  # sometimes above the price
        s2=maybe(0.05, 1.1),
        r1=maybe(0.9, 1.5),
        quantity=quantity,
        cost_basis=None if rng.random() < 0.1 else D(repr(rng.uniform(0.0, 1e9))).quantize(D("0.01")),
        portfolio_cost=None if rng.random() < 0.2 else D(repr(rng.uniform(0.0, 2e9))),
        depth_1pct_idr=None if rng.random() < 0.2 else D(repr(rng.uniform(0.0, 1e10))),
        costs=AJAIB_ASSUMED,
    )


def test_property_severe_bearish_normal_price_order_and_break_even() -> None:
    rng = random.Random(20261219)
    severe_seen = clamped = unverified = 0
    for _ in range(10_000):
        inp = random_inputs(rng)
        s = by_name(scenarios(inp))
        normal, bearish, severe = price_of(s["normal"]), price_of(s["bearish"]), price_of(s["severe"])
        assert normal is not None
        assert bearish is not None
        assert bearish <= normal <= inp.price
        with localcontext(prec=50):
            assert bearish >= (inp.price * D("0.01")).quantize(D("1e-10"), rounding=ROUND_FLOOR)
        if severe is None:  # only without sigma_d and without a second support below the price
            assert inp.sigma_daily is None
            assert sum(1 for level in (inp.s1, inp.s2) if level is not None and level < inp.price) < 2
        else:
            severe_seen += 1
            assert severe <= bearish
            clamped += s["severe"]["source"]["clamped_to_bearish"]
        unverified += not s["normal"]["source"]["verified_support"]
        recovery = price_of(s["recovery"])
        if inp.quantity is not None and inp.quantity > 0 and inp.cost_basis is not None:
            with localcontext(prec=50):
                assert recovery == (inp.cost_basis / (inp.quantity * EXIT)).quantize(D("1e-10"))
        else:
            assert recovery is None
    # The random inputs reach every branch.
    assert severe_seen > 9_000
    assert clamped > 500
    assert unverified > 500

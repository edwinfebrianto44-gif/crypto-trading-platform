"""Stress scenarios and the main-risk ranking (app/risk/stress.py) against hand calculations (SPEC §B.2)."""

from __future__ import annotations

import json
import math
from decimal import Decimal

import pytest

from app.portfolio.valuation import exit_factor
from app.risk.stress import (
    PRICE_SHOCKS_PCT,
    RISK_ORDER,
    THRESHOLDS,
    VOLATILITY_MULTIPLE,
    VOLUME_SLIPPAGE_MULTIPLE,
    Holding,
    RiskItem,
    ScenarioValue,
    extreme_risk,
    news_risk,
    news_shock,
    price_shock,
    rank_risks,
    sentiment_shock,
    slippage_stress,
    threshold_risk,
)
from app.ta.paper import AJAIB_ASSUMED

D = Decimal
CASH = D("250000")
# (1 - 0.10%) x (1 - 0.30% - 0.21%) = 0.999 x 0.9949
EXIT = D("0.9939051")
# Two-asset account: BTC Rp150.000 (beta 1), SOL Rp100.000 (beta 1.5), Rp250.000 cash.
HOLDINGS = (
    Holding("BTC", D("0.0001"), D("1500000000"), 1.0),
    Holding("SOL", D("0.05"), D("2000000"), 1.5),
)


def cents(value: Decimal) -> Decimal:
    return value.quantize(D("0.01"))


def test_the_exit_factor_is_the_valuation_one() -> None:
    assert exit_factor(AJAIB_ASSUMED) == EXIT


def test_minus_twenty_percent_through_beta_by_hand() -> None:
    result = price_shock(HOLDINGS, CASH, -20.0, AJAIB_ASSUMED)
    # BTC: 1.500.000.000 x 0,8 -> Rp120.000; SOL: m = 1,5 x -20% = -30% -> 1.400.000 -> Rp70.000
    assert result.code == "price_down_20"
    assert result.value_hold_idr == D("440000.00")
    # 250.000 + 190.000 x 0,9939051 = 438.841,969
    assert result.value_exit_idr == D("438841.97")
    assert result.assumption is False
    detail = result.detail
    assert detail["value_now_idr"] == "500000"
    # 250.000 + 250.000 x 0,9939051 = 498.476,275 -> 498.476,28 (half-even)
    assert detail["exit_now_idr"] == "498476.28"
    assert detail["change_exit_pct"] == pytest.approx(float((D("438841.97") / D("498476.28") - 1) * 100))
    assert detail["assets"]["SOL"] == {
        "beta": 1.5,
        "beta_label": None,
        "move_pct": -30.0,
        "price_idr": "1400000",
        "floored": False,
        "value_idr": "70000",
    }
    assert detail["costs"] == {**AJAIB_ASSUMED.as_dict(), "label": "asumsi"}
    assert detail["assumptions"] == []


@pytest.mark.parametrize(
    ("shock", "code", "hold", "exit_value"),
    [
        # BTC 1.050.000.000 -> 105.000; SOL m = -45% -> 1.100.000 -> 55.000; 250.000 + 160.000 x 0,9939051
        (-30.0, "price_down_30", "410000.00", "409024.82"),
        # BTC 135.000; SOL m = -15% -> 85.000; 250.000 + 220.000 x 0,9939051 = 468.659,122
        (-10.0, "price_down_10", "470000.00", "468659.12"),
        # BTC 165.000; SOL m = +15% -> 115.000; 250.000 + 280.000 x 0,9939051 = 528.293,428
        (10.0, "price_up_10", "530000.00", "528293.43"),
        # BTC 180.000; SOL m = +30% -> 130.000; 250.000 + 310.000 x 0,9939051 = 558.110,581
        (20.0, "price_up_20", "560000.00", "558110.58"),
    ],
)
def test_the_other_blueprint_price_shocks(shock: float, code: str, hold: str, exit_value: str) -> None:
    assert shock in PRICE_SHOCKS_PCT
    result = price_shock(HOLDINGS, CASH, shock, AJAIB_ASSUMED)
    assert (result.code, result.value_hold_idr, result.value_exit_idr) == (code, D(hold), D(exit_value))


def test_no_shock_gives_todays_values() -> None:
    result = price_shock(HOLDINGS, CASH, 0.0, AJAIB_ASSUMED)
    assert result.code == "price_flat"
    assert (result.value_hold_idr, result.value_exit_idr) == (D("500000.00"), D("498476.28"))
    assert result.detail["change_exit_pct"] == 0.0


def test_unknown_beta_counts_as_one_and_is_labelled_as_an_assumption() -> None:
    holdings = (HOLDINGS[0], Holding("SOL", D("0.05"), D("2000000"), None))
    result = price_shock(holdings, CASH, -20.0, AJAIB_ASSUMED)
    # SOL moves -20% like BTC: 1.600.000 -> Rp80.000
    assert result.value_hold_idr == D("450000.00")
    assert result.assumption is True
    assert result.detail["assets"]["SOL"]["beta"] == 1.0
    assert result.detail["assets"]["SOL"]["beta_label"] == "asumsi"
    assert result.detail["assumptions"] == [
        {"field": "beta", "asset": "SOL", "value": 1.0, "label": "asumsi"}
    ]
    # Without a move the beta is not used, so it is no assumption there.
    flat = price_shock(holdings, CASH, 0.0, AJAIB_ASSUMED)
    assert flat.assumption is False
    assert flat.detail["assets"]["SOL"]["beta_label"] is None


def test_a_shocked_price_never_falls_below_one_percent() -> None:
    holdings = (Holding("SOL", D("0.05"), D("2000000"), 3.0),)
    result = price_shock(holdings, D("0"), -50.0, AJAIB_ASSUMED)
    # m = 3 x -50% = -150% -> floor 1% of 2.000.000 = 20.000 -> 0,05 x 20.000 = Rp1.000
    assert result.detail["assets"]["SOL"]["floored"] is True
    assert result.detail["assets"]["SOL"]["price_idr"] == "20000"
    assert result.value_hold_idr == D("1000.00")
    assert result.value_exit_idr == cents(D("1000") * EXIT)


def test_an_account_without_value_has_no_relative_change() -> None:
    result = price_shock((), D("0"), -20.0, AJAIB_ASSUMED)
    assert (result.value_hold_idr, result.value_exit_idr) == (D("0.00"), D("0.00"))
    assert result.detail["change_exit_pct"] is None


def test_invalid_accounts_are_refused() -> None:
    with pytest.raises(ValueError, match="twice"):
        price_shock((HOLDINGS[0], HOLDINGS[0]), CASH, -20.0, AJAIB_ASSUMED)
    with pytest.raises(ValueError, match="cash"):
        price_shock(HOLDINGS, D("-1"), -20.0, AJAIB_ASSUMED)
    with pytest.raises(ValueError, match="finite"):
        price_shock(HOLDINGS, CASH, math.nan, AJAIB_ASSUMED)
    with pytest.raises(ValueError, match="price"):
        Holding("BTC", D("1"), D("0"), 1.0)
    with pytest.raises(ValueError, match="quantity"):
        Holding("BTC", D("-1"), D("1"), 1.0)
    with pytest.raises(ValueError, match="beta"):
        Holding("BTC", D("1"), D("1"), math.inf)


def test_volatility_x2_doubles_the_slippage_and_states_the_doubled_x2_stop() -> None:
    result = slippage_stress(
        HOLDINGS,
        CASH,
        multiple=VOLATILITY_MULTIPLE,
        costs=AJAIB_ASSUMED,
        code="volatility_x2",
        atr_4h_idr={"BTC": D("15000000")},
    )
    # (1 - 0,20%) x (1 - 0,51%) = 0,9929102; 250.000 + 250.000 x 0,9929102 = 498.227,55
    assert result.code == "volatility_x2"
    assert result.value_hold_idr == D("500000.00")
    assert result.value_exit_idr == D("498227.55")
    assert result.assumption is False
    assert result.detail["slippage_pct"] == pytest.approx(0.2)
    # X2 stop distance 3 x ATR14(4h), doubled: 6 x 15.000.000 = 90.000.000 = 6% of 1.500.000.000
    assert result.detail["x2_stop"] == {
        "BTC": {
            "atr_4h_idr": "15000000",
            "atr_multiple": 6.0,
            "distance_idr": "90000000",
            "distance_pct": 6.0,
        }
    }
    assert result.detail["change_exit_pct"] == pytest.approx(
        float((D("498227.55") / D("498476.28") - 1) * 100)
    )


def test_volume_minus_fifty_percent_doubles_the_slippage() -> None:
    result = slippage_stress(
        HOLDINGS, CASH, multiple=VOLUME_SLIPPAGE_MULTIPLE, costs=AJAIB_ASSUMED, code="volume_minus_50"
    )
    assert result.value_exit_idr == D("498227.55")
    assert "x2_stop" not in result.detail
    same = slippage_stress(HOLDINGS, CASH, multiple=1.0, costs=AJAIB_ASSUMED, code="base")
    assert same.value_exit_idr == price_shock(HOLDINGS, CASH, 0.0, AJAIB_ASSUMED).value_exit_idr
    with pytest.raises(ValueError, match="positive"):
        slippage_stress(HOLDINGS, CASH, multiple=0.0, costs=AJAIB_ASSUMED, code="x")
    with pytest.raises(ValueError, match="nothing after costs"):
        slippage_stress(HOLDINGS, CASH, multiple=1000.0, costs=AJAIB_ASSUMED, code="x")


def test_negative_news_below_ten_reactions_uses_minus_five_percent_labelled_as_assumption() -> None:
    result = news_shock(HOLDINGS, CASH, [-2.0] * 9, AJAIB_ASSUMED)
    # BTC -5% -> 142.500; SOL -7,5% -> 92.500; 250.000 + 235.000 x 0,9939051 = 483.567,6985
    assert result.code == "news_negative"
    assert (result.value_hold_idr, result.value_exit_idr) == (D("485000.00"), D("483567.70"))
    assert result.assumption is True
    assert result.detail["move_source"] == "fallback"
    assert result.detail["median_pct"] == -2.0
    assert result.detail["assumptions"] == [
        {"field": "shock_pct", "value": -5.0, "n": 9, "min_n": 10, "label": "asumsi"}
    ]
    assert news_shock(HOLDINGS, CASH, [], AJAIB_ASSUMED).detail["median_pct"] is None


def test_negative_news_with_ten_reactions_uses_their_median() -> None:
    reactions = [-8.0, -6.0, -5.0, -4.0, -3.5, -2.5, -2.0, -1.0, 0.5, 2.0]  # median (-3,5 - 2,5) / 2 = -3
    result = news_shock(HOLDINGS, CASH, reactions, AJAIB_ASSUMED)
    # BTC -3% -> 145.500; SOL -4,5% -> 95.500
    assert result.value_hold_idr == D("491000.00")
    assert result.assumption is False
    assert result.detail["move_source"] == "median"
    assert result.detail["shock_pct"] == -3.0
    positive = news_shock(HOLDINGS, CASH, [1.0] * 10, AJAIB_ASSUMED)
    assert positive.detail["shock_pct"] == 1.0  # used as measured
    with pytest.raises(ValueError, match="min_n"):
        news_shock(HOLDINGS, CASH, reactions, AJAIB_ASSUMED, min_n=0)


def test_extreme_fear_applies_the_median_btc_week_and_shows_the_tails() -> None:
    returns = [25.0, -20.0, 5.0, 10.0, -10.0, 15.0, 0.0, 30.0, 20.0, -5.0]
    result = sentiment_shock(HOLDINGS, CASH, returns, AJAIB_ASSUMED, tail="fear")
    assert result.code == "sentiment_fear"
    detail = result.detail
    # Sorted: -20 -10 -5 0 5 10 15 20 25 30 -> median 7,5; p10 -20 + 0,9 x 10 = -11; p90 25 + 0,1 x 5 = 25,5
    assert detail["median_pct"] == 7.5
    assert (detail["p10_pct"], detail["p90_pct"]) == (pytest.approx(-11.0), pytest.approx(25.5))
    # BTC +7,5% -> 161.250; SOL +11,25% -> 111.250
    assert result.value_hold_idr == D("522500.00")
    # p10: BTC -11% -> 133.500; SOL -16,5% -> 83.500
    assert detail["p10"]["value_hold_idr"] == "467000"
    assert detail["fear_greed_rule"] == "<= 10"
    assert result.assumption is False


def test_sentiment_with_few_days_is_labelled_and_without_days_is_an_unmeasured_assumption() -> None:
    few = sentiment_shock(HOLDINGS, CASH, [-4.0, 6.0], AJAIB_ASSUMED, tail="greed")
    assert few.code == "sentiment_greed"
    assert few.detail["fear_greed_rule"] == ">= 90"
    assert (few.assumption, few.detail["move_source"]) == (True, "median")
    assert few.detail["assumptions"] == [{"field": "sample", "n": 2, "min_n": 10, "label": "asumsi"}]
    # No day at all (history not loaded): SPEC returns a ScenarioValue, so today's values with the
    # 0% move labelled as an assumption and the source "no_data".
    empty = sentiment_shock(HOLDINGS, CASH, [], AJAIB_ASSUMED, tail="fear")
    assert empty.code == "sentiment_fear"
    assert (empty.value_hold_idr, empty.value_exit_idr) == (D("500000.00"), D("498476.28"))
    assert (empty.assumption, empty.detail["move_source"], empty.detail["n"]) == (True, "no_data", 0)
    assert (empty.detail["median_pct"], empty.detail["p10"], empty.detail["p90"]) == (None, None, None)
    assert empty.detail["assumptions"] == [
        {"field": "shock_pct", "value": 0.0, "n": 0, "min_n": 10, "label": "asumsi"}
    ]
    with pytest.raises(ValueError, match="tail"):
        sentiment_shock(HOLDINGS, CASH, [1.0], AJAIB_ASSUMED, tail="panic")  # type: ignore[arg-type]


def every_scenario() -> list[ScenarioValue]:
    holdings = (*HOLDINGS, Holding("XRP", D("10"), D("9000"), None))
    values = [price_shock(holdings, CASH, shock, AJAIB_ASSUMED) for shock in PRICE_SHOCKS_PCT]
    values.append(slippage_stress(holdings, CASH, multiple=2.0, costs=AJAIB_ASSUMED, code="volatility_x2"))
    values.append(news_shock(holdings, CASH, [], AJAIB_ASSUMED))
    values.append(sentiment_shock(holdings, CASH, [1.0, -3.0], AJAIB_ASSUMED, tail="fear"))
    values.append(sentiment_shock(holdings, CASH, [], AJAIB_ASSUMED, tail="greed"))
    return values


def test_every_assumption_is_labelled_and_the_detail_is_json() -> None:
    values = every_scenario()
    # XRP has no beta (every price move), news has fewer than 10 reactions, sentiment 2 days and 0 days;
    # only the slippage stress moves no price and rests on nothing but the labelled cost model.
    assert [value.assumption for value in values] == [True] * 5 + [False, True, True, True]
    for value in values:
        assert value.detail["costs"]["label"] == "asumsi"
        assert value.assumption == bool(value.detail["assumptions"])
        assert all(entry["label"] == "asumsi" for entry in value.detail["assumptions"])
        json.dumps(value.detail, allow_nan=False)


def test_money_is_decimal_and_floats_are_refused() -> None:
    for value in every_scenario():
        assert isinstance(value.value_hold_idr, Decimal)
        assert isinstance(value.value_exit_idr, Decimal)
        for key in ("value_now_idr", "exit_now_idr"):
            assert isinstance(value.detail[key], str)
            Decimal(value.detail[key])
        for asset in value.detail["assets"].values():
            assert isinstance(asset["price_idr"], str)
            assert isinstance(asset["value_idr"], str)
    with pytest.raises(TypeError, match="quantity"):
        Holding("BTC", 0.0001, D("1500000000"), 1.0)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="price_idr"):
        Holding("BTC", D("0.0001"), 1_500_000_000, 1.0)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="cash_idr"):
        price_shock(HOLDINGS, 250000.0, -20.0, AJAIB_ASSUMED)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="atr_4h_idr"):
        slippage_stress(
            HOLDINGS,
            CASH,
            multiple=2.0,
            costs=AJAIB_ASSUMED,
            code="volatility_x2",
            atr_4h_idr={"BTC": 22000000.0},  # type: ignore[dict-item]
        )


@pytest.mark.parametrize(
    ("code", "value", "level"),
    [
        ("scenario_loss", -15.0, "high"),
        ("scenario_loss", -14.99, "medium"),
        ("scenario_loss", -8.0, "medium"),
        ("scenario_loss", -7.99, "low"),
        ("drawdown_excess", 2.0, "high"),
        ("drawdown_excess", 1.0, "medium"),
        ("drawdown_excess", 0.99, "low"),
        ("drawdown_excess", -3.0, "low"),
        ("concentration", 0.4 * 100, "high"),  # 40.00000000000001
        ("concentration", 30.0, "medium"),
        ("concentration", 29.9, "low"),
        ("liquidity", 20.0, "high"),
        ("liquidity", 5.0, "medium"),
        ("liquidity", 4.9, "low"),
        ("volatility", 95.0, "high"),
        ("volatility", 90.0, "medium"),
        ("volatility", 89.9, "low"),
    ],
)
def test_v1_thresholds(code: str, value: float, level: str) -> None:
    item = threshold_risk(code, value, data={"asset": "SOL"})
    assert item is not None
    assert (item.code, item.level, item.value) == (code, level, value)
    assert item.data == {
        "asset": "SOL",
        "threshold_high": THRESHOLDS[code].high,
        "threshold_medium": THRESHOLDS[code].medium,
    }


def test_missing_values_are_no_candidates_and_unknown_codes_are_refused() -> None:
    assert threshold_risk("concentration", None) is None
    with pytest.raises(ValueError, match="no threshold rule"):
        threshold_risk("news_negative", 1.0)
    with pytest.raises(ValueError, match="finite"):
        threshold_risk("liquidity", math.nan)
    with pytest.raises(ValueError, match="level"):
        RiskItem("liquidity", "severe", 1.0, {})  # type: ignore[arg-type]


def test_scenario_loss_reads_the_minus_twenty_scenario() -> None:
    shocked = price_shock(HOLDINGS, CASH, -20.0, AJAIB_ASSUMED)
    item = threshold_risk("scenario_loss", shocked.detail["change_exit_pct"])
    assert item is not None
    assert item.level == "medium"  # -11,96% of the current liquidation value


def test_news_risk_levels() -> None:
    assert news_risk(None) is None
    quiet = news_risk([])
    assert quiet is not None
    assert (quiet.level, quiet.value) == ("low", 0.0)
    negative = news_risk(["NEGATIVE", "POSITIVE"])
    assert negative is not None
    assert (negative.level, negative.value) == ("medium", 1.0)
    very = news_risk(["VERY_NEGATIVE", "NEGATIVE", "NEUTRAL"], data={"assets": ["BTC"]})
    assert very is not None
    assert (very.level, very.value) == ("high", 2.0)
    assert very.data == {"assets": ["BTC"], "very_negative": 1, "negative": 1}


@pytest.mark.parametrize(
    ("fear_greed", "percentile", "level"),
    [
        (10, None, "high"),
        (11, None, "low"),
        (90, None, "high"),
        (89, 50.0, "low"),
        (None, 95.0, "high"),
        (50, 94.9, "low"),
        (50, 99.0, "high"),
    ],
)
def test_extreme_conditions(fear_greed: int | None, percentile: float | None, level: str) -> None:
    item = extreme_risk(fear_greed=fear_greed, atr_percentile=percentile)
    assert item is not None
    assert (item.code, item.level, item.value) == ("extreme_conditions", level, None)
    assert item.data["fear_greed"] == fear_greed
    assert item.data["atr_percentile_1d"] == percentile


def test_extreme_conditions_need_one_input() -> None:
    assert extreme_risk(fear_greed=None, atr_percentile=None) is None
    with pytest.raises(ValueError, match="0-100"):
        extreme_risk(fear_greed=101, atr_percentile=None)


def item(code: str, level: str) -> RiskItem:
    return RiskItem(code, level, 1.0, {})  # type: ignore[arg-type]


def test_rank_risks_by_level_then_the_fixed_order() -> None:
    items = [
        item("scenario_loss", "high"),
        item("volatility", "medium"),
        item("concentration", "low"),
        item("news_negative", "medium"),
        item("drawdown_excess", "high"),
        item("extreme_conditions", "low"),
        item("liquidity", "medium"),
    ]
    assert [(i.code, i.level) for i in rank_risks(items)] == [
        ("drawdown_excess", "high"),
        ("scenario_loss", "high"),
        ("news_negative", "medium"),
    ]
    assert [i.code for i in rank_risks(items, limit=7)] == [
        "drawdown_excess",
        "scenario_loss",
        "news_negative",
        "liquidity",
        "volatility",
        "extreme_conditions",
        "concentration",
    ]
    assert rank_risks(items, limit=0) == []
    with pytest.raises(ValueError, match="limit"):
        rank_risks(items, limit=-1)


def test_all_low_risks_follow_the_fixed_order_and_unknown_codes_come_last() -> None:
    items = [item("other", "low"), *(item(code, "low") for code in reversed(RISK_ORDER))]
    assert [i.code for i in rank_risks(items, limit=8)] == [*RISK_ORDER, "other"]
    assert [i.code for i in rank_risks([item("other", "high"), item("volatility", "high")])] == [
        "volatility",
        "other",
    ]

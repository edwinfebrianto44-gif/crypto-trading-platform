"""S7 observations (app.paper.observations): scenario values of a hand-computed two-asset account, the
ranking of the three main risks, and the market-alert quality and duplicate rules on synthetic data."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

import pytest

from app.paper import observations as obs
from app.risk import stress
from app.risk.stress import Holding

# Cash 1,000,000; BTC 2 x 1,000,000 (beta 1); ETH 10 x 100,000 (beta 1.5). Costs ajaib_assumed_v1:
# exit factor (1 - 0.001)(1 - 0.003 - 0.0021) = 0.9939051.
CASH = Decimal("1000000")
HOLDINGS = [
    Holding("BTC", Decimal("2"), Decimal("1000000"), 1.0),
    Holding("ETH", Decimal("10"), Decimal("100000"), 1.5),
]
EXIT = Decimal("0.9939051")


def by_code(values: list[stress.ScenarioValue]) -> dict[str, stress.ScenarioValue]:
    return {value.code: value for value in values}


def test_the_scenarios_of_a_two_asset_account_match_the_hand_computed_values() -> None:
    values = by_code(obs.scenario_values(HOLDINGS, CASH))
    assert list(values) == [
        "price_down_10",
        "price_down_20",
        "price_down_30",
        "price_up_10",
        "price_up_20",
        "volatility_x2",
        "volume_minus_50",
        "news_negative",
        "sentiment_fear",
        "sentiment_greed",
    ]
    # -20%: BTC 800,000 x 2 = 1,600,000; ETH moves 1.5 x -20% = -30%: 70,000 x 10 = 700,000.
    down = values["price_down_20"]
    assert down.value_hold_idr == Decimal("3300000.00")
    assert down.value_exit_idr == (CASH + Decimal("2300000") * EXIT).quantize(Decimal("0.01"))
    assert down.value_exit_idr == Decimal("3285981.73")
    # -30%: BTC 700,000 x 2; ETH -45%: 55,000 x 10.
    assert values["price_down_30"].value_hold_idr == Decimal("2950000.00")
    # +20%: BTC 1,200,000 x 2; ETH +30%: 130,000 x 10.
    assert values["price_up_20"].value_hold_idr == Decimal("4700000.00")
    # Volatility x2: prices unchanged, slippage 0.2%: exit factor 0.998 x 0.9949 = 0.9929102.
    assert values["volatility_x2"].value_exit_idr == Decimal("3978730.60")
    assert values["volatility_x2"].value_hold_idr == Decimal("4000000.00")
    # Negative news without 10 measured reactions: -5% labelled "asumsi" (ETH -7.5%).
    news = values["news_negative"]
    assert news.value_hold_idr == Decimal("3825000.00")
    assert news.assumption is True
    # No Fear & Greed history: today's values, labelled.
    assert values["sentiment_fear"].value_hold_idr == Decimal("4000000.00")
    assert values["sentiment_fear"].assumption is True


def test_the_report_scenario_is_the_minus_20_shock_with_the_current_liquidation_value() -> None:
    values = obs.scenario_values(HOLDINGS, CASH)
    assert obs.report_scenario(values) == {
        "shock_pct": -20.0,
        "value_exit_idr": "3285981.73",
        "value_hold_idr": "3300000.00",
        "liquidation_now_idr": "3981715.30",
        "assumption": False,
    }
    main = obs.main_scenario(values)
    assert main is not None
    change = (Decimal("3285981.73") / Decimal("3981715.30") - 1) * 100
    assert main.detail["change_exit_pct"] == pytest.approx(float(change), abs=1e-6)
    assert obs.report_scenario([]) is None


def test_a_missing_beta_counts_as_one_and_is_labelled() -> None:
    holdings = [Holding("SOL", Decimal("10"), Decimal("100000"), None)]
    main = obs.main_scenario(obs.scenario_values(holdings, Decimal("0")))
    assert main is not None
    assert main.value_hold_idr == Decimal("800000.00")
    assert main.assumption is True
    scenario = obs.report_scenario([main])
    assert scenario is not None
    assert scenario["assumption"] is True


def test_measured_news_reactions_and_fear_days_replace_the_assumptions() -> None:
    values = by_code(
        obs.scenario_values(
            HOLDINGS,
            CASH,
            news_reactions=[-2.0] * 10,
            fear_returns=[10.0] * 12,
        )
    )
    # -2% median: BTC 980,000 x 2; ETH -3%: 97,000 x 10.
    assert values["news_negative"].value_hold_idr == Decimal("3930000.00")
    assert values["news_negative"].assumption is False
    # +10% median BTC 7-day return after extreme fear: BTC 1,100,000 x 2; ETH +15%: 115,000 x 10.
    assert values["sentiment_fear"].value_hold_idr == Decimal("4350000.00")
    assert values["sentiment_fear"].assumption is False


def test_the_three_main_risks_are_ranked_by_level_then_the_fixed_order() -> None:
    candidates = obs.risk_candidates(
        scenario_change_pct=-17.47,  # high
        drawdown_excess_pp=1.5,  # medium
        concentration_pct=("BTC", 41.2),  # high
        liquidity_pct=("ETH", 3.0),  # low
        volatility_percentile=("BTC", 92.0),  # medium
        news_impacts=["NEGATIVE", "NEUTRAL"],  # medium
        fear_greed=50,
        atr_percentile=80.0,  # extreme: low
    )
    levels = {item.code: item.level for item in candidates}
    assert levels == {
        "extreme_conditions": "low",
        "news_negative": "medium",
        "drawdown_excess": "medium",
        "liquidity": "low",
        "concentration": "high",
        "volatility": "medium",
        "scenario_loss": "high",
    }
    ranked = stress.rank_risks(candidates)
    assert [item.code for item in ranked] == ["concentration", "scenario_loss", "news_negative"]
    items = [obs.item_json(item) for item in ranked]
    assert items[0]["unit"] == "pct"
    assert items[0]["asset"] == "BTC"
    assert items[0]["value"] == 41.2
    assert "asset" not in items[0]["detail"]
    assert items[1]["unit"] == "pct"
    assert items[1]["asset"] is None
    assert items[2] == {
        "code": "news_negative",
        "level": "medium",
        "value": 1.0,
        "unit": "count",
        "asset": None,
        "detail": {"very_negative": 0, "negative": 1},
    }


def test_extreme_fear_comes_first_and_unknown_inputs_give_no_candidate() -> None:
    candidates = obs.risk_candidates(
        scenario_change_pct=-20.0,
        drawdown_excess_pp=None,
        concentration_pct=None,
        liquidity_pct=None,
        volatility_percentile=None,
        news_impacts=None,  # news module down: unknown, not "no news"
        fear_greed=9,
        atr_percentile=None,
    )
    assert [item.code for item in candidates] == ["extreme_conditions", "scenario_loss"]
    ranked = stress.rank_risks(candidates)
    assert [(i.code, i.level) for i in ranked] == [("extreme_conditions", "high"), ("scenario_loss", "high")]
    assert obs.item_json(ranked[0])["unit"] is None


def test_the_boundaries_of_the_thresholds_count_as_reached() -> None:
    candidates = obs.risk_candidates(
        scenario_change_pct=-8.0,
        drawdown_excess_pp=2.0,
        concentration_pct=("BTC", 30.0),
        liquidity_pct=("BTC", 20.0),
        volatility_percentile=("BTC", 89.9),
        news_impacts=["VERY_NEGATIVE"],
        fear_greed=90,
        atr_percentile=None,
    )
    assert {i.code: i.level for i in candidates} == {
        "extreme_conditions": "high",
        "news_negative": "high",
        "drawdown_excess": "high",
        "liquidity": "high",
        "concentration": "medium",
        "volatility": "low",
        "scenario_loss": "medium",
    }


def test_largest_picks_the_highest_known_value() -> None:
    assert obs.largest({"ETH": 3.0, "BTC": 3.0, "SOL": None}) == ("BTC", 3.0)
    assert obs.largest({"SOL": None}) is None


def test_an_alert_is_correct_when_a_later_close_moves_one_atr_in_its_direction() -> None:
    assert obs.alert_correct("up", 100.0, 2.0, [99.0, 102.0])
    assert not obs.alert_correct("up", 100.0, 2.0, [101.9, 95.0])
    assert obs.alert_correct("down", 100.0, 2.0, [101.0, 98.0])
    assert not obs.alert_correct("down", 100.0, 2.0, [98.5, 104.0])
    assert not obs.alert_correct("up", 100.0, 2.0, [])


def test_the_wilson_interval_and_the_groups() -> None:
    bounds = obs.wilson(8, 10)
    assert bounds is not None
    assert bounds[0] == pytest.approx(0.4902, abs=1e-4)
    assert bounds[1] == pytest.approx(0.9433, abs=1e-4)
    assert obs.wilson(0, 0) is None
    outcomes = [
        *[obs.AlertOutcome("price_movement", "HIGH", "SENT", True) for _ in range(8)],
        *[obs.AlertOutcome("price_movement", "HIGH", "SENT", False) for _ in range(2)],
        obs.AlertOutcome("price_movement", "HIGH", "SENT", None),
        obs.AlertOutcome("volume_anomaly", "MODERATE", "SHADOW", None),
    ]
    groups = obs.quality_groups(outcomes, days=1.0)
    assert groups == [
        {
            "kind": "price_movement",
            "severity": "HIGH",
            "status": "SENT",
            "n": 10,
            "correct": 8,
            "precision_pct": 80.0,
            "wilson_lo_pct": 49.02,
            "wilson_hi_pct": 94.33,
            "per_day": 11.0,
            "unevaluated": 1,
        },
        {
            "kind": "volume_anomaly",
            "severity": "MODERATE",
            "status": "SHADOW",
            "n": 0,
            "correct": 0,
            "precision_pct": None,
            "wilson_lo_pct": None,
            "wilson_hi_pct": None,
            "per_day": 1.0,
            "unevaluated": 1,
        },
    ]


def span(asset: str, direction: str, start_h: float, hours: float, decided_h: float) -> obs.AlertSpan:
    base = datetime(2026, 12, 20, tzinfo=UTC)
    return obs.AlertSpan(
        asset,
        direction,
        base + timedelta(hours=start_h),
        base + timedelta(hours=start_h + hours),
        base + timedelta(hours=decided_h),
    )


def test_duplicates_overlap_or_start_within_two_hours_of_an_earlier_sent_alert() -> None:
    spans = [
        span("BTC", "up", 10, 1, 11),  # first
        span("BTC", "up", 13, 1, 14),  # starts 2 h after the first ends: duplicate
        span("BTC", "up", 8, 4, 14.5),  # 08:00-12:00 overlaps the first: duplicate
        span("BTC", "down", 10, 1, 11.5),  # other direction
        span("ETH", "up", 10, 1, 11.2),  # other asset
        span("BTC", "up", 16.5, 1, 17.5),  # 2.5 h after the 13:00-14:00 alert ends
    ]
    assert obs.count_duplicates(spans) == 2
    # Only alerts decided after ``since`` count; earlier ones still make later ones duplicates.
    since = datetime(2026, 12, 20, 14, 0, tzinfo=UTC)
    assert obs.count_duplicates(spans, since=since) == 1


def test_the_observation_moment_and_the_run_day() -> None:
    as_of = obs.as_of_for(date(2026, 12, 21), time(6, 45))
    assert as_of == datetime(2026, 12, 20, 23, 45, tzinfo=UTC)
    t0 = datetime(2026, 12, 19, tzinfo=UTC)
    assert obs.run_day(t0, t0 + timedelta(hours=23, minutes=45)) == 1
    assert obs.run_day(t0, t0 + timedelta(days=7, hours=23, minutes=45)) == 8
    assert 8 in obs.ALERT_QUALITY_DAYS
    assert 14 in obs.ALERT_QUALITY_DAYS
    assert 15 not in obs.ALERT_QUALITY_DAYS


def test_aligned_returns_use_common_days_only() -> None:
    days = [datetime(2026, 12, d, tzinfo=UTC) for d in range(1, 6)]
    a = {d: 100.0 * (1.01**i) for i, d in enumerate(days)}
    b = {d: 50.0 for d in days[1:]}
    ra, rb = obs.aligned_returns(a, b, 30)
    assert len(ra) == len(rb) == 3
    assert ra[0] == pytest.approx(0.00995033, abs=1e-8)
    assert obs.aligned_returns(a, {}, 30) == ([], [])

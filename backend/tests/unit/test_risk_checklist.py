"""The 10 questions of risk_rules v1 (app/risk/checklist.py): yes, no and unknown each, on synthetic data."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace

import pytest

from app.risk.checklist import QUESTIONS, RULES_VERSION, CheckAnswer, RiskInputs, answer_all, answer_counts
from app.risk.levels import RiskLevel, level_from_answers

H1 = 250  # closed 1h candles
H4 = 160  # closed 4h candles
# A calm, slowly rising market: every question answers "no".
BASE = RiskInputs(
    close_1h=[1000.0 + i for i in range(H1)],  # last close 1249, previous 1248
    volume_1h=[100.0] * H1,
    taker_buy_quote_1h=[60.0] * H1,  # taker-sell share 40%
    quote_volume_1h=[100.0] * H1,
    atr_1h=20.0,
    ewma_z_1h=0.5,
    close_4h=[1000.0 + 2 * i for i in range(H4)],  # last 1318
    ema20_4h=[980.0 + 2 * i for i in range(H4)],  # last 1298, rising
    ema50_4h=[950.0 + 2 * i for i in range(H4)],  # last 1268
    support=1100.0,
    bearish_level=1000.0,
    ret_24h=0.01,
    btc_ret_24h=0.005,
    universe_ret_24h=[0.01, 0.0, -0.01, 0.02],
    is_btc=False,
    fear_greed=50,
    fear_greed_prev=45,
    news_bad_24h=False,
    spread_now=1.0,
    spread_median_7d=1.0,
    depth_now=100.0,
    depth_median_7d=100.0,
    unrealized_pct=2.0,
    position_cost_share=0.1,
    quantity_known=True,
    price=1249.0,
)


def answer(number: int, inp: RiskInputs) -> CheckAnswer:
    result = answer_all(inp)[number - 1]
    assert (result.number, result.code) == (number, QUESTIONS[number - 1])
    return result


def last_closes(*closes: float, base: RiskInputs = BASE) -> RiskInputs:
    series = list(base.close_1h)
    series[len(series) - len(closes) :] = closes
    return replace(base, close_1h=series)


def last_values[T](series: Sequence[T], *values: T) -> list[T]:
    out = list(series)
    out[len(out) - len(values) :] = values
    return out


def short_history(candles: int) -> RiskInputs:
    return replace(
        BASE,
        close_1h=BASE.close_1h[-candles:],
        volume_1h=BASE.volume_1h[-candles:],
        taker_buy_quote_1h=BASE.taker_buy_quote_1h[-candles:],
        quote_volume_1h=BASE.quote_volume_1h[-candles:],
    )


def test_a_calm_market_answers_no_to_every_question() -> None:
    answers = answer_all(BASE)
    assert [(a.number, a.code, a.answer) for a in answers] == [
        (number, code, "no") for number, code in enumerate(QUESTIONS, start=1)
    ]
    assert answer_counts(answers) == {"yes": 0, "no": 10, "unknown": 0}
    assert RULES_VERSION == 1
    for result in answers:
        json.dumps(result.evidence, allow_nan=False)


def test_1_candle_close_drop() -> None:
    # 1.236 < 1.248 - 0,5 x 20 = 1.238
    drop = answer(1, last_closes(1248.0, 1236.0))
    assert drop.answer == "yes"
    assert drop.evidence["close_idr"] == "1236"
    assert drop.evidence["drop_atr"] == pytest.approx(0.6)
    assert answer(1, last_closes(1248.0, 1238.0)).answer == "no"  # exactly 0,5 ATR is not below
    assert answer(1, BASE).answer == "no"
    assert answer(1, short_history(1)).answer == "unknown"
    assert answer(1, replace(BASE, atr_1h=None)).answer == "unknown"


def test_2_support_break() -> None:
    # 1.249 < 1.260 - 0,25 x 20 = 1.255
    broken = answer(2, replace(BASE, support=1260.0))
    assert broken.answer == "yes"
    assert broken.evidence["support_idr"] == "1260"
    assert broken.evidence["below_support_atr"] == pytest.approx(0.55)
    assert answer(2, replace(BASE, support=1252.0)).answer == "no"  # below, but less than 0,25 ATR
    assert answer(2, BASE).answer == "no"
    assert answer(2, replace(BASE, support=None)).answer == "unknown"


def test_3_beyond_noise() -> None:
    # Highest close of the last 4 h 1.300, now 1.255: 45 >= 2 x 20
    fall = answer(3, last_closes(1300.0, 1290.0, 1280.0, 1270.0, 1255.0))
    assert fall.answer == "yes"
    assert fall.evidence["move_atr"] == pytest.approx(2.25)
    assert answer(3, last_closes(1300.0, 1290.0, 1280.0, 1270.0, 1261.0)).answer == "no"  # 1,95 ATR
    assert answer(3, replace(BASE, ewma_z_1h=-3.0)).answer == "yes"
    assert answer(3, replace(BASE, ewma_z_1h=-2.9)).answer == "no"
    assert answer(3, BASE).answer == "no"
    short = short_history(150)  # 149 returns: no EWMA z yet
    assert answer(3, replace(short, ewma_z_1h=-5.0)).answer == "unknown"
    # A fall of 57 = 2,85 ATR (1.247 -> 1.190) is evidence even before the z is available.
    assert answer(3, last_closes(1240.0, 1190.0, base=short)).answer == "yes"


def test_3_a_missing_z_with_enough_history_counts_as_not_met() -> None:
    assert answer(3, replace(BASE, ewma_z_1h=None)).answer == "no"


def test_4_selling_pressure() -> None:
    heavy_selling = replace(
        BASE,
        volume_1h=last_values(BASE.volume_1h, 160.0),
        taker_buy_quote_1h=last_values(BASE.taker_buy_quote_1h, 40.0),
    )
    result = answer(4, heavy_selling)
    assert result.answer == "yes"
    assert result.evidence["volume_ratio"] == pytest.approx(1.6)
    assert result.evidence["taker_sell_share"] == pytest.approx(0.6)
    # The limits are inclusive: 1,5 x the median and a 55% taker-sell share.
    edge = replace(
        BASE,
        volume_1h=last_values(BASE.volume_1h, 150.0),
        taker_buy_quote_1h=last_values(BASE.taker_buy_quote_1h, 45.0),
    )
    assert answer(4, edge).answer == "yes"
    buyers = replace(heavy_selling, taker_buy_quote_1h=last_values(BASE.taker_buy_quote_1h, 70.0))
    assert answer(4, buyers).answer == "no"
    assert answer(4, BASE).answer == "no"
    no_taker = replace(BASE, taker_buy_quote_1h=last_values(BASE.taker_buy_quote_1h, None))
    assert answer(4, no_taker).answer == "unknown"
    assert (
        answer(4, replace(BASE, quote_volume_1h=last_values(BASE.quote_volume_1h, None))).answer == "unknown"
    )


def test_5_higher_timeframe_weak() -> None:
    below_ema50 = replace(BASE, ema50_4h=last_values(BASE.ema50_4h, 1330.0))
    assert answer(5, below_ema50).answer == "yes"
    falling_cross = replace(BASE, ema20_4h=last_values(BASE.ema20_4h, 1296.0, 1260.0))
    result = answer(5, falling_cross)
    assert result.answer == "yes"
    assert result.evidence["ema20_falling"] is True
    rising_cross = replace(BASE, ema20_4h=last_values(BASE.ema20_4h, 1250.0, 1265.0))
    assert answer(5, rising_cross).answer == "no"
    assert answer(5, BASE).answer == "no"
    short = replace(
        BASE, close_4h=BASE.close_4h[-149:], ema20_4h=BASE.ema20_4h[-149:], ema50_4h=BASE.ema50_4h[-149:]
    )
    assert answer(5, replace(short, ema50_4h=last_values(short.ema50_4h, 2000.0))).answer == "unknown"


def test_6_weaker_than_market() -> None:
    weaker = answer(6, replace(BASE, ret_24h=-0.03, btc_ret_24h=-0.005))
    assert weaker.answer == "yes"
    assert weaker.evidence["difference_pp"] == pytest.approx(-2.5)
    assert answer(6, replace(BASE, ret_24h=-0.03, btc_ret_24h=-0.01)).answer == "yes"  # exactly -2 pp
    assert answer(6, replace(BASE, ret_24h=-0.03, btc_ret_24h=-0.015)).answer == "no"
    assert answer(6, BASE).answer == "no"
    btc = replace(BASE, is_btc=True, ret_24h=-0.05, universe_ret_24h=[0.0, -0.01, -0.02])
    result = answer(6, btc)
    assert result.answer == "yes"
    assert result.evidence["benchmark"] == "universe_median"
    assert answer(6, replace(BASE, ret_24h=None)).answer == "unknown"
    assert answer(6, replace(btc, universe_ret_24h=[])).answer == "unknown"


def test_7_risk_off() -> None:
    assert answer(7, replace(BASE, btc_ret_24h=-0.03)).answer == "yes"
    broad = replace(BASE, universe_ret_24h=[-0.03] * 7 + [0.0] * 3)
    result = answer(7, broad)
    assert result.answer == "yes"
    assert result.evidence["universe_down_share"] == pytest.approx(0.7)
    assert answer(7, replace(BASE, universe_ret_24h=[-0.02] * 10)).answer == "no"  # -2% is not "more than 2%"
    assert answer(7, replace(BASE, fear_greed=20, fear_greed_prev=30)).answer == "yes"
    assert answer(7, replace(BASE, fear_greed=20, fear_greed_prev=15)).answer == "no"  # fear, but rising
    assert answer(7, replace(BASE, fear_greed=20, fear_greed_prev=None)).answer == "no"
    assert answer(7, BASE).answer == "no"
    nothing = replace(BASE, btc_ret_24h=None, universe_ret_24h=[], fear_greed=None, fear_greed_prev=None)
    assert answer(7, nothing).answer == "unknown"
    assert answer(7, replace(nothing, btc_ret_24h=-0.01)).answer == "no"  # one input is enough to answer


def test_8_verified_bad_news() -> None:
    assert answer(8, replace(BASE, news_bad_24h=True)).answer == "yes"
    assert answer(8, BASE).answer == "no"
    assert answer(8, replace(BASE, news_bad_24h=None)).answer == "unknown"


def test_9_liquidity_worse() -> None:
    wide = answer(9, replace(BASE, spread_now=2.0))
    assert wide.answer == "yes"
    assert wide.evidence["spread_ratio"] == 2.0
    thin = answer(9, replace(BASE, depth_now=50.0))
    assert thin.answer == "yes"
    assert thin.evidence["depth_ratio"] == 0.5
    assert answer(9, replace(BASE, spread_now=1.9, depth_now=51.0)).answer == "no"
    assert answer(9, replace(BASE, depth_now=None)).answer == "no"
    assert answer(9, replace(BASE, spread_now=None, depth_now=None)).answer == "unknown"
    no_history = replace(BASE, spread_median_7d=None, depth_median_7d=None)
    assert answer(9, no_history).answer == "unknown"


def test_10_position_impact() -> None:
    assert answer(10, replace(BASE, unrealized_pct=-5.0)).answer == "yes"
    large = answer(10, replace(BASE, unrealized_pct=-3.0, position_cost_share=0.3))
    assert large.answer == "yes"
    assert large.evidence["portfolio_share_pct"] == pytest.approx(30.0)
    assert answer(10, replace(BASE, unrealized_pct=-2.9, position_cost_share=0.5)).answer == "no"
    # 1.249 <= 1.230 + 1 x 20
    near = answer(10, replace(BASE, bearish_level=1230.0))
    assert near.answer == "yes"
    assert near.evidence["bearish_distance_atr"] == pytest.approx(0.95)
    unknown_quantity = replace(BASE, quantity_known=False, unrealized_pct=None)
    assert answer(10, unknown_quantity).answer == "unknown"
    assert answer(10, replace(unknown_quantity, bearish_level=1230.0)).answer == "yes"
    assert answer(10, BASE).answer == "no"


def test_a_market_falling_hard_answers_yes_nine_times() -> None:
    crash = replace(
        last_closes(1300.0, 1290.0, 1280.0, 1270.0, 1150.0),
        volume_1h=last_values(BASE.volume_1h, 400.0),
        taker_buy_quote_1h=last_values(BASE.taker_buy_quote_1h, 20.0),
        ema50_4h=last_values(BASE.ema50_4h, 1330.0),
        support=1200.0,
        ret_24h=-0.12,
        btc_ret_24h=-0.06,
        fear_greed=15,
        fear_greed_prev=30,
        news_bad_24h=None,
        spread_now=3.0,
        unrealized_pct=-9.0,
        price=1150.0,
    )
    counts = answer_counts(answer_all(crash))
    assert counts == {"yes": 9, "no": 0, "unknown": 1}


def test_evidence_follows_the_unit_conventions() -> None:
    support_break = replace(BASE, support=1260.0, ret_24h=-0.03, unrealized_pct=-6.0)
    for result in answer_all(support_break):
        for key, value in result.evidence.items():
            if key.endswith("_idr"):
                assert value is None or isinstance(value, str), key  # decimal string
            if key.endswith("_pct") or key.endswith("_pp"):
                assert value is None or isinstance(value, float), key  # percent / percentage points
    evidence = answer(6, support_break).evidence
    assert (evidence["ret_24h_pct"], evidence["benchmark_ret_24h_pct"]) == (-3.0, 0.5)


def test_missing_data_gives_unknown_answers_and_four_of_them_insufficient() -> None:
    # Gaps of a held asset: no verified support (2), NULL taker fields (4), news service down (8) and no
    # book snapshots (9).
    gaps = replace(
        BASE,
        support=None,
        taker_buy_quote_1h=[None] * H1,
        quote_volume_1h=[None] * H1,
        news_bad_24h=None,
        spread_now=None,
        depth_now=None,
    )
    answers = answer_all(gaps)
    assert [a.number for a in answers if a.answer == "unknown"] == [2, 4, 8, 9]
    assert level_from_answers(answers) is RiskLevel.INSUFFICIENT
    three = answer_all(replace(gaps, news_bad_24h=False))  # three gaps: the yes count decides
    assert answer_counts(three) == {"yes": 0, "no": 7, "unknown": 3}
    assert level_from_answers(three) is RiskLevel.NORMAL
    # A young listing: 170 1h candles pass the data gate, but question 3 has fewer than 200 returns,
    # question 5 fewer than 150 4h candles, the quantity is unknown (10) and the news service is down (8).
    young = replace(
        short_history(170),
        close_4h=BASE.close_4h[-40:],
        ema20_4h=BASE.ema20_4h[-40:],
        ema50_4h=BASE.ema50_4h[-40:],
        quantity_known=False,
        bearish_level=None,
        news_bad_24h=None,
    )
    young_answers = answer_all(young)
    assert [a.number for a in young_answers if a.answer == "unknown"] == [3, 5, 8, 10]
    assert level_from_answers(young_answers) is RiskLevel.INSUFFICIENT


def test_inputs_must_be_aligned_and_priced() -> None:
    with pytest.raises(ValueError, match="1h series"):
        replace(BASE, volume_1h=[1.0])
    with pytest.raises(ValueError, match="4h EMA"):
        replace(BASE, ema20_4h=[1.0])
    with pytest.raises(ValueError, match="price"):
        replace(BASE, price=0.0)

"""Paper-trading metrics (app/paper/metrics.py) against empyrical-reloaded 0.7.3 and hand calculations.

The reference values come from tests/unit/data/metrics_reference.json, written once by
make_metrics_reference.py in a throwaway environment; empyrical-reloaded and numpy are not test dependencies.
"""

from __future__ import annotations

import inspect
import json
import math
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

import pytest

from app.paper.metrics import (
    Drawdown,
    FillRecord,
    daily_returns,
    daily_values,
    exit_vs_hold,
    max_drawdown,
    missing_days,
    round_trips,
    sharpe,
    sharpe_interval,
    simple_returns,
    trade_stats,
    whipsaws,
)
from app.research.stats import Z95, wilson

REFERENCE: dict[str, Any] = json.loads(
    (Path(__file__).parent / "data" / "metrics_reference.json").read_text(encoding="utf-8")
)
SERIES: dict[str, dict[str, Any]] = {entry["name"]: entry for entry in REFERENCE["series"]}
NAMES = ["d30", "d60", "d365"]
AGREEMENT = 1e-12
WIB = timezone(timedelta(hours=7))
T0 = datetime(2026, 12, 19, tzinfo=UTC)  # 07:00 WIB, the earliest start in BLUEPRINT.md §15
CENT = Decimal("0.01")
QUANTUM_QTY = Decimal("1e-18")
# ajaib_assumed_v1 (BLUEPRINT.md §5): buy at price x 1.001 x 1.003, sell at price x 0.999 x 0.9949.
BUY_FACTOR = Decimal("1.001") * Decimal("1.003")
SELL_FACTOR = Decimal("0.999") * (1 - Decimal("0.003") - Decimal("0.0021"))


def anchored_curve(returns: Sequence[float]) -> list[Decimal]:
    """The curve behind empyrical's max_drawdown: 100, then 100 x (1 + r_1) x ... x (1 + r_i)."""
    curve = [Decimal(REFERENCE["drawdown_anchor"])]
    with localcontext(prec=50):
        for r in returns:
            curve.append(curve[-1] * (1 + Decimal(r)))
    return curve


def at(hours: float) -> datetime:
    return T0 + timedelta(hours=hours)


def fill(
    asset: str, side: str, hours: float, quantity: str, cash: str, risk: str | None = None
) -> FillRecord:
    risk_idr = None if risk is None else Decimal(risk)
    return FillRecord(asset, side, at(hours), Decimal(quantity), Decimal(cash), risk_idr)


def buy_at(asset: str, hours: float, cash: Decimal, price: Decimal) -> FillRecord:
    return FillRecord(asset, "buy", at(hours), (cash / (price * BUY_FACTOR)).quantize(QUANTUM_QTY), cash)


def sell_at(asset: str, hours: float, quantity: Decimal, price: Decimal) -> FillRecord:
    return FillRecord(asset, "sell", at(hours), quantity, (quantity * price * SELL_FACTOR).quantize(CENT))


def hourly(start: datetime, hours: int, skip: Sequence[int] = ()) -> list[tuple[datetime, Decimal]]:
    """Hourly marks from ``start`` for ``hours`` hours (both ends included) worth 500,000 + 100 per hour."""
    return [
        (start + timedelta(hours=h), Decimal(500_000 + 100 * h)) for h in range(hours + 1) if h not in skip
    ]


# Reference values (empyrical-reloaded 0.7.3) -------------------------------------------------------------


def test_reference_fixture_is_the_documented_one() -> None:
    assert REFERENCE["empyrical_reloaded"] == "0.7.3"
    assert REFERENCE["annualization"] == 365
    assert REFERENCE["drawdown_anchor"] == 100
    assert [len(SERIES[name]["returns"]) for name in NAMES] == [30, 60, 365]
    parameters = inspect.signature(sharpe_interval).parameters
    assert REFERENCE["bootstrap"] == {
        key: parameters[key].default for key in ("block", "samples", "seed", "level")
    }
    assert all(SERIES[name]["max_drawdown"] < 0 for name in NAMES)  # empyrical's sign convention


@pytest.mark.parametrize("name", NAMES)
def test_sharpe_matches_empyrical(name: str) -> None:
    returns: list[float] = SERIES[name]["returns"]
    expected: float = SERIES[name]["sharpe_ratio"]
    ours = sharpe(returns)
    assert ours is not None
    assert abs(ours - expected) <= AGREEMENT
    # The same returns recovered from the equity curve, the way the report gets them from account values.
    recovered = simple_returns(anchored_curve(returns))
    assert recovered == returns
    from_values = sharpe(recovered)
    assert from_values is not None
    assert abs(from_values - expected) <= AGREEMENT


@pytest.mark.parametrize("name", NAMES)
def test_max_drawdown_matches_empyrical(name: str) -> None:
    drawdown = max_drawdown(anchored_curve(SERIES[name]["returns"]))
    expected = -SERIES[name]["max_drawdown"]  # empyrical reports the fall as a negative fraction
    assert abs(drawdown.max_drawdown - expected) <= AGREEMENT
    assert drawdown.peak_index < drawdown.trough_index


def test_the_starting_capital_counts_as_a_peak() -> None:
    # In the 60-day series the deepest fall starts at the anchor, so agreeing with empyrical there needs the
    # first value to count as a peak.
    assert max_drawdown(anchored_curve(SERIES["d60"]["returns"])).peak_index == 0
    assert max_drawdown([Decimal(100), Decimal(90), Decimal(95)]) == Drawdown(0.1, 0, 1, False)


@pytest.mark.parametrize("name", NAMES)
def test_sharpe_interval_matches_the_numpy_rebuild(name: str) -> None:
    interval = sharpe_interval(SERIES[name]["returns"])
    assert interval is not None
    lo, hi = SERIES[name]["sharpe_interval"]
    assert abs(interval[0] - lo) <= AGREEMENT
    assert abs(interval[1] - hi) <= AGREEMENT


@pytest.mark.parametrize("name", NAMES)
def test_sharpe_interval_is_as_wide_as_the_limits_of_evidence_say(name: str) -> None:
    # BLUEPRINT.md §1: the standard error of an annualised Sharpe from n daily returns is about sqrt(365 / n).
    returns = SERIES[name]["returns"]
    interval = sharpe_interval(returns)
    point = sharpe(returns)
    assert interval is not None
    assert point is not None
    assert interval[0] < point < interval[1]
    implied_error = (interval[1] - interval[0]) / (2 * Z95)
    assert 0.75 < implied_error / math.sqrt(365 / len(returns)) < 1.25


def test_thirty_days_cannot_tell_a_sharpe_of_two_from_zero() -> None:
    interval = sharpe_interval(SERIES["d30"]["returns"])
    assert interval is not None
    assert interval[0] < 0 < 2 < interval[1]


# Hand calculations ---------------------------------------------------------------------------------------


def test_four_value_equity_curve() -> None:
    values = [Decimal("500000.00"), Decimal("550000.00"), Decimal("440000.00"), Decimal("495000.00")]
    assert simple_returns(values) == [0.1, -0.2, 0.125]
    # Peak 550,000 at index 1, trough 440,000 at index 2: 110,000 / 550,000 = 20%; 495,000 is still below.
    assert max_drawdown(values) == Drawdown(0.2, 1, 2, False)
    assert max_drawdown([*values, Decimal("550000.00")]) == Drawdown(0.2, 1, 2, True)


def test_drawdown_edge_cases() -> None:
    rising = [Decimal(1), Decimal(2), Decimal(3)]
    assert max_drawdown(rising) == Drawdown(0.0, 0, 0, True)
    assert max_drawdown([Decimal(5)]) == Drawdown(0.0, 0, 0, True)
    assert max_drawdown([Decimal(5)] * 3) == Drawdown(0.0, 0, 0, True)
    # Two equally deep falls: the first is reported; it recovered when the value got back to 100.
    assert max_drawdown([Decimal(v) for v in (100, 90, 100, 90)]) == Drawdown(0.1, 0, 1, True)
    # The fall starts at the last time the peak value was reached.
    assert max_drawdown([Decimal(v) for v in (100, 100, 80)]) == Drawdown(0.2, 1, 2, False)
    with pytest.raises(ValueError, match="at least one value"):
        max_drawdown([])
    with pytest.raises(ValueError, match="positive"):
        max_drawdown([Decimal(100), Decimal(0)])
    with pytest.raises(ValueError, match="positive"):
        simple_returns([Decimal(100), Decimal(-1)])
    assert simple_returns([Decimal(100)]) == []


def test_three_round_trips_by_hand() -> None:
    fills = [
        fill("BTC", "buy", 0, "0.001", "100000.00", risk="2000.00"),
        fill("ETH", "buy", 0, "0.03", "100000.00", risk="4000.00"),
        fill("SOL", "buy", 0, "0.5", "100000.00"),
        fill("BTC", "sell", 96, "0.001", "104000.00"),  # +4,000 = +2R
        fill("ETH", "sell", 120, "0.03", "98000.00"),  # -2,000 = -0.5R
        fill("SOL", "sell", 144, "0.5", "101000.00"),  # +1,000, no 1R recorded
    ]
    closed, open_legs = round_trips(list(reversed(fills)))  # the input order does not matter
    assert open_legs == []
    assert [trip.asset for trip in closed] == ["BTC", "ETH", "SOL"]
    assert [trip.pnl_idr for trip in closed] == [Decimal(4000), Decimal(-2000), Decimal(1000)]
    assert [trip.pnl_pct for trip in closed] == [0.04, -0.02, 0.01]
    assert [trip.r_multiple for trip in closed] == [2.0, -0.5, None]
    assert closed[0].entry_time == at(0)
    assert closed[0].exit_time == at(96)
    assert closed[0].entry_price_idr == Decimal(100_000_000)  # cash per unit, costs included
    assert closed[0].exit_price_idr == Decimal(104_000_000)

    stats = trade_stats(closed)
    assert (stats.count, stats.wins, stats.losses) == (3, 2, 1)
    assert stats.win_rate == pytest.approx(2 / 3, rel=1e-15)
    assert (stats.wilson_lo, stats.wilson_hi) == wilson(2, 3)
    assert stats.profit_factor == 2.5  # (4,000 + 1,000) / 2,000
    assert stats.total_pnl_idr == Decimal("3000.00")
    assert stats.avg_win_idr == Decimal("2500.00")
    assert stats.avg_loss_idr == Decimal("-2000.00")
    assert stats.avg_r_multiple == 0.75  # (2 - 0.5) / 2, over the two round trips with 1R
    assert stats.r_count == 2


def test_wilson_interval_for_five_wins_in_ten() -> None:
    # BLUEPRINT.md §1: 5 wins out of 10 round trips give a Wilson 95% interval of 24%-76%.
    fills: list[FillRecord] = []
    for i in range(10):
        proceeds = "101000.00" if i % 2 == 0 else "99000.00"
        fills += [
            fill("BTC", "buy", 48 * i, "0.001", "100000.00"),
            fill("BTC", "sell", 48 * i + 24, "0.001", proceeds),
        ]
    stats = trade_stats(round_trips(fills)[0])
    assert (stats.count, stats.wins, stats.losses, stats.win_rate) == (10, 5, 5, 0.5)
    assert stats.wilson_lo == pytest.approx(0.2366, abs=5e-5)
    assert stats.wilson_hi == pytest.approx(0.7634, abs=5e-5)
    assert stats.profit_factor == 1.0
    assert stats.total_pnl_idr == 0


def test_trade_stats_without_losses_or_trades() -> None:
    only_wins = round_trips([fill("BTC", "buy", 0, "1", "100.00"), fill("BTC", "sell", 4, "1", "110.00")])[0]
    stats = trade_stats(only_wins)
    assert stats.profit_factor is None
    assert stats.avg_loss_idr is None
    assert stats.avg_r_multiple is None
    only_losses = round_trips([fill("BTC", "buy", 0, "1", "100.00"), fill("BTC", "sell", 4, "1", "90.00")])[0]
    assert trade_stats(only_losses).profit_factor == 0.0
    flat = round_trips([fill("BTC", "buy", 0, "1", "100.00"), fill("BTC", "sell", 4, "1", "100.00")])[0]
    flat_stats = trade_stats(flat)
    assert (flat_stats.count, flat_stats.wins, flat_stats.losses, flat_stats.win_rate) == (1, 0, 0, 0.0)
    empty = trade_stats([])
    assert (empty.count, empty.win_rate, empty.wilson_lo, empty.wilson_hi) == (0, None, None, None)
    assert (empty.avg_win_idr, empty.profit_factor, empty.total_pnl_idr, empty.r_count) == (None, None, 0, 0)


def test_averages_are_rounded_half_even_to_the_cent() -> None:
    fills = [
        fill("BTC", "buy", 0, "1", "100.00"),
        fill("BTC", "sell", 4, "1", "100.01"),
        fill("ETH", "buy", 0, "1", "100.00"),
        fill("ETH", "sell", 4, "1", "100.04"),
        fill("SOL", "buy", 0, "1", "100.00"),
        fill("SOL", "sell", 4, "1", "99.99"),
    ]
    stats = trade_stats(round_trips(fills)[0])
    assert stats.avg_win_idr == Decimal("0.02")  # (0.01 + 0.04) / 2 = 0.025
    assert stats.avg_loss_idr == Decimal("-0.01")


# Round trips and fills -----------------------------------------------------------------------------------


def test_round_trips_return_the_open_legs() -> None:
    eth_buy = fill("ETH", "buy", 8, "0.03", "100000.00")
    closed, open_legs = round_trips(
        [fill("BTC", "buy", 0, "0.001", "100000.00"), eth_buy, fill("BTC", "sell", 30, "0.001", "99000.00")]
    )
    assert [trip.asset for trip in closed] == ["BTC"]
    assert open_legs == [eth_buy]


@pytest.mark.parametrize(
    ("fills", "message"),
    [
        ([fill("BTC", "sell", 1, "1", "100.00")], "without an open leg"),
        (
            [fill("ETH", "buy", 0, "1", "100.00"), fill("BTC", "sell", 4, "1", "100.00")],
            "without an open leg",
        ),
        ([fill("BTC", "buy", 0, "1", "100.00"), fill("BTC", "buy", 4, "1", "100.00")], "while a leg is open"),
        ([fill("BTC", "buy", 0, "1", "100.00"), fill("BTC", "sell", 4, "0.5", "50.00")], "does not close"),
    ],
)
def test_round_trips_reject_impossible_sequences(fills: list[FillRecord], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        round_trips(fills)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"side": "hold"}, "side"),
        ({"time": datetime(2026, 12, 19, 7)}, "time zone"),
        ({"quantity": Decimal(0)}, "positive"),
        ({"cash_idr": Decimal(-1)}, "positive"),
        ({"side": "sell", "risk_idr": Decimal(1000)}, "risk_idr"),
        ({"risk_idr": Decimal(0)}, "risk_idr"),
    ],
)
def test_fill_record_checks_its_fields(changes: dict[str, Any], message: str) -> None:
    fields: dict[str, Any] = {
        "asset": "BTC",
        "side": "buy",
        "time": T0,
        "quantity": Decimal(1),
        "cash_idr": Decimal(1),
    }
    with pytest.raises(ValueError, match=message):
        FillRecord(**(fields | changes))


# Daily values at 00:00 UTC -------------------------------------------------------------------------------


def test_daily_values_take_the_marks_at_midnight_utc() -> None:
    # Four days of hourly marks, given in WIB and newest first; the mark at 00:00 UTC on 21 Dec is missing.
    points = [(moment.astimezone(WIB), value) for moment, value in reversed(hourly(T0, 96, skip=(48,)))]
    daily = daily_values(points)
    assert daily == [
        (date(2026, 12, 19), Decimal(500_000)),
        (date(2026, 12, 20), Decimal(502_400)),
        (date(2026, 12, 22), Decimal(507_200)),
        (date(2026, 12, 23), Decimal(509_600)),
    ]
    assert missing_days(points) == [date(2026, 12, 21)]
    # No return spans the missing day: 20 -> 22 Dec would be a two-day return.
    assert daily_returns(daily) == pytest.approx([2400 / 500_000, 2400 / 507_200], rel=1e-15)


def test_missing_days_start_at_the_first_expected_midnight() -> None:
    start = datetime(2026, 12, 19, 5, tzinfo=UTC)  # 12:00 WIB: the first 00:00 UTC mark is due on 20 Dec
    complete = hourly(start, 42)  # up to 23:00 UTC on 20 Dec
    assert missing_days(complete) == []
    assert daily_values(complete) == [(date(2026, 12, 20), Decimal(501_900))]
    without_midnight = hourly(start, 42, skip=(19,))
    assert missing_days(without_midnight) == [date(2026, 12, 20)]
    assert daily_values(without_midnight) == []
    assert missing_days([]) == []
    assert daily_values([]) == []


def test_daily_values_reject_naive_times_and_double_midnights() -> None:
    with pytest.raises(ValueError, match="time zone"):
        daily_values([(datetime(2026, 12, 19), Decimal(1))])
    same_instant = [(T0, Decimal(1)), (T0.astimezone(WIB), Decimal(2))]
    with pytest.raises(ValueError, match="two marks"):
        daily_values(same_instant)
    with pytest.raises(ValueError, match="two marks"):
        missing_days(same_instant)


def test_daily_returns_need_increasing_dates() -> None:
    with pytest.raises(ValueError, match="strictly increase"):
        daily_returns([(date(2026, 12, 20), Decimal(2)), (date(2026, 12, 19), Decimal(1))])
    assert daily_returns([(date(2026, 12, 19), Decimal(1))]) == []


# Sharpe ratio --------------------------------------------------------------------------------------------


def test_sharpe_needs_twenty_returns() -> None:
    returns = SERIES["d30"]["returns"]
    assert sharpe(returns[:19]) is None
    assert sharpe(returns[:20]) is not None
    assert sharpe(returns[:5], min_returns=5) is not None
    assert sharpe(returns[:1], min_returns=1) is None  # a standard deviation needs two returns
    assert sharpe_interval(returns[:19]) is None


def test_sharpe_is_undefined_without_variation() -> None:
    assert sharpe([0.0] * 30) is None  # the cash account
    assert sharpe_interval([0.0] * 30) is None
    # The float mean of thirty returns of 3% is off in the last bit. Without the guard the leftover deviation
    # of about 4e-18 would give a Sharpe ratio near 1.6e17.
    assert math.fsum([0.03] * 30) / 30 != 0.03
    assert sharpe([0.03] * 30) is None


def test_sharpe_by_hand() -> None:
    returns = [0.02, 0.0] * 10  # mean 0.01; every deviation is 0.01, so s = sqrt(20 x 0.0001 / 19)
    expected = 0.01 / math.sqrt(0.002 / 19) * math.sqrt(365)
    assert sharpe(returns) == pytest.approx(expected, rel=1e-12)
    assert sharpe([-r for r in returns]) == pytest.approx(-expected, rel=1e-12)
    assert sharpe(returns, periods_per_year=8760) == pytest.approx(expected * math.sqrt(24), rel=1e-12)


def test_sharpe_rejects_bad_input() -> None:
    with pytest.raises(ValueError, match="finite"):
        sharpe([0.01, math.nan] * 10)
    with pytest.raises(ValueError, match="finite"):
        sharpe([0.01, math.inf] * 10)
    with pytest.raises(ValueError, match="periods_per_year"):
        sharpe([0.01, 0.02] * 10, periods_per_year=0)


def test_sharpe_interval_is_reproducible_and_nested() -> None:
    returns = SERIES["d60"]["returns"]
    first = sharpe_interval(returns)
    assert first is not None
    assert sharpe_interval(returns) == first
    assert sharpe_interval(returns, seed=20261219) == first  # the documented default seed
    assert sharpe_interval(returns, seed=1) != first
    narrow = sharpe_interval(returns, level=0.5)
    assert narrow is not None
    assert first[0] < narrow[0] < narrow[1] < first[1]


def test_sharpe_interval_collapses_when_one_block_covers_the_series() -> None:
    returns = SERIES["d30"]["returns"]
    point = sharpe(returns)
    assert point is not None
    assert sharpe_interval(returns, block=len(returns), samples=50) == (point, point)


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"block": 0}, "block"),
        ({"block": 31}, "longer than"),
        ({"samples": 0}, "samples"),
        ({"level": 0.0}, "level"),
        ({"level": 1.0}, "level"),
    ],
)
def test_sharpe_interval_rejects_bad_parameters(options: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        sharpe_interval(SERIES["d30"]["returns"], **options)


# Exit against holding, whipsaws --------------------------------------------------------------------------


def test_exit_vs_hold() -> None:
    later: dict[str, float | None] = {"24h": 95.0, "72h": 104.0, "7d": None, "end": 90.0}
    result = exit_vs_hold(100.0, later)
    assert list(result) == ["24h", "72h", "7d", "end"]
    assert result == {
        "24h": pytest.approx(-0.05, rel=1e-12),  # fell 5% after the exit: the exit avoided it
        "72h": pytest.approx(0.04, rel=1e-12),  # rose 4%: the exit gave it up
        "7d": None,  # not reached yet
        "end": pytest.approx(-0.1, rel=1e-12),
    }
    with pytest.raises(ValueError, match="positive"):
        exit_vs_hold(0.0, later)
    with pytest.raises(ValueError, match="positive"):
        exit_vs_hold(100.0, {"24h": -1.0})
    with pytest.raises(ValueError, match="finite"):
        exit_vs_hold(100.0, {"24h": math.nan})


def test_whipsaws_count_dearer_re_entries_within_72_hours() -> None:
    fills = [
        # BTC: out at 100 per unit, back 48 hours later at 105 per unit: a whipsaw.
        fill("BTC", "buy", 0, "1", "100.00"),
        fill("BTC", "sell", 30, "1", "100.00"),
        fill("BTC", "buy", 78, "0.95", "99.75"),
        fill("BTC", "sell", 120, "0.95", "110.00"),
        # ETH: out at 95, back 80 hours later at 100: outside the window.
        fill("ETH", "buy", 0, "2", "200.00"),
        fill("ETH", "sell", 30, "2", "190.00"),
        fill("ETH", "buy", 110, "1.9", "190.00"),
        # SOL: out at 9, back 24 hours later at 8: a good exit.
        fill("SOL", "buy", 0, "10", "100.00"),
        fill("SOL", "sell", 30, "10", "90.00"),
        fill("SOL", "buy", 54, "11.25", "90.00"),
        # XRP: out at 1, back after exactly 72 hours at 1.1, still open: a whipsaw (72 hours is inside).
        fill("XRP", "buy", 0, "100", "100.00"),
        fill("XRP", "sell", 30, "100", "100.00"),
        fill("XRP", "buy", 102, "90", "99.00"),
        # BNB: out and never back.
        fill("BNB", "buy", 0, "1", "100.00"),
        fill("BNB", "sell", 30, "1", "120.00"),
    ]
    closed, open_legs = round_trips(fills)
    assert [leg.asset for leg in open_legs] == ["SOL", "XRP", "ETH"]
    assert whipsaws(closed, open_legs) == 2
    assert whipsaws(closed, open_legs, window=timedelta(hours=96)) == 3  # ETH counts as well
    assert whipsaws(closed, []) == 1  # without the open legs the XRP re-entry is not seen
    with pytest.raises(ValueError, match="window"):
        whipsaws(closed, open_legs, window=timedelta(0))


def test_a_re_entry_at_an_unchanged_market_price_is_a_whipsaw() -> None:
    price = Decimal(1_000_000)
    entry = buy_at("BTC", 0, Decimal("100000.00"), price)
    exit_fill = sell_at("BTC", 30, entry.quantity, price)
    # BLUEPRINT.md §5: buying for Rp100,000 and selling at the same price returns Rp98,994.24 (-1.006%).
    assert exit_fill.cash_idr == Decimal("98994.24")
    same_price = buy_at("BTC", 54, exit_fill.cash_idr, price)
    assert same_price.quantity < entry.quantity  # the costs buy back fewer units than were sold
    assert whipsaws(*round_trips([entry, exit_fill, same_price])) == 1
    two_percent_lower = buy_at("BTC", 54, exit_fill.cash_idr, price * Decimal("0.98"))
    assert whipsaws(*round_trips([entry, exit_fill, two_percent_lower])) == 0

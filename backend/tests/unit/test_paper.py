"""Paper trading: cost model (Ajaib assumptions), fills at the next open, trade outcome."""

from __future__ import annotations

import pytest

from app.ta.bars import Bar
from app.ta.paper import AJAIB_ASSUMED, CostModel, Fill, OpenPosition, close_position, fill_for
from app.ta.rules import Action


def test_round_trip_cost_at_an_unchanged_price() -> None:
    # (1 - 0.001) * (1 - 0.003 - 0.0021) / ((1 + 0.001) * (1 + 0.003)) - 1
    expected = 0.999 * 0.9949 / (1.001 * 1.003) - 1
    assert AJAIB_ASSUMED.net_return(100.0, 100.0) == pytest.approx(expected, rel=1e-15)
    assert AJAIB_ASSUMED.round_trip == pytest.approx(0.0100576, abs=1e-7)


def test_net_return_includes_fee_slippage_and_sell_tax() -> None:
    costs = CostModel(name="test", fee=0.01, slippage=0.0, sell_tax=0.0)
    assert costs.net_return(100.0, 110.0) == pytest.approx(110 * 0.99 / (100 * 1.01) - 1)
    free = CostModel(name="free", fee=0.0, slippage=0.0, sell_tax=0.0)
    assert free.net_return(100.0, 110.0) == pytest.approx(0.10)


def test_a_gain_smaller_than_the_costs_is_a_loss() -> None:
    assert AJAIB_ASSUMED.net_return(100.0, 100.9) < 0
    assert AJAIB_ASSUMED.net_return(100.0, 101.1) > 0


@pytest.mark.parametrize(
    ("previous", "holding", "fill"),
    [
        (Action.BUY, False, Fill.ENTER),
        (Action.BUY, True, None),
        (Action.SELL, True, Fill.EXIT),
        (Action.SELL, False, None),
        (Action.HOLD, True, None),
        (Action.HOLD, False, None),
        (None, False, None),
        (None, True, None),
    ],
)
def test_fills_follow_the_previous_decision(
    previous: Action | None, holding: bool, fill: Fill | None
) -> None:
    assert fill_for(previous, holding=holding) is fill


def test_closed_trade_measures_the_held_candles() -> None:
    held = [Bar(0, 100, 104, 97, 103), Bar(1, 103, 108, 101, 106)]
    trade = close_position(
        OpenPosition(entry_signal_time=-1, entry_time=0, entry_price=100.0),
        exit_signal_time=1,
        exit_time=2,
        exit_price=107.0,
        exit_reason="signal",
        held=held,
        costs=AJAIB_ASSUMED,
    )
    assert trade.ret_gross == pytest.approx(0.07)
    assert trade.ret_net == pytest.approx(AJAIB_ASSUMED.net_return(100.0, 107.0))
    assert trade.mae == pytest.approx(-0.03)
    assert trade.mfe == pytest.approx(0.08)
    assert trade.candles_held == 2


def test_a_position_is_held_for_at_least_one_candle() -> None:
    with pytest.raises(ValueError, match="at least one candle"):
        close_position(
            OpenPosition(0, 1, 100.0),
            exit_signal_time=1,
            exit_time=2,
            exit_price=100.0,
            exit_reason="signal",
            held=[],
            costs=AJAIB_ASSUMED,
        )

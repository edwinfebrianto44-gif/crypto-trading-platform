"""Virtual (paper) trades for rule signals: spot, long only, never an order to any exchange.

A decision taken at a candle's close is filled at the next candle's open, with fee, slippage and the sell
tax. The 12-month backtest and the live paper trading both use these functions, so replaying the live
ledger gives the same trades as the batch run (tested in tests/integration/test_signals_flow.py).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from app.ta.bars import Bar
from app.ta.rules import Action


@dataclass(frozen=True, slots=True)
class CostModel:
    """Costs per side as fractions. Ajaib's real fees are unknown, so these are labelled assumptions."""

    name: str = "ajaib_assumed_v1"
    fee: float = 0.003
    slippage: float = 0.001
    sell_tax: float = 0.0021  # PPh 22 final on crypto sales (PMK 50/2025)

    def net_return(self, entry_price: float, exit_price: float) -> float:
        """Return of buying at ``entry_price`` and selling at ``exit_price`` (market prices), after costs."""
        paid = entry_price * (1 + self.slippage) * (1 + self.fee)
        received = exit_price * (1 - self.slippage) * (1 - self.fee - self.sell_tax)
        return received / paid - 1.0

    @property
    def round_trip(self) -> float:
        """Cost of buying and selling again at an unchanged price, as a positive fraction."""
        return -self.net_return(1.0, 1.0)

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "fee": self.fee, "slippage": self.slippage, "sell_tax": self.sell_tax}


AJAIB_ASSUMED = CostModel()


class Fill(StrEnum):
    ENTER = "enter"
    EXIT = "exit"


def fill_for(previous: Action | None, *, holding: bool) -> Fill | None:
    """What the decision at the previous candle's close does at this candle's open."""
    if previous is Action.BUY and not holding:
        return Fill.ENTER
    if previous is Action.SELL and holding:
        return Fill.EXIT
    return None


@dataclass(frozen=True, slots=True)
class OpenPosition:
    entry_signal_time: int
    entry_time: int
    entry_price: float


@dataclass(frozen=True, slots=True)
class ClosedTrade:
    entry_signal_time: int
    entry_time: int
    entry_price: float
    exit_signal_time: int | None  # None when a test period ended with the position still open
    exit_time: int
    exit_price: float
    exit_reason: str  # "signal" or "period_end"
    ret_gross: float
    ret_net: float
    mae: float  # lowest low while held, relative to the entry price, before costs
    mfe: float  # highest high while held, relative to the entry price, before costs
    candles_held: int


def close_position(
    position: OpenPosition,
    *,
    exit_signal_time: int | None,
    exit_time: int,
    exit_price: float,
    exit_reason: str,
    held: Sequence[Bar],
    costs: CostModel,
) -> ClosedTrade:
    """``held``: the candles from the entry candle up to the last candle before the exit."""
    if not held:
        raise ValueError("a position is held for at least one candle")
    entry = position.entry_price
    return ClosedTrade(
        entry_signal_time=position.entry_signal_time,
        entry_time=position.entry_time,
        entry_price=entry,
        exit_signal_time=exit_signal_time,
        exit_time=exit_time,
        exit_price=exit_price,
        exit_reason=exit_reason,
        ret_gross=exit_price / entry - 1.0,
        ret_net=costs.net_return(entry, exit_price),
        mae=min(bar.low for bar in held) / entry - 1.0,
        mfe=max(bar.high for bar in held) / entry - 1.0,
        candles_held=len(held),
    )

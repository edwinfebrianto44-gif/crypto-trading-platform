"""Candle model, parsing of Binance REST and WebSocket klines, and validation.

Invalid data is rejected, never repaired: a candle that breaks an invariant raises ``CandleValidationError``
and the caller records it as a data-quality problem.

Quote volume, trade count and taker volumes are ``None`` for exchanges that do not report them (Indodax).
They are never estimated.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from app.market.timeframes import Timeframe, close_time_for, is_aligned


class CandleValidationError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Candle:
    symbol: str
    timeframe: Timeframe
    open_time: int
    close_time: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    quote_volume: float | None
    trades: int | None
    taker_buy_base: float | None
    taker_buy_quote: float | None

    @property
    def is_complete(self) -> bool:
        """False when trading stopped before the end of the period."""
        return self.close_time == close_time_for(self.open_time, self.timeframe)

    def validate(self) -> Candle:
        prices = (self.open, self.high, self.low, self.close)
        amounts = tuple(
            v
            for v in (self.volume, self.quote_volume, self.taker_buy_base, self.taker_buy_quote)
            if v is not None
        )
        problems: list[str] = []
        if not all(math.isfinite(v) for v in (*prices, *amounts)):
            problems.append("non-finite value")
        elif min(prices) <= 0:
            problems.append("non-positive price")
        else:
            if self.high < max(self.open, self.close, self.low):
                problems.append("high below open/close/low")
            if self.low > min(self.open, self.close, self.high):
                problems.append("low above open/close/high")
            if min(amounts) < 0:
                problems.append("negative volume")
            if self.taker_buy_base is not None and self.taker_buy_base > self.volume * (1 + 1e-9):
                problems.append("taker buy volume above total volume")
        if self.trades is not None and self.trades < 0:
            problems.append("negative trade count")
        if not is_aligned(self.open_time, self.timeframe):
            problems.append(f"open_time {self.open_time} not aligned to {self.timeframe}")
        # An early close is real history (trading halted mid-period, e.g. Binance on 2018-02-08); it is
        # stored as reported and flagged by ``is_complete``. A close after the period end is invalid.
        if not self.open_time < self.close_time <= close_time_for(self.open_time, self.timeframe):
            problems.append("close_time outside the candle period")
        if problems:
            raise CandleValidationError(
                f"{self.symbol} {self.timeframe} @{self.open_time}: {'; '.join(problems)}"
            )
        return self


def _num(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        raise CandleValidationError(f"not a number: {value!r}") from None


def parse_rest_kline(symbol: str, timeframe: Timeframe, row: list[Any]) -> Candle:
    """Row layout of GET /api/v3/klines."""
    if not isinstance(row, list) or len(row) < 11:
        raise CandleValidationError(f"unexpected kline row: {row!r}"[:200])
    return Candle(
        symbol=symbol,
        timeframe=timeframe,
        open_time=int(row[0]),
        close_time=int(row[6]),
        open=_num(row[1]),
        high=_num(row[2]),
        low=_num(row[3]),
        close=_num(row[4]),
        volume=_num(row[5]),
        quote_volume=_num(row[7]),
        trades=int(row[8]),
        taker_buy_base=_num(row[9]),
        taker_buy_quote=_num(row[10]),
    ).validate()


def parse_ws_kline(data: dict[str, Any]) -> tuple[Candle, bool]:
    """``data`` of a kline stream event. Returns the candle and whether it is closed."""
    try:
        k = data["k"]
        timeframe = Timeframe(k["i"])
        candle = Candle(
            symbol=str(k["s"]),
            timeframe=timeframe,
            open_time=int(k["t"]),
            close_time=int(k["T"]),
            open=_num(k["o"]),
            high=_num(k["h"]),
            low=_num(k["l"]),
            close=_num(k["c"]),
            volume=_num(k["v"]),
            quote_volume=_num(k["q"]),
            trades=int(k["n"]),
            taker_buy_base=_num(k["V"]),
            taker_buy_quote=_num(k["Q"]),
        )
        closed = bool(k["x"])
    except (KeyError, TypeError, ValueError) as exc:
        raise CandleValidationError(f"malformed kline event: {exc!r}") from None
    return candle.validate(), closed

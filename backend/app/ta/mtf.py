"""Multi-timeframe confirmation (SPEC §B.4 check 8, defect R3).

The confirming candle of a pattern is the first candle of the next higher timeframe that closes strictly
after the pattern candle: the higher candle containing the pattern candle when the pattern candle is not its
last part, otherwise the next higher candle. A 1h pattern at 10:00 is confirmed by the 4h candle opening at
08:00 (closes 12:00); one at 11:00 closes together with that 4h candle, so it is confirmed by the 4h candle
opening at 12:00.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from app.market.timeframes import Timeframe, floor_open_time

HIGHER: Mapping[Timeframe, Timeframe] = MappingProxyType(
    {
        Timeframe.M5: Timeframe.M15,
        Timeframe.M15: Timeframe.H1,
        Timeframe.H1: Timeframe.H4,
        Timeframe.H4: Timeframe.D1,
    }
)


def confirming_open_time(timeframe: Timeframe, open_time_ms: int) -> tuple[Timeframe, int]:
    """(higher timeframe, open time of the higher candle confirming the candle at ``open_time_ms``)."""
    higher = HIGHER.get(timeframe)
    if higher is None:
        raise ValueError(f"no higher timeframe for {timeframe.value}")
    containing = floor_open_time(open_time_ms, higher)
    if containing + higher.duration_ms > open_time_ms + timeframe.duration_ms:
        return higher, containing
    return higher, containing + higher.duration_ms

"""Minimal candle representation shared by indicators, rules, the backtest and paper trading."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import pairwise


@dataclass(frozen=True, slots=True)
class Bar:
    open_time: int  # milliseconds since the epoch, UTC
    open: float
    high: float
    low: float
    close: float


def gaps(bars: Sequence[Bar], duration_ms: int) -> list[tuple[int, int]]:
    """(open time before, open time after) for every place where candles are missing or out of order."""
    return [(a.open_time, b.open_time) for a, b in pairwise(bars) if b.open_time - a.open_time != duration_ms]


def dataset_hash(series: Iterable[tuple[str, Sequence[Bar]]]) -> str:
    """SHA-256 of the exact candles used, so a run can be reproduced and compared."""
    digest = hashlib.sha256()
    for name, bars in sorted(series, key=lambda item: item[0]):
        for bar in bars:
            digest.update(
                f"{name},{bar.open_time},{bar.open!r},{bar.high!r},{bar.low!r},{bar.close!r}\n".encode()
            )
    return digest.hexdigest()

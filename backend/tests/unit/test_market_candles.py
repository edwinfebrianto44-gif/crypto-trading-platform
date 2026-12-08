"""Timeframe alignment and candle parsing/validation, using payloads captured from Binance."""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from app.market.candles import Candle, CandleValidationError, parse_rest_kline, parse_ws_kline
from app.market.timeframes import (
    MINUTE_MS,
    Timeframe,
    close_time_for,
    floor_open_time,
    is_aligned,
    last_closed_open_time,
)

# GET /api/v3/klines?symbol=BTCUSDT&interval=1w (captured 2026-12-08)
REST_ROW = [
    1795996800000, "60013.02000000", "61500.00000000", "40832.87000000", "46428.74000000",
    "493130.27367000", 1796601599999, "24660355274.45573020", 60574123, "246790.19773000",
    "12387191890.61889350", "0",
]  # fmt: skip

# Combined stream message for btcusdt@kline_1s (captured 2026-12-08), adapted to 1m.
WS_DATA = {
    "e": "kline",
    "E": 1796720004023,
    "s": "BTCUSDT",
    "k": {
        "t": 1796719980000, "T": 1796720039999, "s": "BTCUSDT", "i": "1m", "f": 1, "L": 2,
        "o": "47870.57", "c": "47873.89", "h": "47877.74", "l": "47870.57", "v": "0.07321",
        "n": 236, "x": True, "q": "3504.80131030", "V": "0.04290", "Q": "2053.66443810", "B": "0",
    },
}  # fmt: skip


def ms(text: str) -> int:
    return round(datetime.fromisoformat(text).replace(tzinfo=UTC).timestamp() * 1000)


def test_weekly_candles_open_on_monday() -> None:
    open_time = floor_open_time(ms("2026-12-10T15:00:00"), Timeframe.W1)  # a Thursday
    assert datetime.fromtimestamp(open_time / 1000, UTC) == datetime(2026, 12, 7, tzinfo=UTC)  # Monday
    assert is_aligned(REST_ROW[0], Timeframe.W1)  # type: ignore[arg-type]
    assert not is_aligned(ms("2026-12-08T00:00:00"), Timeframe.W1)


@pytest.mark.parametrize(
    ("timeframe", "now", "expected"),
    [
        (Timeframe.M1, "2026-12-08T07:20:30", "2026-12-08T07:19:00"),
        (Timeframe.M15, "2026-12-08T07:20:30", "2026-12-08T07:00:00"),
        (Timeframe.H4, "2026-12-08T07:20:30", "2026-12-08T00:00:00"),
        (Timeframe.D1, "2026-12-08T07:20:30", "2026-12-07T00:00:00"),
        (Timeframe.W1, "2026-12-08T07:20:30", "2026-11-30T00:00:00"),
    ],
)
def test_last_closed_open_time(timeframe: Timeframe, now: str, expected: str) -> None:
    assert last_closed_open_time(ms(now), timeframe) == ms(expected)


def test_close_time_is_last_millisecond() -> None:
    assert close_time_for(0, Timeframe.M1) == MINUTE_MS - 1


def test_parse_rest_row() -> None:
    candle = parse_rest_kline("BTCUSDT", Timeframe.W1, REST_ROW)
    assert candle.open == 60013.02
    assert candle.low == 40832.87
    assert candle.trades == 60574123
    assert candle.close_time == 1796601599999


def test_parse_ws_closed_and_open_events() -> None:
    candle, closed = parse_ws_kline(WS_DATA)
    assert closed is True
    assert (candle.symbol, candle.timeframe, candle.close) == ("BTCUSDT", Timeframe.M1, 47873.89)
    open_event = {**WS_DATA, "k": {**WS_DATA["k"], "x": False}}  # type: ignore[dict-item]
    assert parse_ws_kline(open_event)[1] is False


def _good() -> Candle:
    return parse_ws_kline(WS_DATA)[0]


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"high": 47000.0}, "high below"),
        ({"low": 47900.0}, "low above"),
        ({"open": 0.0}, "non-positive price"),
        ({"volume": -1.0}, "negative volume"),
        ({"close": math.nan}, "non-finite"),
        ({"taker_buy_base": 1.0}, "taker buy volume above total"),
        ({"open_time": 1796719980001}, "not aligned"),
        ({"close_time": 1796720040000}, "close_time outside"),
        ({"close_time": 1796719980000}, "close_time outside"),
        ({"trades": -1}, "negative trade count"),
    ],
)
def test_invalid_candles_are_rejected(changes: dict[str, object], problem: str) -> None:
    with pytest.raises(CandleValidationError, match=problem):
        replace(_good(), **changes).validate()  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "data",
    [
        {"e": "kline"},
        {"e": "kline", "k": {**WS_DATA["k"], "i": "2m"}},
        {"e": "kline", "k": {**WS_DATA["k"], "o": "x"}},
    ],  # type: ignore[dict-item]
)
def test_malformed_ws_events_are_rejected(data: dict[str, object]) -> None:
    with pytest.raises(CandleValidationError):
        parse_ws_kline(data)


def test_early_close_from_a_trading_halt_is_kept_and_flagged() -> None:
    # BTCUSDT 1d on 2018-02-08: Binance halted trading at 00:28 UTC (captured from the REST API).
    row = [1518048000000, "8263.00", "8580.00", "8251.00", "8389.46", "1521.537318", 1518049694787,
           "12755540.8", 12345, "700.0", "5870000.0", "0"]  # fmt: skip
    candle = parse_rest_kline("BTCUSDT", Timeframe.D1, row)
    assert candle.is_complete is False
    assert _good().is_complete is True


def test_short_rest_row_is_rejected() -> None:
    with pytest.raises(CandleValidationError, match="unexpected kline row"):
        parse_rest_kline("BTCUSDT", Timeframe.M1, [1, "2"])

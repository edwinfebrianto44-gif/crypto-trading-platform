"""TA runner (M5) pure parts and the analysis consumer's kline handling, with fakes (no database)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.clock import FakeClock
from app.core.config import TaSettings
from app.core.events import EventTypes
from app.market.timeframes import HOUR_MS, MINUTE_MS, Timeframe
from app.repositories.market import MarketRef
from app.repositories.ta import progress_key
from app.services.analysis import handle_kline
from app.ta.frame import CandleFrame, CandleRow
from app.ta.runner import TaRunner, frame_until, needed_timeframes, newest_closed_open_time, window

BTC = MarketRef(market_id=1, asset="BTC", exchange_symbol="BTCUSDT")
T0 = int(datetime(2026, 12, 17, 8, 0, tzinfo=UTC).timestamp() * 1000)  # a 4h boundary


def frame(timeframe: Timeframe, open_times: list[int]) -> CandleFrame:
    rows = tuple(CandleRow(t, 1.0, 2.0, 0.5, 1.5, 10.0, 15.0, 7.0) for t in open_times)
    return CandleFrame(timeframe, rows)


def test_newest_closed_open_time() -> None:
    assert newest_closed_open_time(T0, Timeframe.H4) == T0 - 4 * HOUR_MS
    assert newest_closed_open_time(T0 + 1, Timeframe.H4) == T0 - 4 * HOUR_MS
    assert newest_closed_open_time(T0 + 5 * MINUTE_MS, Timeframe.M15) == T0 - 15 * MINUTE_MS
    assert newest_closed_open_time(T0 + 15 * MINUTE_MS, Timeframe.M15) == T0


def test_frame_until_reads_the_candle_itself_and_higher_candles_closed_by_its_close() -> None:
    t = T0 + 10 * MINUTE_MS  # the 5m candle closing at T0 + 15 min
    assert frame_until(Timeframe.M5, Timeframe.M5, t) == t
    assert frame_until(Timeframe.M15, Timeframe.M5, t) == T0  # the 15m candle closing with it
    assert frame_until(Timeframe.H1, Timeframe.M5, t) == T0 - HOUR_MS
    assert frame_until(Timeframe.H4, Timeframe.M5, t) == T0 - 4 * HOUR_MS
    assert frame_until(Timeframe.D1, Timeframe.H4, T0 + 20 * HOUR_MS) == T0 + 16 * HOUR_MS - 24 * HOUR_MS


def test_needed_timeframes() -> None:
    assert needed_timeframes(Timeframe.M5, patterns=True) == (
        Timeframe.M5,
        Timeframe.M15,
        Timeframe.H1,
        Timeframe.H4,
        Timeframe.D1,
    )
    assert needed_timeframes(Timeframe.H1, patterns=True) == (
        Timeframe.H1,
        Timeframe.M15,
        Timeframe.H4,
        Timeframe.D1,
    )
    assert needed_timeframes(Timeframe.D1, patterns=False) == (Timeframe.D1,)


def test_window_keeps_the_newest_candles_up_to_the_open_time() -> None:
    times = [T0 + i * 5 * MINUTE_MS for i in range(10)]
    whole = frame(Timeframe.M5, times)
    assert window(whole, times[-1], 10) is whole
    assert window(whole, times[-1] + 1, 20) is whole
    cut = window(whole, times[6], 3)
    assert cut.open_times() == times[4:7]
    assert window(whole, times[6] + 1, 3).open_times() == times[4:7]  # between candles
    assert window(whole, times[0] - 1, 3).open_times() == []
    # A gap: the limit counts stored candles, not slots.
    gappy = frame(Timeframe.M5, times[:3] + times[5:])
    assert window(gappy, times[6], 3).open_times() == [times[2], times[5], times[6]]


class NoSessions:
    """A session factory that must not be used."""

    def __call__(self) -> Any:
        raise AssertionError("the database was used")


def test_progress_key() -> None:
    assert progress_key(7, Timeframe.M15) == "ta:progress:7:15m"


async def test_on_candle_skips_unused_timeframes_late_and_open_candles_without_the_database() -> None:
    clock = FakeClock(datetime.fromtimestamp(T0 / 1000, UTC))
    runner = TaRunner(NoSessions(), clock, TaSettings())  # type: ignore[arg-type]
    assert runner.timeframes == (Timeframe.M5, Timeframe.M15, Timeframe.H1, Timeframe.H4, Timeframe.D1)
    assert await runner.on_candle(BTC, Timeframe.M1, T0 - MINUTE_MS) == 0
    assert await runner.on_candle(BTC, Timeframe.W1, T0 - 7 * 24 * HOUR_MS) == 0
    # Closed 900 s ago is still live; 901 s ago is left to the catch-up.
    late = T0 - 901_000 - 5 * MINUTE_MS
    assert await runner.on_candle(BTC, Timeframe.M5, late) == 0
    assert await runner.on_candle(BTC, Timeframe.M5, T0) == 0  # not closed yet
    with pytest.raises(AssertionError, match="database"):
        await runner.on_candle(BTC, Timeframe.M5, T0 - 900_000 - 5 * MINUTE_MS)


def test_settings_choose_the_timeframes() -> None:
    settings = TaSettings(timeframes="15m,1h", regime_timeframes="4h")
    runner = TaRunner(NoSessions(), FakeClock(), settings)  # type: ignore[arg-type]
    assert runner.timeframes == (Timeframe.M15, Timeframe.H1, Timeframe.H4)


class FakeEngine:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[tuple[str, str, int, bool]] = []
        self.error = error

    async def on_candle(
        self, market: MarketRef, timeframe: Timeframe, open_time_ms: int, *, repaired: bool = False
    ) -> int:
        self.calls.append((market.asset, timeframe.value, open_time_ms, repaired))
        if self.error is not None:
            raise self.error
        return 0


def kline(payload: dict[str, Any], kind: str = EventTypes.KLINE_CLOSED) -> Any:
    return SimpleNamespace(type=kind, payload=payload)


MARKETS = {BTC.market_id: BTC}


@pytest.mark.parametrize(
    ("payload", "repaired"),
    [
        ({"market_id": 1, "timeframe": "5m", "open_time": T0}, False),
        ({"market_id": 1, "timeframe": "5m", "open_time": T0, "repaired": True}, True),
        ({"market_id": 1, "timeframe": "5m", "open_time": T0, "repaired": False}, False),
    ],
)
async def test_the_consumer_passes_the_repaired_flag_to_both_engines(
    payload: dict[str, Any], repaired: bool
) -> None:
    engine, ta = FakeEngine(), FakeEngine()
    await handle_kline(kline(payload), MARKETS, engine, ta)
    assert engine.calls == [("BTC", "5m", T0, repaired)]
    assert ta.calls == engine.calls


async def test_a_ta_failure_is_logged_and_never_stops_the_alert_path(
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine, ta = FakeEngine(), FakeEngine(RuntimeError("boom"))
    await handle_kline(kline({"market_id": 1, "timeframe": "1h", "open_time": T0}), MARKETS, engine, ta)
    assert engine.calls == [("BTC", "1h", T0, False)]
    assert len(ta.calls) == 1


async def test_an_alert_engine_failure_propagates_and_skips_the_ta_engine() -> None:
    engine, ta = FakeEngine(RuntimeError("db down")), FakeEngine()
    with pytest.raises(RuntimeError, match="db down"):
        await handle_kline(kline({"market_id": 1, "timeframe": "5m", "open_time": T0}), MARKETS, engine, ta)
    assert ta.calls == []


async def test_other_events_unknown_markets_and_a_disabled_ta_engine() -> None:
    engine, ta = FakeEngine(), FakeEngine()
    await handle_kline(kline({"market_id": 1}, kind="md.other"), MARKETS, engine, ta)
    await handle_kline(kline({"market_id": 99, "timeframe": "5m", "open_time": T0}), MARKETS, engine, ta)
    assert engine.calls == []
    assert ta.calls == []
    await handle_kline(kline({"market_id": 1, "timeframe": "5m", "open_time": T0}), MARKETS, engine, None)
    assert engine.calls == [("BTC", "5m", T0, False)]

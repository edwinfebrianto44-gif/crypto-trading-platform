"""M10 against the real database: divergence labels from stored candles, spike requests, report C count."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import FakeClock
from app.core.config import IntelSettings
from app.core.events import EventEnvelope, Streams
from app.intel.community import BUCKET, LAST_CHANCE, community_step, spike_event_id
from app.models.intel import community_metrics
from app.models.market import candles
from app.notifier.messages import NotificationKind, NotificationRequest, Priority
from app.notifier.report_c import collect_portfolio_report
from app.repositories.market import MarketRef

pytestmark = pytest.mark.integration

B0 = datetime(2026, 12, 16, 3, 0, tzinfo=UTC)  # bucket 03:00-03:15 UTC
END = B0 + BUCKET
SETTINGS = IntelSettings(jetstream_enabled=True)


class FakePublisher:
    def __init__(self) -> None:
        self.envelopes: list[EventEnvelope] = []

    async def publish(self, stream: str, envelope: EventEnvelope, *, maxlen: int | None = None) -> str:
        assert stream == Streams.ALERTS_OUTBOX
        self.envelopes.append(envelope)
        return f"{len(self.envelopes)}-0"

    def requests(self) -> list[NotificationRequest]:
        return [NotificationRequest.model_validate(e.payload) for e in self.envelopes]


def _market(markets: list[MarketRef], asset: str) -> int:
    return next(m.market_id for m in markets if m.asset == asset)


async def _candles(
    sessions: async_sessionmaker[AsyncSession], market_id: int, *, start: float, end: float, range_pct: float
) -> None:
    """1h candles for 20 h before ``END`` with high/low ``range_pct`` around 100 (ATR14 = 2 x range_pct %),
    and 1m closes for the hour before ``END``: ``start`` an hour before, ``end`` at the bucket end."""
    rows: list[dict[str, Any]] = []
    for i in range(20, 0, -1):
        opened = END - timedelta(hours=i)
        rows.append(
            {
                "market_id": market_id,
                "timeframe": "1h",
                "open_time": opened,
                "close_time": opened + timedelta(hours=1) - timedelta(milliseconds=1),
                "open": 100,
                "high": 100 + range_pct,
                "low": 100 - range_pct,
                "close": 100,
                "volume": 1,
                "source": "rest",
            }
        )
    for minutes in range(61):
        closed = END - timedelta(hours=1) + timedelta(minutes=minutes)
        price = start + (end - start) * minutes / 60
        rows.append(
            {
                "market_id": market_id,
                "timeframe": "1m",
                "open_time": closed - timedelta(minutes=1),
                "close_time": closed - timedelta(milliseconds=1),
                "open": price,
                "high": price,
                "low": price,
                "close": price,
                "volume": 1,
                "source": "rest",
            }
        )
    async with sessions() as session, session.begin():
        await session.execute(insert(candles), rows)


async def _bucket(
    sessions: async_sessionmaker[AsyncSession], asset: str, *, z: float | None, bucket: datetime = B0
) -> None:
    async with sessions() as session, session.begin():
        await session.execute(
            insert(community_metrics).values(
                bucket=bucket,
                asset_symbol=asset,
                source="bluesky",
                mentions=40 if z is not None and z >= 3 else 6,
                unique_authors=30,
                spam_filtered=0,
                baseline_mean=None if z is None else 6.0,
                baseline_std=None if z is None else 2.5,
                z=z,
                observed_at=bucket + BUCKET + timedelta(seconds=15),
            )
        )


async def _labels(sessions: async_sessionmaker[AsyncSession]) -> dict[str, tuple[str | None, float | None]]:
    table = community_metrics.c
    async with sessions() as session:
        rows = (
            await session.execute(select(table.asset_symbol, table.divergence, table.price_move_atr))
        ).all()
    return {row.asset_symbol: (row.divergence, row.price_move_atr) for row in rows}


async def test_labels_spikes_and_report_c(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    # BTC: spike, price calm (0.2% in 1h, ATR 1%) -> attention_without_price.
    await _candles(sessions, _market(markets, "BTC"), start=100.0, end=100.2, range_pct=0.5)
    # ETH: no attention, big move (-3% in 1h, ATR 1%) -> price_without_attention.
    await _candles(sessions, _market(markets, "ETH"), start=100.0, end=97.0, range_pct=0.5)
    # SOL: spike, no candles stored -> price unknown.
    # XRP: no baseline yet (z NULL) -> never looked at.
    await _bucket(sessions, "BTC", z=13.6)
    await _bucket(sessions, "ETH", z=0.4)
    await _bucket(sessions, "SOL", z=5.0)
    await _bucket(sessions, "XRP", z=None)
    publisher = FakePublisher()

    # Not closed long enough for the 1m candle at its end: nothing yet.
    early = FakeClock(END + timedelta(seconds=30))
    assert await community_step(sessions, publisher, early, SETTINGS) == 0  # type: ignore[arg-type]

    clock = FakeClock(END + timedelta(minutes=2))
    assert await community_step(sessions, publisher, clock, SETTINGS) == 2  # type: ignore[arg-type]
    labels = await _labels(sessions)
    assert labels["BTC"][0] == "attention_without_price"
    assert labels["BTC"][1] == pytest.approx(0.2)
    assert labels["ETH"][0] == "price_without_attention"
    assert labels["ETH"][1] == pytest.approx(-3.0)
    assert labels["SOL"] == (None, None)
    assert labels["XRP"] == (None, None)
    # Only the labelled spike is published at once; SOL waits for its price.
    requests = publisher.requests()
    assert [r.data["asset"] for r in requests] == ["BTC"]
    btc = requests[0]
    assert btc.kind is NotificationKind.COMMUNITY_SPIKE
    assert btc.priority is Priority.P3
    assert btc.data["divergence"] == "attention_without_price"
    assert btc.data["ret_1h_pct"] == pytest.approx(0.2)
    assert btc.data["atr_pct_1h"] == pytest.approx(1.0)
    assert publisher.envelopes[0].event_id == spike_event_id("bluesky", "BTC", B0)

    # Labelled rows are not looked at again.
    clock.advance(300)
    assert await community_step(sessions, publisher, clock, SETTINGS) == 0  # type: ignore[arg-type]
    assert len(publisher.envelopes) == 1

    # SOL's price never arrives: its spike is published without a label from LAST_CHANCE on.
    late = FakeClock(END + LAST_CHANCE)
    assert await community_step(sessions, publisher, late, SETTINGS) == 0  # type: ignore[arg-type]
    sol = publisher.requests()[-1]
    assert sol.data["asset"] == "SOL"
    assert sol.data["divergence"] is None
    assert sol.data["price_move_atr"] is None
    assert publisher.envelopes[-1].event_id == spike_event_id("bluesky", "SOL", B0)
    assert (await _labels(sessions))["SOL"] == (None, None)

    # Report C: spike buckets (z >= 3) stored in the last 24 h.
    async with sessions() as session:
        data = await collect_portfolio_report(session, now=END + timedelta(hours=3), rate_source=None)
        assert data["light_signals_24h"]["community_spike"] == 2
        data = await collect_portfolio_report(session, now=END + timedelta(days=2), rate_source=None)
        assert data["light_signals_24h"]["community_spike"] is None  # no bucket in the window
        before = await collect_portfolio_report(session, now=END, rate_source=None)
        assert before["light_signals_24h"]["community_spike"] is None  # stored only after END


async def test_old_and_open_buckets_are_skipped(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    await _candles(sessions, _market(markets, "BTC"), start=100.0, end=100.2, range_pct=0.5)
    await _bucket(sessions, "BTC", z=13.6, bucket=B0)
    publisher = FakePublisher()
    # Three hours later the bucket is outside the 2-hour window.
    stale = FakeClock(END + timedelta(hours=3))
    assert await community_step(sessions, publisher, stale, SETTINGS) == 0  # type: ignore[arg-type]
    assert publisher.envelopes == []
    # A bucket that has not closed yet is not looked at either.
    await _bucket(sessions, "ETH", z=8.0, bucket=END)
    clock = FakeClock(END + timedelta(minutes=5))
    assert await community_step(sessions, publisher, clock, SETTINGS) == 1  # type: ignore[arg-type]
    assert [r.data["asset"] for r in publisher.requests()] == ["BTC"]
    assert (await _labels(sessions))["ETH"] == (None, None)

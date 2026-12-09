"""Scratch checks for the review of ec36261..67df851 (repository code imported, not modified).

1. AlertEngine.publish_decided: alerts of one (kind, timeframe, candle) decided a few seconds apart.
   The repository functions are replaced by in-memory fakes; publish_decided itself runs unchanged.
2. PriceChecker.run_round with no fresh Binance book: is OKX asked, is src:okx.rest refreshed?
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[3] / "backend"))

import app.analysis.engine as engine_mod  # noqa: E402
from app.analysis.engine import AlertEngine  # noqa: E402
from app.core.clock import FakeClock  # noqa: E402
from app.core.config import AnalysisSettings  # noqa: E402
from app.market.books import LatestBooks  # noqa: E402
from app.market.price_checker import PriceChecker  # noqa: E402
from app.repositories.market import MarketRef  # noqa: E402

T0 = datetime(2026, 12, 9, 2, 15, 3, tzinfo=UTC)
CANDLE = datetime(2026, 12, 9, 2, 0, tzinfo=UTC)
STORE: list[SimpleNamespace] = []


class FakeSession:
    async def __aenter__(self) -> FakeSession:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def begin(self) -> FakeSession:
        return self


async def fake_unpublished(_session: Any, *, decided_before: datetime, limit: int = 100) -> list[Any]:
    rows = [a for a in STORE if a.status == "SENT" and a.published_at is None and a.decided_at <= decided_before]
    return sorted(rows, key=lambda a: (a.decided_at, str(a.id)))[:limit]


async def fake_mark(_session: Any, alert_id: uuid.UUID, *, at: datetime) -> None:
    for a in STORE:
        if a.id == alert_id:
            a.published_at = at


engine_mod.unpublished_alerts = fake_unpublished  # type: ignore[assignment]
engine_mod.mark_published = fake_mark  # type: ignore[assignment]


class FakePublisher:
    def __init__(self) -> None:
        self.envelopes: list[Any] = []

    async def publish(self, stream: str, envelope: Any, **_: Any) -> str:
        self.envelopes.append(envelope)
        return "1-0"


def sent_alert(asset: str, decided_at: datetime) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(), kind="price_movement", timeframe="5m", candle_open_time=CANDLE, asset=asset,
        direction="down", severity="HIGH", status="SENT", published_at=None, decided_at=decided_at,
        notification_event_id=uuid.uuid4(),
        metrics={"pair": f"{asset}/USDT", "exchange": "binance", "move_pct": -1.2, "z": -5.0,
                 "sigma_pct": 0.2, "prev_close": 100.0, "close": 98.8},
        confirmation={},
    )


async def grouping(offsets_s: list[float]) -> None:
    STORE.clear()
    clock = FakeClock(T0)
    for i, offset in enumerate(offsets_s):
        STORE.append(sent_alert(["BTC", "ETH", "SOL", "BNB", "XRP"][i], T0 + timedelta(seconds=offset)))
    engine = AlertEngine(sessions=lambda: FakeSession(), clock=clock, settings=AnalysisSettings())  # type: ignore[arg-type]
    publisher = FakePublisher()
    # The publisher loop ticks every publish_interval_s (5 s); first tick 1 s after the first decision.
    clock.advance(1)
    for _ in range(12):
        await engine.publish_decided(publisher, producer="analysis")  # type: ignore[arg-type]
        clock.advance(5)
    messages = [[a["asset"] for a in e.payload["data"]["alerts"]] for e in publisher.envelopes]
    print(f"decisions at +{offsets_s} s -> {len(messages)} Telegram message(s): {messages}")


class FakeRedis:
    def __init__(self) -> None:
        self.writes: list[str] = []

    async def hset(self, key: str, mapping: dict[str, str]) -> int:
        self.writes.append(key)
        return 1


class CountingOkx:
    def __init__(self) -> None:
        self.calls = 0

    async def ticker(self, inst_id: str) -> Any:
        self.calls += 1
        return SimpleNamespace(mid=100.0)


class NoGecko:
    async def simple_price(self, ids: list[str]) -> dict[str, Any]:
        return {}


async def okx_heartbeat() -> None:
    clock = FakeClock(T0)
    redis = FakeRedis()
    okx = CountingOkx()
    checker = PriceChecker(
        sessions=lambda: FakeSession(),  # type: ignore[arg-type]
        redis=redis,  # type: ignore[arg-type]
        clock=clock,
        okx=okx,
        coingecko=NoGecko(),
        markets=[MarketRef(1, "BTC", "BTCUSDT"), MarketRef(2, "ETH", "ETHUSDT")],
        books=LatestBooks(clock, max_age_s=10),  # book stream down: no fresh book at all
        coingecko_ids={"BTC": "bitcoin", "ETH": "ethereum"},
    )
    for _ in range(6):  # three minutes of 30 s rounds
        await checker.run_round(coingecko_due=False)
        clock.advance(30)
    print(f"book stream down for 180 s: OKX requests={okx.calls}, heartbeat keys written={redis.writes}")


async def main() -> None:
    print("=== publish_decided grouping (SETTLE_S = 15 s, publish every 5 s) ===")
    await grouping([0.0, 0.0])
    await grouping([0.0, 2.0])
    await grouping([0.0, 4.5])
    await grouping([0.0, 1.0, 2.0, 3.0, 8.0])
    print()
    print("=== OKX heartbeat while the Binance book stream is down ===")
    await okx_heartbeat()


asyncio.run(main())

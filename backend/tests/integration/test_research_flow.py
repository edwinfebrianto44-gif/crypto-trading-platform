"""Research runtime in the database: identical reruns, bulk candles refused during a paper run, outcome filler
idempotent. History comes from synthetic data.binance.vision files in a temporary cache (no network)."""

from __future__ import annotations

import hashlib
import io
import math
import random
import uuid
import zipfile
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import FakeClock
from app.market.candles import Candle
from app.market.timeframes import Timeframe, close_time_for
from app.models import SignalStat, candles, signal_outcomes, ta_signals
from app.models.paper import PaperRun
from app.repositories.market import MarketRef, ms_to_dt, upsert_candles
from app.repositories.research import PaperRunActiveError, insert_bulk_candles, latest_stats, paper_run_active
from app.research import runner
from app.research.binance_vision import VisionCache, dataset_hash
from app.ta.bars import Bar

pytestmark = pytest.mark.integration

BASE = "https://data.binance.vision"
H1 = Timeframe.H1.duration_ms
START = date(2026, 1, 1)
START_MS = int(datetime(2026, 1, 1, tzinfo=UTC).timestamp() * 1000)
MONTHS = ((2026, 1, 31), (2026, 2, 28), (2026, 3, 31))
EXCLUDED = {"id", "run_id", "computed_at"}


def walk(seed: int, count: int) -> list[Bar]:
    rng = random.Random(seed)
    bars, price = [], 100.0
    for i in range(count):
        close = price * math.exp(rng.gauss(0.0, 0.01))
        high = max(price, close) * (1 + abs(rng.gauss(0.0, 0.003)))
        low = min(price, close) * (1 - abs(rng.gauss(0.0, 0.003)))
        bars.append(Bar(START_MS + i * H1, price, high, low, close))
        price = close
    return bars


def write_month(root: Path, symbol: str, year: int, month: int, bars: list[Bar]) -> None:
    """A kline zip in the cache layout with its ``.CHECKSUM`` (16-digit microsecond times, as since 2025)."""
    name = f"{symbol}-1h-{year:04d}-{month:02d}.zip"
    lines = [
        f"{b.open_time * 1000},{b.open},{b.high},{b.low},{b.close},10,{(b.open_time + H1) * 1000 - 1},"
        f"{b.close * 10},5,4,{b.close * 4},0"
        for b in bars
    ]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name.replace(".zip", ".csv"), "\n".join(lines) + "\n")
    data = buffer.getvalue()
    folder = root / symbol / "1h"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(data)
    (folder / f"{name}.CHECKSUM").write_text(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n", encoding="ascii"
    )


@pytest.fixture
def cache_root(tmp_path: Path) -> Path:
    for seed, symbol in ((11, "BTCUSDT"), (12, "ETHUSDT")):
        bars = walk(seed, sum(days for _, _, days in MONTHS) * 24)
        offset = 0
        for year, month, days in MONTHS:
            write_month(tmp_path, symbol, year, month, bars[offset : offset + days * 24])
            offset += days * 24
    return tmp_path


def published(root: Path) -> list[tuple[str, str]]:
    """(file name, SHA-256) of every cached zip, read from its ``.CHECKSUM``."""
    return [
        (path.name, path.with_name(path.name + ".CHECKSUM").read_text(encoding="ascii").split()[0])
        for path in sorted(root.rglob("*.zip"))
    ]


def no_network() -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"unexpected request {request.url}")

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def columns(row: SignalStat) -> dict[str, Any]:
    return {c.name: getattr(row, c.key) for c in SignalStat.__mapper__.columns if c.name not in EXCLUDED}


async def run_rows(sessions: async_sessionmaker[AsyncSession], run_id: uuid.UUID) -> list[dict[str, Any]]:
    async with sessions() as session:
        found = (
            await session.execute(
                select(SignalStat).where(SignalStat.run_id == run_id).order_by(SignalStat.id)
            )
        ).scalars()
        return [columns(row) for row in found]


async def test_same_dataset_and_code_give_identical_signal_stats(
    sessions: async_sessionmaker[AsyncSession], cache_root: Path
) -> None:
    kwargs: dict[str, Any] = {
        "symbols": ["BTCUSDT", "ETHUSDT"],
        "timeframes": [Timeframe.H1],
        "start": START,
        "split": date(2026, 3, 1),
        "end": date(2026, 4, 1),
        "horizons": {Timeframe.H1: (4, 24)},
    }
    async with no_network() as http:
        cache = VisionCache(cache_root, http, base=BASE)
        first = await runner.event_study(cache, sessions, **kwargs)
        second = await runner.event_study(cache, sessions, **kwargs)
        folds_run = await runner.walk_forward(
            cache,
            sessions,
            symbols=["BTCUSDT"],
            timeframes=[Timeframe.H1],
            start=START,
            end=date(2026, 4, 1),
            train_months=2,
            test_months=1,
            horizons={Timeframe.H1: (4,)},
        )
    assert first != second
    rows = await run_rows(sessions, first)
    assert rows
    assert rows == await run_rows(sessions, second)

    assert {r["dataset_hash"] for r in rows} == {dataset_hash(published(cache_root), runner.CODE_VERSION)}
    assert {r["code_version"] for r in rows} == {runner.CODE_VERSION}
    assert {r["scope"] for r in rows} == {"BTCUSDT", "ETHUSDT", "ALL"}
    assert {r["split"] for r in rows} == {"in_sample", "out_of_sample"}
    assert {r["fold"] for r in rows} == {None}
    assert {r["horizon"] for r in rows} == {"4h", "1d"}
    oos = [r for r in rows if r["split"] == "out_of_sample"]
    assert all(r["passes_claim_rule"] is not None for r in oos)
    assert all("grade" in r["details"] for r in oos)

    wf = await run_rows(sessions, folds_run)
    assert wf
    assert {(r["split"], r["fold"], r["scope"]) for r in wf} == {("walk_forward", 0, "BTCUSDT")}
    assert all("train" in r["details"] for r in wf)

    text = await runner.report(sessions, first)
    assert str(first) in text
    assert "| pattern." in text

    name = oos[0]["name"]
    async with sessions() as session:
        ref = await latest_stats(session, name=name, timeframe="1h", detector_version=1, horizon="4h")
        missing = await latest_stats(session, name="pattern.none", timeframe="1h", detector_version=1)
    assert ref is not None
    assert missing is None
    second_rows = await run_rows(sessions, second)
    stored = next(
        r
        for r in second_rows
        if (r["name"], r["scope"], r["split"], r["horizon"]) == (name, "ALL", "out_of_sample", "4h")
    )
    assert ref.n_oos == stored["n"]
    assert ref.passes_claim_rule is bool(stored["passes_claim_rule"])


async def _paper_run(sessions: async_sessionmaker[AsyncSession], status: str) -> uuid.UUID:
    async with sessions() as session, session.begin():
        run = PaperRun(
            code=f"test-{uuid.uuid4().hex[:8]}",
            kind="forward",
            status=status,
            capital_idr=Decimal("10000000"),
            t0=datetime(2026, 1, 1, tzinfo=UTC),
            t_end=datetime(2026, 1, 31, tzinfo=UTC),
            assets=["BTC"],
            config={},
            config_sha256="c" * 64,
            code_sha256="d" * 64,
        )
        session.add(run)
        await session.flush()
        return run.id


async def _candle_count(sessions: async_sessionmaker[AsyncSession], source: str | None = None) -> int:
    stmt = select(func.count()).select_from(candles)
    if source is not None:
        stmt = stmt.where(candles.c.source == source)
    async with sessions() as session:
        return int((await session.execute(stmt)).scalar_one())


def _candle(market: MarketRef, bar: Bar) -> Candle:
    return Candle(
        symbol=market.exchange_symbol,
        timeframe=Timeframe.H1,
        open_time=bar.open_time,
        close_time=close_time_for(bar.open_time, Timeframe.H1),
        open=bar.open,
        high=bar.high,
        low=bar.low,
        close=bar.close,
        volume=1.0,
        quote_volume=bar.close,
        trades=1,
        taker_buy_base=0.5,
        taker_buy_quote=bar.close / 2,
    ).validate()


async def test_bulk_store_is_refused_while_a_paper_run_is_active(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef], cache_root: Path
) -> None:
    btc = next(m for m in markets if m.exchange_symbol == "BTCUSDT")
    existing = Bar(START_MS, 1.0, 2.0, 0.5, 1.5)  # a stored REST candle must stay untouched
    async with sessions() as session, session.begin():
        await upsert_candles(session, btc.market_id, [_candle(btc, existing)], source="rest")
    kwargs: dict[str, Any] = {
        "symbols": ["BTCUSDT"],
        "timeframes": [Timeframe.H1],
        "start": START,
        "end": date(2026, 2, 1),
        "store": True,
    }
    run_id = await _paper_run(sessions, "frozen")
    async with no_network() as http:
        cache = VisionCache(cache_root, http, base=BASE)
        for status in ("frozen", "running"):
            async with sessions() as session, session.begin():
                await session.execute(update(PaperRun).where(PaperRun.id == run_id).values(status=status))
                assert await paper_run_active(session)
            with pytest.raises(PaperRunActiveError):
                await runner.backfill(cache, sessions, **kwargs)
            with pytest.raises(PaperRunActiveError):
                async with sessions() as session, session.begin():
                    await insert_bulk_candles(session, btc.market_id, [_candle(btc, walk(1, 2)[1])])
            assert await _candle_count(sessions) == 1

        async with sessions() as session, session.begin():
            await session.execute(update(PaperRun).where(PaperRun.id == run_id).values(status="closed"))
        stored = await runner.backfill(cache, sessions, **kwargs)
        again = await runner.backfill(cache, sessions, **kwargs)
    assert stored.stored == 31 * 24 - 1
    assert again.stored == 0
    assert await _candle_count(sessions, "bulk") == 31 * 24 - 1
    async with sessions() as session:
        kept = (
            await session.execute(
                select(candles.c.source, candles.c.close).where(candles.c.open_time == ms_to_dt(START_MS))
            )
        ).one()
    assert tuple(kept) == ("rest", 1.5)


async def test_outcome_filler_stores_each_due_outcome_once(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    btc = markets[0]
    bars = walk(7, 60)
    async with sessions() as session, session.begin():
        await upsert_candles(session, btc.market_id, [_candle(btc, b) for b in bars], source="rest")

    def signal(index: int, name: str, direction: str, *, stable: bool = True) -> dict[str, Any]:
        return {
            "market_id": btc.market_id,
            "timeframe": "1h",
            "open_time": ms_to_dt(bars[index].open_time),
            "name": name,
            "detector_version": 1,
            "direction": direction,
            "params_hash": "p",
            "context": {"detector": "ta20", "warmup": {"stable": stable}},
            "checks_passed": 3,
            "shadow": True,
        }

    async with sessions() as session, session.begin():
        await session.execute(
            insert(ta_signals),
            [
                signal(10, "pattern.bullish_engulfing", "bullish"),  # both horizons due
                signal(50, "pattern.hammer", "bullish"),  # only 4 candles due
                signal(12, "pattern.bearish_engulfing", "bearish", stable=False),  # warm-up: skipped
                signal(14, "pattern.doji", "neutral"),  # neutral: skipped
                signal(16, "regime.trend_up", "bullish"),  # not a pattern: skipped
            ],
        )
    clock = FakeClock(ms_to_dt(bars[-1].open_time + H1))  # the last candle has just closed
    filler = runner.OutcomeFiller(sessions, clock, {Timeframe.H1: (4, 24)})
    assert await filler.run_once() == 3
    assert await filler.run_once() == 0
    clock.advance(timedelta(hours=15).total_seconds())
    # The hammer's 24-candle outcome is due now, but candles 60-74 are not stored: skipped, retried later.
    assert await filler.run_once() == 0

    async with sessions() as session:
        rows = (
            await session.execute(
                select(signal_outcomes).order_by(signal_outcomes.c.open_time, signal_outcomes.c.horizon)
            )
        ).all()
    assert [(r.name, r.horizon) for r in rows] == [
        ("pattern.bullish_engulfing", 4),
        ("pattern.bullish_engulfing", 24),
        ("pattern.hammer", 4),
    ]
    first = rows[0]
    assert first.entry_price == bars[11].open
    assert first.exit_price == bars[14].close
    assert first.entry_time == ms_to_dt(bars[11].open_time)
    assert first.exit_time == ms_to_dt(bars[14].open_time + H1)
    assert first.cost_model == "ajaib_assumed_v1"
    assert math.isclose(first.ret_gross, bars[14].close / bars[11].open - 1.0)

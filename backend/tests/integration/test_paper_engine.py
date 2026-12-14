"""Paper engine and run life cycle against the real database (BLUEPRINT §3, §5, §6, §12).

Uses the synthetic market of test_paper_verify: five assets falling slowly with a 4% drop in the 4h candle
that opens at T0 + 4h, so risk_overlay_v1 holds at T0 + 4h and exits with X2 at T0 + 8h.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import FakeClock
from app.models import PaperAccount, PaperDecision, PaperEquity, PaperEvent, PaperFill, PaperRun
from app.paper import store
from app.paper.accounts import AJAIB_COSTS, buy_with_cash
from app.paper.config import RunConfig
from app.paper.engine import PaperEngine
from app.paper.prices import market_ids, mid_price, to_decimal
from app.paper.runs import RunError, abort_run, accept_code, create_run, freeze_run, store_selection
from app.paper.universe import Candidate, RawSource, Selection, SelectionConfig
from app.repositories.market import MarketRef, ensure_fx_market
from app.services.paper import _new_trades
from tests.integration import test_paper_verify as market
from tests.integration.test_paper_verify import ASSETS, T0, T_END, drive, jump

pytestmark = pytest.mark.integration
MINUTE = timedelta(minutes=1)
# Fixtures of the shared synthetic market (pytest finds fixtures by name in this module).
prepared = market.prepared
clean_paper_tables = market.clean_paper_tables


async def count(sessions: async_sessionmaker[AsyncSession], model: type) -> int:
    async with sessions() as session:
        return int((await session.execute(select(func.count()).select_from(model))).scalar_one())


async def test_start_buys_every_sleeve_at_the_next_minute_open(
    sessions: async_sessionmaker[AsyncSession], prepared: uuid.UUID
) -> None:
    clock = FakeClock(T0 + timedelta(seconds=5))
    paper = PaperEngine(sessions, clock)
    assert await paper.step() == []  # start: accounts and initial decisions; the fill minute has not closed
    clock.advance(150)
    notices = await paper.step()
    assert [n.kind for n in notices] == ["started"]  # one message lists the five buys
    async with sessions() as session:
        accounts = {a.code: a for a in await store.accounts(session, prepared)}
        fills = await store.run_fills(session, prepared)
        ids = await market_ids(session, list(ASSETS))
    assert sorted(accounts) == sorted(
        ["utama", "bh_ew5", "bh_btc", "bh_eth", "bh_sol", "bh_bnb", "bh_xrp", "kas"]
    )
    assert len(fills) == 5 + 5 + 5  # utama, bh_ew5, one sleeve per single-asset benchmark
    assert {f.fill_time for f in fills} == {T0 + MINUTE}
    btc = next(f for f in fills if f.account_id == accounts["utama"].id and f.asset == "BTC")
    async with sessions() as session:
        row = (
            await session.execute(
                text(
                    "SELECT c.open AS usdt, f.open AS rate FROM candles c "
                    "JOIN candles f ON f.open_time = c.open_time AND f.timeframe = '1m' "
                    "AND f.market_id = (SELECT id FROM markets WHERE exchange_symbol = 'USDTIDR') "
                    "WHERE c.market_id = :m AND c.timeframe = '1m' AND c.open_time = :t"
                ),
                {"m": ids["BTC"].usdt, "t": T0 + MINUTE},
            )
        ).one()
    mid = mid_price(to_decimal(row.usdt), to_decimal(row.rate))
    assert btc.mid_price_idr == mid
    expected = buy_with_cash(Decimal("100000.00"), mid, AJAIB_COSTS)
    assert (btc.quantity, btc.fee_idr, btc.cash_after_idr) == (
        expected.quantity,
        expected.fee_idr,
        Decimal("0.00"),
    )
    async with sessions() as session:
        first = (await session.execute(select(PaperEquity).where(PaperEquity.ts == T0))).scalars().all()
    assert {e.market_value_idr for e in first} == {Decimal("500000.00")}  # before the fills: all cash


async def test_a_restart_repeats_nothing(
    sessions: async_sessionmaker[AsyncSession], prepared: uuid.UUID
) -> None:
    clock = FakeClock(T0 + timedelta(seconds=5))
    await drive(PaperEngine(sessions, clock), clock, T0 + timedelta(hours=9))
    counts = [await count(sessions, m) for m in (PaperDecision, PaperFill, PaperEquity, PaperEvent)]
    again = PaperEngine(sessions, clock)  # a new process at the same moment
    await again.step()
    await again.step()
    assert [await count(sessions, m) for m in (PaperDecision, PaperFill, PaperEquity, PaperEvent)] == counts


async def test_x2_exits_after_the_drop_and_holds_before(
    sessions: async_sessionmaker[AsyncSession], prepared: uuid.UUID
) -> None:
    clock = FakeClock(T0 + timedelta(seconds=5))
    await drive(PaperEngine(sessions, clock), clock, T0 + timedelta(hours=9))
    async with sessions() as session:
        utama = next(a for a in await store.accounts(session, prepared) if a.code == "utama")
        decisions = await store.decisions(session, prepared, account_id=utama.id)
    by_time: dict[datetime, set[str]] = {}
    for d in decisions:
        by_time.setdefault(d.decision_time, set()).add(d.action)
    assert by_time[T0 + timedelta(hours=4)] == {"hold"}
    assert by_time[T0 + timedelta(hours=8)] == {"exit"}
    exits = [d for d in decisions if d.action == "exit"]
    assert {d.reasons[0] for d in exits} == {"X2"}
    assert all(d.data_cutoff is not None and d.data_cutoff < d.decision_time for d in exits)
    async with sessions() as session:
        trades = await _new_trades(session, prepared, None)
    assert [(row.side, row.asset) for row, _, _ in trades] == [("sell", a) for a in sorted(ASSETS)]
    assert all(entry is not None for _, _, entry in trades)  # the round trip of each sale is known
    row, _, _ = trades[2]
    cursor = {"created_at": row.created_at.isoformat(), "id": str(row.id)}
    async with sessions() as session:
        rest = await _new_trades(session, prepared, cursor)
    assert [r.asset for r, _, _ in rest] == [r.asset for r, _, _ in trades[3:]]


async def test_downtime_supersedes_old_decisions_and_fills_at_the_processing_price(
    sessions: async_sessionmaker[AsyncSession], prepared: uuid.UUID
) -> None:
    clock = FakeClock(T0 + timedelta(seconds=5))
    paper = PaperEngine(sessions, clock)
    await drive(paper, clock, T0 + timedelta(minutes=5))
    back = T0 + timedelta(hours=9, minutes=17, seconds=3)  # down from T0 + 5 min to here
    jump(clock, back)
    await paper.step()
    clock.advance(120)
    await paper.step()
    async with sessions() as session:
        utama = next(a for a in await store.accounts(session, prepared) if a.code == "utama")
        decisions = await store.decisions(session, prepared, account_id=utama.id)
        fills = await store.fills(session, utama.id)
    at_4h = [d for d in decisions if d.decision_time == T0 + timedelta(hours=4)]
    at_8h = [d for d in decisions if d.decision_time == T0 + timedelta(hours=8)]
    assert {(d.action, d.reasons[0]) for d in at_4h} == {("skip", "superseded")}
    assert {d.action for d in at_8h} == {"exit"}
    assert all(d.late_s > 3600 for d in at_8h)
    sells = [f for f in fills if f.side == "sell"]
    assert {f.fill_time for f in sells} == {
        back.replace(second=0) + MINUTE
    }  # the price when it was processed


async def test_a_changed_hash_blocks_the_engine_and_is_reported_once(
    sessions: async_sessionmaker[AsyncSession], prepared: uuid.UUID
) -> None:
    async with sessions() as session, session.begin():
        await session.execute(update(PaperRun).where(PaperRun.id == prepared).values(code_sha256="0" * 64))
    clock = FakeClock(T0 + timedelta(seconds=5))
    paper = PaperEngine(sessions, clock)
    first = await paper.step()
    assert [(n.kind, n.data["reason"]) for n in first] == [("incident", "frozen_hash_mismatch")]
    clock.advance(600)
    assert await paper.step() == []
    assert await count(sessions, PaperDecision) == 0
    assert await count(sessions, PaperAccount) == 0


async def test_the_service_role_cannot_change_the_audit_tables(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    async with sessions() as session:
        role = (
            await session.execute(text("SELECT 1 FROM pg_roles WHERE rolname = 'crypto_intel_app'"))
        ).first()
        if role is None:
            pytest.skip("no application role in this database")
        rights = {}
        for table in (
            "paper_decisions",
            "paper_fills",
            "paper_equity",
            "paper_events",
            "paper_universe_sources",
        ):
            rights[table] = (
                await session.execute(
                    text(
                        "SELECT has_table_privilege('crypto_intel_app', :t, 'INSERT'), "
                        "has_table_privilege('crypto_intel_app', :t, 'UPDATE'), "
                        "has_table_privilege('crypto_intel_app', :t, 'DELETE')"
                    ),
                    {"t": table},
                )
            ).one()
        runs = (
            await session.execute(
                text("SELECT has_table_privilege('crypto_intel_app', 'paper_runs', 'UPDATE')")
            )
        ).scalar_one()
    assert all(tuple(r) == (True, False, False) for r in rights.values()), rights
    assert runs is True  # status moves draft -> frozen -> running -> closed


def selection(assets: tuple[str, ...]) -> Selection:
    now = datetime(2026, 12, 18, tzinfo=UTC)
    source = RawSource(
        "coingecko.markets", "https://api.coingecko.com/api/v3/coins/markets", 200, now, "[]", "0" * 64
    )
    candidates = [
        Candidate(i + 1, a, a.lower(), a, 1e9, f"{a}USDT", 5e7, "TRADING", f"{a}IDR", None, "selected")
        for i, a in enumerate(assets)
    ]
    return Selection(list(assets), candidates, [source], SelectionConfig(), now)


async def test_run_life_cycle(sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]) -> None:
    now = datetime(2026, 12, 18, 1, tzinfo=UTC)
    t0 = datetime(2026, 12, 19, tzinfo=UTC)
    async with sessions() as session, session.begin():
        with pytest.raises(RunError, match="candle close"):
            await create_run(session, code="x", t0=t0 + timedelta(hours=1), now=now)
        with pytest.raises(RunError, match="future"):
            await create_run(session, code="x", t0=now - timedelta(hours=1), now=now)
        run = await create_run(session, code="ptv-test", t0=t0, now=now)
        with pytest.raises(RunError, match="paper-select"):
            await freeze_run(session, run, now=now)
        await store_selection(session, run, selection(ASSETS), now=now)
        with pytest.raises(RunError, match="USDTIDR"):
            await freeze_run(session, run, now=now)
        await ensure_fx_market(session)
        hashes = await freeze_run(session, run, now=now)
        assert run.status == "frozen"
        assert run.assets == list(ASSETS)
        assert hashes["config_sha256"] == run.config_sha256
        assert RunConfig.from_dict(run.config).assets == ASSETS
        with pytest.raises(RunError, match="has not changed"):
            await accept_code(session, run, reason="x", approved_by="Edwin", now=now)
        with pytest.raises(RunError, match="another forward run"):
            await create_run(session, code="second", t0=t0 + timedelta(days=1), now=now)
        await abort_run(session, run, reason="test", now=now)
    async with sessions() as session:
        kinds = [e.kind for e in await store.events(session, run.id)]
        sources = (await session.execute(text("SELECT count(*) FROM paper_universe_sources"))).scalar_one()
    assert kinds == ["created", "selection", "frozen", "aborted"]
    assert sources == 1


async def test_the_run_closes_with_final_values(
    sessions: async_sessionmaker[AsyncSession], prepared: uuid.UUID
) -> None:
    clock = FakeClock(T0 + timedelta(seconds=5))
    await drive(PaperEngine(sessions, clock), clock, T_END + timedelta(minutes=31))
    async with sessions() as session:
        run = await session.get(PaperRun, prepared)
        accounts = await store.accounts(session, prepared)
        last = {a.code: (await store.equity(session, a.id))[-1] for a in accounts}
    assert run is not None
    assert run.status == "closed"
    assert {e.ts for e in last.values()} == {T_END}
    assert last["kas"].liquidation_value_idr == Decimal("500000.00")

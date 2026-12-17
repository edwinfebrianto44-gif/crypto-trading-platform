"""Portfolio commands end to end through the bot poller, against the real database and Redis.

Covers recording, the quantity question, sales and their P/L, rejection of impossible sales, the undo and
confirmation buttons, void, /lengkapi, notes, history, and redelivery without double transactions.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from redis.asyncio import Redis
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.bus import StreamPublisher
from app.core.clock import FakeClock
from app.models import (
    BotState,
    FxRate,
    PendingAction,
    PortfolioNote,
    PortfolioPosition,
    PortfolioPrice,
    PortfolioSnapshot,
    PortfolioTransaction,
    TelegramUpdate,
)
from app.notifier.messages import NotificationKind, NotificationRequest
from app.portfolio.bot import PortfolioCommands
from app.portfolio.parser import Trade
from app.portfolio.prices import Rate, RateSource
from app.telegram.poller import UpdatePoller
from app.telegram.router import CommandRateLimiter, reply_event_id
from tests.integration.test_bot_flow import BOT_ID, OWNER, FakeTelegram, message, outbox

pytestmark = pytest.mark.integration
D = Decimal


class FakeButtons:
    def __init__(self) -> None:
        self.answers: list[tuple[str, str]] = []
        self.edits: list[tuple[int, list[list[tuple[str, str]]]]] = []

    async def answer_callback_query(self, callback_id: str, text: str = "") -> None:
        self.answers.append((callback_id, text))

    async def edit_message_buttons(self, chat_id: int, message_id: int, buttons: Any) -> None:
        self.edits.append((message_id, [list(row) for row in buttons]))


def press(update_id: int, data: str, *, message_id: int = 900) -> dict[str, Any]:
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"cb-{update_id}",
            "from": {"id": OWNER},
            "data": data,
            "message": {"message_id": message_id, "chat": {"id": OWNER, "type": "private"}},
        },
    }


class Bot:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        redis: Redis,
        clock: FakeClock,
        rates: RateSource | None = None,
        **commands: Any,
    ) -> None:
        self.redis = redis
        self.source = FakeTelegram([])
        self.buttons = FakeButtons()
        self.next_id = 100
        self.rates = rates
        self.commands = commands  # extra PortfolioCommands arguments (watchlist, nl_parse)
        self.poller = self.make_poller(sessions, clock)

    def make_poller(self, sessions: async_sessionmaker[AsyncSession], clock: FakeClock) -> UpdatePoller:
        async def no_status() -> dict[str, Any]:
            return {}

        return UpdatePoller(
            source=self.source,
            sessions=sessions,
            publisher=StreamPublisher(self.redis),
            clock=clock,
            bot_id=BOT_ID,
            bot_username="cnyocrypto_bot",
            chat_id=OWNER,
            allowed_users=frozenset({OWNER}),
            limiter=CommandRateLimiter(1000, clock),
            status=no_status,
            poll_timeout_s=1,
            max_text_chars=1000,
            reply_ttl_s=900,
            portfolio=PortfolioCommands(sessions=sessions, clock=clock, rates=self.rates, **self.commands),
            buttons=self.buttons,
        )

    async def send(self, text: str) -> NotificationRequest:
        self.next_id += 1
        return await self.deliver(message(self.next_id, text))

    async def tap(self, button: dict[str, str]) -> NotificationRequest:
        self.next_id += 1
        return await self.deliver(press(self.next_id, button["data"]))

    async def deliver(self, raw: dict[str, Any]) -> NotificationRequest:
        self.source.reset_ids([raw])
        await self.poller.poll_once()
        wanted = reply_event_id(BOT_ID, raw["update_id"])
        replies = [e for e in await outbox(self.redis) if e.event_id == wanted]
        assert replies, f"no reply for update {raw['update_id']}"
        return NotificationRequest.model_validate(replies[-1].payload)


def buttons(reply: NotificationRequest) -> dict[str, dict[str, str]]:
    return {b.text: {"data": b.data} for row in reply.buttons for b in row}


async def transactions(sessions: async_sessionmaker[AsyncSession]) -> list[PortfolioTransaction]:
    async with sessions() as session:
        return list(
            (await session.execute(select(PortfolioTransaction).order_by(PortfolioTransaction.seq))).scalars()
        )


async def position(sessions: async_sessionmaker[AsyncSession], asset: str = "BTC") -> PortfolioPosition:
    async with sessions() as session:
        query = select(PortfolioPosition).where(PortfolioPosition.asset_symbol == asset)
        return (await session.execute(query)).scalar_one()


@pytest.fixture
def bot(sessions: async_sessionmaker[AsyncSession], redis_client: Redis, clock: FakeClock) -> Bot:
    return Bot(sessions, redis_client, clock)


async def test_buy_question_answer_and_partial_sale(
    bot: Bot, sessions: async_sessionmaker[AsyncSession], markets: Any
) -> None:
    reply = await bot.send("/beli BTC 10000")
    assert reply.kind is NotificationKind.REPLY_PORTFOLIO_RECORDED
    assert reply.data["tx"]["seq"] == 1
    assert reply.data["asks_quantity"] is True
    assert reply.data["known_asset"] is True
    assert set(buttons(reply)) == {"↩️ Batalkan", "Lewati"}
    (tx,) = await transactions(sessions)
    assert (tx.status, tx.cash_idr, tx.quantity, tx.parse_method) == (
        "incomplete",
        D("10000.00"),
        None,
        "command",
    )
    assert tx.idempotency_key == f"tg:{OWNER}:{bot.next_id + 500}"

    answered = await bot.send("0,00000667")
    assert answered.kind is NotificationKind.REPLY_PORTFOLIO_DONE
    assert answered.data["action"] == "completed"
    (tx,) = await transactions(sessions)
    assert (tx.status, tx.quantity, tx.quantity_source) == ("complete", D("0.00000667"), "user")
    async with sessions() as session:
        notes = (await session.execute(select(PortfolioNote.kind))).scalars().all()
    assert notes == ["revision"]

    sale = await bot.send("/jual BTC 50% terima=6000")
    assert sale.data["sale"]["realized_idr"] == "1000.00"
    held = await position(sessions)
    assert (held.quantity, held.cost_basis_idr, held.realized_pnl_idr) == (
        D("0.000003335000000000"),
        D("5000.00"),
        D("1000.00"),
    )
    assert held.status == "open"


async def test_impossible_sales_are_rejected_and_nothing_is_stored(
    bot: Bot, sessions: async_sessionmaker[AsyncSession]
) -> None:
    await bot.send("/beli BTC 10000 qty=0,0001")
    rejected = await bot.send("/jual BTC 0,5 terima=1000")
    assert rejected.kind is NotificationKind.REPLY_PORTFOLIO_PROBLEM
    assert rejected.data["reason"] == "exceeds_balance"
    nothing = await bot.send("/jual ETH 50% terima=1000")
    assert nothing.data["reason"] == "no_position"
    assert [t.side for t in await transactions(sessions)] == ["buy"]


async def test_undo_button_voids_once_and_then_expires(
    bot: Bot, sessions: async_sessionmaker[AsyncSession], clock: FakeClock
) -> None:
    recorded = await bot.send("/beli BTC 10000 qty=0,0001")
    assert set(buttons(recorded)) == {"↩️ Batalkan"}
    undo = buttons(recorded)["↩️ Batalkan"]
    undone = await bot.tap(undo)
    assert undone.data["action"] == "undone"
    (tx,) = await transactions(sessions)
    assert tx.status == "voided"
    assert (await position(sessions)).status == "closed"
    assert bot.buttons.answers[-1][1] == "Transaksi dibatalkan"
    assert bot.buttons.edits[-1] == (900, [])
    again = await bot.tap(undo)
    assert again.data["action"] == "stale"

    late = await bot.send("/beli BTC 20000 qty=0,0002")
    clock.advance(601)
    expired = await bot.tap(buttons(late)["↩️ Batalkan"])
    assert expired.data["action"] == "expired"
    assert [t.status for t in await transactions(sessions)] == ["voided", "complete"]


async def test_sentences_need_confirmation(
    bot: Bot, sessions: async_sessionmaker[AsyncSession], markets: Any
) -> None:
    asked = await bot.send("Saya membeli ETH Rp25.000")
    assert asked.kind is NotificationKind.REPLY_PORTFOLIO_CONFIRM
    assert await transactions(sessions) == []
    cancel = await bot.tap(buttons(asked)["❌ Batal"])
    assert cancel.data["action"] == "record_cancelled"
    assert await transactions(sessions) == []

    asked = await bot.send("beli eth 25rb di harga 52jt")
    confirm = buttons(asked)["✅ Konfirmasi"]
    recorded = await bot.tap(confirm)
    assert recorded.kind is NotificationKind.REPLY_PORTFOLIO_RECORDED
    (tx,) = await transactions(sessions)
    assert (tx.asset_symbol, tx.cash_idr, tx.price_idr, tx.parse_method) == (
        "ETH",
        D("25000.00"),
        D("52000000.0000000000"),
        "pattern",
    )
    assert tx.quantity_source == "estimated_from_price"
    assert tx.idempotency_key.startswith("pa:")
    assert (await bot.tap(confirm)).data["action"] == "stale"
    assert len(await transactions(sessions)) == 1


async def test_a_sentence_read_by_the_llm_fallback_is_confirmed_and_marked_llm(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, clock: FakeClock, markets: Any
) -> None:
    read: list[str] = []

    async def nl_parse(text: str, known_assets: frozenset[str]) -> Trade:
        read.append(text)
        return Trade(side="buy", asset="ETH", cash_idr=D("25000"), price_idr=D("52000000"))

    bot = Bot(sessions, redis_client, clock, nl_parse=nl_parse)
    asked = await bot.send("tolong ingat yang tadi pagi ya")
    assert read == ["tolong ingat yang tadi pagi ya"]
    assert asked.kind is NotificationKind.REPLY_PORTFOLIO_CONFIRM
    assert await transactions(sessions) == []
    recorded = await bot.tap(buttons(asked)["✅ Konfirmasi"])
    assert recorded.kind is NotificationKind.REPLY_PORTFOLIO_RECORDED
    (tx,) = await transactions(sessions)
    assert (tx.asset_symbol, tx.cash_idr, tx.parse_method) == ("ETH", D("25000.00"), "llm")


async def test_watchlist_command_is_answered_when_the_handler_is_given(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, clock: FakeClock, markets: Any
) -> None:
    from app.universe.commands import WatchlistCommands

    bot = Bot(sessions, redis_client, clock, watchlist=WatchlistCommands(seed=frozenset({"BTC", "ETH"})))
    reply = await bot.send("/watchlist")
    assert reply.kind is NotificationKind.REPLY_WATCHLIST
    assert reply.data["action"] == "list"


async def test_void_command_lengkapi_note_history_and_capital(
    bot: Bot, sessions: async_sessionmaker[AsyncSession]
) -> None:
    await bot.send("/beli BTC 10000 qty=0,0001")
    await bot.send("/beli BTC 30000")
    asked = await bot.send("/hapus_transaksi 2")
    assert asked.kind is NotificationKind.REPLY_PORTFOLIO_CONFIRM
    assert asked.data["before"]["cost_basis_idr"] == "40000.00"
    assert asked.data["after"]["cost_basis_idr"] == "10000.00"
    voided = await bot.tap(buttons(asked)["✅ Ya, void"])
    assert voided.data["action"] == "voided"
    assert (await position(sessions)).cost_basis_idr == D("10000.00")

    refused = await bot.send("/lengkapi 1 qty=0,0002")
    assert refused.data["reason"] == "already_set"
    done = await bot.send("/lengkapi 1 fee=25")
    assert done.data["action"] == "completed"
    assert (await transactions(sessions))[0].fee_idr == D("25.00")

    note = await bot.send("/catat BTC tetap hold sampai support 1,45 M")
    assert note.data["action"] == "note_saved"

    history = await bot.send("/riwayat")
    assert [row["seq"] for row in history.data["rows"]] == [2, 1]
    capital = await bot.send("/modal")
    assert capital.kind is NotificationKind.REPLY_PORTFOLIO_POSITIONS
    assert [p["cost_basis_idr"] for p in capital.data["positions"]] == ["10000.00"]
    simulation = await bot.send("/modal sim")
    assert simulation.data["positions"] == []


async def test_a_redelivered_command_is_recorded_once_and_answered_once(
    bot: Bot, sessions: async_sessionmaker[AsyncSession], redis_client: Redis, clock: FakeClock
) -> None:
    raw = message(500, "/beli BTC 10000")
    await bot.deliver(raw)
    # Crash after the change was committed, before the update and offset were stored: Telegram sends it again.
    async with sessions() as session, session.begin():
        await session.execute(update(TelegramUpdate).values(status="received"))
        await session.execute(delete(BotState))
    restarted = Bot(sessions, redis_client, clock)
    second = await restarted.deliver(raw)
    assert second.data["tx"]["seq"] == 1
    assert len(await transactions(sessions)) == 1
    async with sessions() as session:
        pending = (await session.execute(select(func.count()).select_from(PendingAction))).scalar_one()
    assert pending == 2  # one undo button and one question, not duplicated
    replies = [e for e in await outbox(redis_client) if e.event_id == reply_event_id(BOT_ID, 500)]
    assert len(replies) == 2
    assert replies[0].event_id == replies[1].event_id  # the notifier sends it once


async def test_a_new_command_cancels_the_open_question(
    bot: Bot, sessions: async_sessionmaker[AsyncSession]
) -> None:
    await bot.send("/beli BTC 10000")
    history = await bot.send("/riwayat")
    assert history.data["cancelled_question"] == [1]
    # The number is no longer an answer, so it is read as an unclear sentence.
    reply = await bot.send("0,0001")
    assert reply.kind is NotificationKind.REPLY_HELP
    (tx,) = await transactions(sessions)
    assert tx.quantity is None


async def test_skipping_the_question_keeps_the_undo_button(bot: Bot) -> None:
    recorded = await bot.send("/beli BTC 10000")
    skipped = await bot.tap(buttons(recorded)["Lewati"])
    assert skipped.data == {"action": "question_skipped", "seq": 1}
    message_id, keyboard = bot.buttons.edits[-1]
    assert [label for label, _ in keyboard[0]] == ["↩️ Batalkan"]
    assert bot.buttons.answers[-1][1] == "Dilewati"
    assert message_id == 900


class FakeRates:
    def __init__(self, clock: FakeClock, rate: str) -> None:
        self.clock = clock
        self.rate = Decimal(rate)
        self.calls = 0

    async def usdt_idr(self) -> Rate | None:
        self.calls += 1
        return Rate(self.rate, self.clock.now(), self.rate - 1, self.rate + 1)


async def _candle(
    sessions: async_sessionmaker[AsyncSession], exchange: str, symbol: str, close: float, closed_at: Any
) -> None:
    async with sessions() as session, session.begin():
        market_id = (
            await session.execute(
                text("SELECT id FROM markets WHERE exchange = :e AND exchange_symbol = :s"),
                {"e": exchange, "s": symbol},
            )
        ).scalar_one()
        await session.execute(
            text(
                "INSERT INTO candles (market_id, timeframe, open_time, close_time, open, high, low, close, "
                "volume, source) VALUES (:m, '1m', :o, :c, :p, :p, :p, :p, 1, 'rest')"
            ),
            {"m": market_id, "o": closed_at - timedelta(minutes=1), "c": closed_at, "p": close},
        )


async def test_portfolio_values_positions_and_keeps_the_prices_used(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, clock: FakeClock, markets: Any
) -> None:
    rates = FakeRates(clock, "18414")
    bot = Bot(sessions, redis_client, clock, rates=rates)
    await bot.send("/beli BTC 10000 qty=0,00000667")
    await bot.send("/beli ETH 25000")
    await _candle(sessions, "indodax", "BTCIDR", 1_535_000_000, clock.now() - timedelta(seconds=35))
    await _candle(sessions, "binance", "BTCUSDT", 83_400, clock.now() - timedelta(seconds=10))

    reply = await bot.send("/portfolio")
    assert reply.kind is NotificationKind.REPLY_PORTFOLIO_POSITIONS
    btc = reply.data["valuations"]["BTC"]
    assert (btc["primary"], btc["value_idr"], btc["unrealized_idr"]) == ("IDX", "10238.45", "238.45")
    assert btc["prices"]["BUSD"]["price_idr"] == "1535727600"
    assert btc["idx_vs_busd_pct"] == "-0.0474"
    eth = reply.data["valuations"]["ETH"]
    assert (eth["primary"], eth["value_idr"]) == (None, None)
    assert reply.data["usdt_idr"] == "18414"

    again = await bot.send("/profit")
    assert again.data["valuations"]["BTC"]["value_idr"] == "10238.45"
    assert rates.calls == 1  # a quote younger than a minute is reused

    async with sessions() as session:
        prices = (
            (await session.execute(select(PortfolioPrice.ref).order_by(PortfolioPrice.ref))).scalars().all()
        )
        snapshot = (await session.execute(select(PortfolioSnapshot))).scalars().first()
        fx = (await session.execute(select(func.count()).select_from(FxRate))).scalar_one()
    assert prices == ["BUSD", "BUSD", "IDX", "IDX"]
    assert snapshot is not None
    # ETH has no value, so there is no portfolio total; the BTC value is kept per asset.
    assert (snapshot.market_value_idr, snapshot.cost_basis_idr, snapshot.is_complete) == (
        None,
        Decimal("35000.00"),
        False,
    )
    assert {p["asset"]: p["value_idr"] for p in snapshot.positions} == {"BTC": "10238.45", "ETH": None}
    assert fx == 1

    # /detail keeps the prices it used but no portfolio snapshot.
    async def counts() -> tuple[int, int]:
        async with sessions() as session:
            snapshots = await session.execute(select(func.count()).select_from(PortfolioSnapshot))
            used = await session.execute(select(func.count()).select_from(PortfolioPrice))
            return snapshots.scalar_one(), used.scalar_one()

    before = await counts()
    clock.advance(5)
    await bot.send("/detail BTC")
    after = await counts()
    assert after[0] == before[0]
    assert after[1] > before[1]


async def test_stale_or_missing_prices_are_labelled(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, clock: FakeClock, markets: Any
) -> None:
    bot = Bot(sessions, redis_client, clock)  # no USDT/IDR source: BUSD is not available
    await bot.send("/beli BTC 10000 qty=0,00000667")
    await _candle(sessions, "indodax", "BTCIDR", 1_500_000_000, clock.now() - timedelta(seconds=900))
    reply = await bot.send("/detail BTC")
    btc = reply.data["valuations"]["BTC"]
    assert btc["primary"] == "IDX"
    assert btc["prices"]["IDX"]["stale"] is True
    assert reply.data["usdt_idr"] is None
    await bot.send("/beli SOL 20000 qty=0,01")
    portfolio = await bot.send("/portfolio")
    assert portfolio.data["valuations"]["SOL"]["primary"] is None

"""Free-text fallback (M11): off unless ``BOT_NL_LLM_FALLBACK`` and a key are set; Gemini's reading goes
through the portfolio parser's validators and returns the parser's own types."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import pytest
from pydantic import SecretStr

from app.core.clock import FakeClock
from app.core.config import BotSettings, LlmSettings
from app.llm.nl_parse import ParseResult, fallback_enabled, intent_from_parse, parse_sentence
from app.llm.schemas import SentenceParse
from app.portfolio.parser import REAL, SIMULATION, History, Problem, Summary, Trade, parse_text
from tests.unit.test_llm_budget import row
from tests.unit.test_llm_gemini import (
    KEY,
    NOW,
    CallLog,
    FakeGemini,
    make_budget,
    make_client,
    reply_error,
    reply_ok,
)

KNOWN = frozenset({"BTC", "ETH", "SOL", "USDT", "PEPE"})


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW)


async def ask(
    clock: FakeClock, text: str, reading: dict[str, Any] | str, log: CallLog | None = None
) -> ParseResult:
    log = log or CallLog(clock)
    answer = reading if isinstance(reading, str) else json.dumps(reading)
    fake = FakeGemini(clock, [reply_ok(answer)])
    async with fake.http() as http:
        return await parse_sentence(
            make_client(http, clock), make_budget(clock, log), text, known_assets=KNOWN, record=log.record
        )


# --- off by default -------------------------------------------------------------------------------------


def test_the_fallback_needs_the_bot_setting_and_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BOT_NL_LLM_FALLBACK", raising=False)
    key = LlmSettings(api_key=SecretStr(KEY))
    no_key = LlmSettings(api_key=None)
    assert BotSettings().nl_llm_fallback is False
    assert fallback_enabled(BotSettings(), key) is False
    assert fallback_enabled(BotSettings(nl_llm_fallback=True), no_key) is False
    assert fallback_enabled(BotSettings(nl_llm_fallback=False), key) is False
    assert fallback_enabled(BotSettings(nl_llm_fallback=True), key) is True


def test_the_setting_is_read_from_bot_nl_llm_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_NL_LLM_FALLBACK", "true")
    assert fallback_enabled(BotSettings(), LlmSettings(api_key=SecretStr(KEY))) is True


# --- parser types ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "reading", "expected"),
    [
        (
            "tadi aku borong btc 25rb",
            {"intent": "buy", "asset": "btc", "amount_idr": "25rb"},
            Trade(side="buy", asset="BTC", portfolio=REAL, cash_idr=Decimal(25000)),
        ),
        (
            "kemarin serok bitcoin Rp 1,5jt dapet 0,0012 di harga 1,2M",
            {
                "intent": "buy",
                "asset": "bitcoin",
                "amount_idr": "Rp 1,5jt",
                "quantity": "0,0012",
                "price_idr": "1,2M",
            },
            Trade(
                side="buy",
                asset="BTC",
                cash_idr=Decimal(1_500_000),
                quantity=Decimal("0.0012"),
                price_idr=Decimal(1_200_000_000),
            ),
        ),
        (
            "udah lepas setengah eth sim, dapat 2jt",
            {"intent": "sell", "asset": "eth", "fraction": "setengah", "received_idr": "2jt"},
            Trade(
                side="sell",
                asset="ETH",
                portfolio=SIMULATION,
                cash_idr=Decimal(2_000_000),
                sell_fraction=Decimal("0.5"),
            ),
        ),
        (
            "cairkan 0,25 sol",
            {"intent": "sell", "asset": "sol", "quantity": "0,25"},
            Trade(side="sell", asset="SOL", quantity=Decimal("0.25")),
        ),
        ("total cuan aku gimana sekarang", {"intent": "profit"}, Summary("profit", REAL)),
        ("lihat aset simulasi dong", {"intent": "portfolio"}, Summary("portfolio", SIMULATION)),
        ("duit yang udah masuk berapa", {"intent": "modal"}, Summary("modal", REAL)),
        ("pepe aku gimana kabarnya", {"intent": "detail", "asset": "pepe"}, Summary("detail", REAL, "PEPE")),
        ("transaksi eth kemarin apa aja", {"intent": "history", "asset": "eth"}, History(asset="ETH")),
        ("beli btc dong", {"intent": "buy", "asset": "btc"}, Problem("ask_buy_amount", {"asset": "BTC"})),
        (
            "jual sebagian eth",
            {"intent": "sell", "asset": "eth", "fraction": "sebagian"},
            Problem("ask_sell_amount", {"asset": "ETH"}),
        ),
        ("halo apa kabar", {"intent": "unknown"}, None),
    ],
)
async def test_readings_become_parser_results(
    clock: FakeClock, text: str, reading: dict[str, Any], expected: ParseResult
) -> None:
    assert await ask(clock, text, reading) == expected


@pytest.mark.parametrize(
    ("text", "reading"),
    [
        # A number the message does not contain is a guess.
        ("borong btc 25rb", {"intent": "buy", "asset": "btc", "amount_idr": "50rb"}),
        ("borong btc 25rb", {"intent": "buy", "asset": "btc", "amount_idr": "25rb", "price_idr": "1M"}),
        # An asset the message does not name, or one nobody knows.
        ("borong btc 25rb", {"intent": "buy", "asset": "eth", "amount_idr": "25rb"}),
        ("borong shib 25rb", {"intent": "buy", "asset": "shib", "amount_idr": "25rb"}),
        ("borong 25rb", {"intent": "buy", "amount_idr": "25rb"}),
        ("detail dong", {"intent": "detail"}),
        # Fields of the other side, or two sell amounts.
        (
            "borong btc 25rb setengah",
            {"intent": "buy", "asset": "btc", "amount_idr": "25rb", "fraction": "setengah"},
        ),
        ("lepas btc 25rb", {"intent": "sell", "asset": "btc", "amount_idr": "25rb"}),
        (
            "lepas btc setengah 0,5",
            {"intent": "sell", "asset": "btc", "fraction": "setengah", "quantity": "0,5"},
        ),
        # Spans the validators refuse.
        ("borong btc banyak", {"intent": "buy", "asset": "btc", "amount_idr": "banyak"}),
        ("lepas btc 150%", {"intent": "sell", "asset": "btc", "fraction": "150%"}),
    ],
)
async def test_guesses_and_muddled_readings_are_unclear(
    clock: FakeClock, text: str, reading: dict[str, Any]
) -> None:
    assert await ask(clock, text, reading) == Problem("text_unclear")


@pytest.mark.parametrize(
    ("text", "reading"),
    [
        ("beli btc 500rb", {"intent": "buy", "asset": "btc", "amount_idr": "500rb"}),
        (
            "beli eth 2jt harga 52jt",
            {"intent": "buy", "asset": "eth", "amount_idr": "2jt", "price_idr": "52jt"},
        ),
        (
            "jual btc 50% terima 6jt",
            {"intent": "sell", "asset": "btc", "fraction": "50%", "received_idr": "6jt"},
        ),
        ("jual sim sol 0,5", {"intent": "sell", "asset": "sol", "quantity": "0,5"}),
        ("beli btc 1,5", {"intent": "buy", "asset": "btc", "amount_idr": "1,5"}),
        ("beli btc 500", {"intent": "buy", "asset": "btc", "amount_idr": "500"}),
        ("jual eth 1.234", {"intent": "sell", "asset": "eth", "quantity": "1.234"}),
        ("berapa modal saya", {"intent": "modal"}),
        ("portofolio sim", {"intent": "portfolio"}),
    ],
)
def test_the_same_reading_gives_what_the_parser_gives(text: str, reading: dict[str, Any]) -> None:
    expected = parse_text(text, known_assets=KNOWN)
    assert expected is not None
    assert intent_from_parse(SentenceParse.model_validate(reading), text, known_assets=KNOWN) == expected


# --- no answer ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "answer", ["not json", '{"intent": "transfer"}', '{"intent": "buy", "amount_idr": 25000}']
)
async def test_an_invalid_answer_gives_none(clock: FakeClock, answer: str) -> None:
    log = CallLog(clock)
    assert await ask(clock, "borong btc 25rb", answer, log) is None
    assert log.statuses() == ["invalid_output"]


async def test_a_failing_call_gives_none(clock: FakeClock) -> None:
    log = CallLog(clock)
    fake = FakeGemini(clock, [reply_error(503, "UNAVAILABLE")])
    async with fake.http() as http:
        result = await parse_sentence(
            make_client(http, clock),
            make_budget(clock, log),
            "borong btc",
            known_assets=KNOWN,
            record=log.record,
        )
    assert result is None
    assert log.statuses() == ["server_error"] * 3


async def test_the_budget_is_shared_with_the_news_batch(clock: FakeClock) -> None:
    log = CallLog(clock)
    log.rows.append(row(clock.now()))  # a news_batch request used today's only call
    fake = FakeGemini(clock, [reply_ok('{"intent": "profit"}')])
    async with fake.http() as http:
        result = await parse_sentence(
            make_client(http, clock),
            make_budget(clock, log, daily=1),
            "cuan berapa",
            known_assets=KNOWN,
            record=log.record,
        )
    assert result is None
    assert fake.requests == []
    refused = log.rows[-1]
    assert (refused.purpose, refused.status) == ("nl_parse", "budget_exhausted")


async def test_a_busy_minute_budget_answers_none_instead_of_waiting_long(clock: FakeClock) -> None:
    log = CallLog(clock)
    budget = make_budget(clock, log, per_minute=1)
    fake = FakeGemini(clock, [reply_ok('{"intent": "profit"}')])
    async with fake.http() as http:
        client = make_client(http, clock)
        first = await parse_sentence(client, budget, "cuan berapa", known_assets=KNOWN, record=log.record)
        second = await parse_sentence(client, budget, "cuan berapa", known_assets=KNOWN, record=log.record)
    assert (first, second) == (Summary("profit", REAL), None)
    assert len(fake.requests) == 1
    assert log.statuses() == ["ok", "budget_exhausted"]
    assert sum(clock.sleeps) <= 10

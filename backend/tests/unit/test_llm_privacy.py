"""Privacy: only ``id``, ``title`` and ``summary[:300]`` of public news, or the user's own message, reach a
request. Portfolio fields (quantities, prices paid, positions, notes, chat and user ids) travelling in the
same mappings never do, and stored error texts hold neither prompt text nor the key."""

from __future__ import annotations

import json
import random
import string
from decimal import Decimal
from typing import Any

import httpx
import pytest

from app.core.clock import FakeClock
from app.llm.news_batch import classify_batch
from app.llm.nl_parse import parse_sentence
from app.llm.privacy import MAX_SENTENCE_CHARS, news_payload, redact, sentence_payload
from app.llm.schemas import MAX_ERROR_CHARS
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

# Values that exist only in portfolio fields; none may appear in any request.
SENTINELS = (
    "PORTFOLIO-NOTE-SENTINEL-7f3a",
    "0.12345678",
    "52345678.9",
    "987654321",
    "112233445",
    "SECRETPOS",
)


def portfolio_item(item_id: int, **public: Any) -> dict[str, Any]:
    """A news row as a caller might hold it: public fields plus portfolio context it must never send."""
    return {
        "id": item_id,
        "title": f"Exchange halts withdrawals, item {item_id}",
        "summary": "Withdrawals are paused while the exchange investigates.",
        "portfolio_notes": SENTINELS[0],
        "quantity": Decimal(SENTINELS[1]),
        "avg_price_idr": Decimal(SENTINELS[2]),
        "chat_id": int(SENTINELS[3]),
        "user_id": int(SENTINELS[4]),
        "positions": [{"asset": SENTINELS[5], "quantity": Decimal(SENTINELS[1])}],
        "assets": ["BTC"],
        **public,
    }


def request_text(request: httpx.Request) -> str:
    return f"{request.url} {request.content.decode()}"


def sent_items(request: httpx.Request) -> list[dict[str, Any]]:
    body = json.loads(request.content)
    (turn,) = body["contents"]
    items: list[dict[str, Any]] = json.loads(turn["parts"][0]["text"])
    return items


def news_answer(*ids: int) -> str:
    labels = [
        {"id": i, "sentiment": "negative", "impact_hint": "NEGATIVE", "assets": [], "categories": []}
        for i in ids
    ]
    return json.dumps({"items": labels})


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW)


# --- news_payload ---------------------------------------------------------------------------------------


def test_the_payload_holds_only_id_title_and_the_first_300_summary_characters() -> None:
    summary = "a" * 300 + SENTINELS[0]
    payload = news_payload([portfolio_item(1, title="  Bitcoin\n\tETF   approved ", summary=summary)])
    assert payload == [{"id": 1, "title": "Bitcoin ETF approved", "summary": "a" * 300}]
    assert news_payload([{"id": 2}]) == [{"id": 2, "title": "", "summary": ""}]
    assert len(news_payload([{"id": 3, "title": "t" * 400}])[0]["title"]) == 300


@pytest.mark.parametrize(
    "item",
    [
        {"title": "no id"},
        {"id": 0, "title": "x"},
        {"id": -4, "title": "x"},
        {"id": "5", "title": "x"},
        {"id": True, "title": "x"},
        {"id": 6, "title": {"note": SENTINELS[0]}},
        {"id": 7, "title": "x", "summary": [SENTINELS[0]]},
        {"id": 8, "title": Decimal(SENTINELS[1])},
    ],
)
def test_items_without_a_positive_id_or_with_non_text_fields_are_refused(item: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="news"):
        news_payload([item])


def test_random_extra_fields_never_reach_the_payload() -> None:
    rng = random.Random(20261217)
    for index in range(1, 201):
        sentinel = "".join(rng.choices(string.ascii_uppercase, k=12))
        extra = {
            "".join(rng.choices(string.ascii_lowercase + "_", k=rng.randint(3, 12))): rng.choice(
                [sentinel, [sentinel], {"note": sentinel}, Decimal(rng.randint(10**6, 10**9))]
            )
            for _ in range(rng.randint(1, 6))
        }
        item = {**extra, "id": index, "title": f"title {index}", "summary": "s" * rng.randint(0, 600)}
        (row,) = news_payload([item])
        assert set(row) == {"id", "title", "summary"}
        assert len(row["summary"]) <= 300
        assert sentinel not in json.dumps(row)


# --- requests -------------------------------------------------------------------------------------------


async def test_a_news_request_carries_no_portfolio_field(clock: FakeClock) -> None:
    log = CallLog(clock)
    fake = FakeGemini(clock, [reply_ok(news_answer(1, 2, 3))])
    items = [
        portfolio_item(1),
        portfolio_item(2, summary="b" * 300 + " " + SENTINELS[5]),
        portfolio_item(3, title="USDT depeg rumour"),
    ]
    async with fake.http() as http:
        verdicts = await classify_batch(
            make_client(http, clock), make_budget(clock, log), items, record=log.record
        )

    assert sorted(verdicts) == [1, 2, 3]
    (request,) = fake.requests
    text = request_text(request)
    for sentinel in SENTINELS:
        assert sentinel not in text
    assert KEY not in text
    assert {name: value for name, value in request.headers.items() if value == KEY} == {"x-goog-api-key": KEY}
    rows = sent_items(request)
    assert [set(row) for row in rows] == [{"id", "title", "summary"}] * 3
    assert [row["id"] for row in rows] == [1, 2, 3]
    assert all(len(row["summary"]) <= 300 for row in rows)
    assert set(json.loads(request.content)) == {"contents", "generationConfig", "systemInstruction"}


async def test_an_error_echoing_the_prompt_is_stored_without_it(clock: FakeClock) -> None:
    title = "Secretive exchange freezes accounts in Jakarta"
    log = CallLog(clock)
    fake = FakeGemini(clock, [reply_error(400, "INVALID_ARGUMENT", f"cannot read item: {title} (key {KEY})")])
    async with fake.http() as http:
        verdicts = await classify_batch(
            make_client(http, clock), make_budget(clock, log), [{"id": 1, "title": title}], record=log.record
        )
    assert verdicts == {}
    (row,) = log.rows
    assert row.status == "permanent_error"
    assert row.error is not None
    assert title not in row.error
    assert KEY not in row.error
    assert len(row.error) <= MAX_ERROR_CHARS


async def test_a_sentence_request_carries_only_the_message(clock: FakeClock) -> None:
    log = CallLog(clock)
    reading = {"intent": "buy", "asset": "btc", "amount_idr": "25rb"}
    fake = FakeGemini(clock, [reply_ok(json.dumps(reading))])
    known = frozenset({"BTC", "ETH", SENTINELS[5]})
    async with fake.http() as http:
        await parse_sentence(
            make_client(http, clock),
            make_budget(clock, log),
            "  tadi aku   borong btc 25rb  ",
            known_assets=known,
            record=log.record,
        )

    (request,) = fake.requests
    body = json.loads(request.content)
    assert set(body) == {"contents", "generationConfig", "systemInstruction"}
    assert body["contents"] == [{"role": "user", "parts": [{"text": "tadi aku borong btc 25rb"}]}]
    assert SENTINELS[5] not in request_text(request)
    assert "ETH" not in request_text(request)
    (row,) = log.rows
    assert (row.purpose, row.items, row.error) == ("nl_parse", 1, None)


async def test_a_message_over_1000_characters_is_not_sent(clock: FakeClock) -> None:
    log = CallLog(clock)
    fake = FakeGemini(clock, [reply_ok('{"intent": "unknown"}')])
    async with fake.http() as http:
        result = await parse_sentence(
            make_client(http, clock),
            make_budget(clock, log),
            "beli btc " + "x" * MAX_SENTENCE_CHARS,
            known_assets=frozenset({"BTC"}),
            record=log.record,
        )
    assert result is None
    assert fake.requests == []
    assert log.rows == []


def test_sentence_payload_and_redact() -> None:
    assert sentence_payload(" beli\nbtc  25rb ") == "beli btc 25rb"
    assert sentence_payload("   ") is None
    assert sentence_payload("x" * 1000) == "x" * 1000
    assert sentence_payload("x" * 1001) is None
    assert redact(f"bad key {KEY} here", (KEY,)) == "bad key <redacted> here"
    # Short strings are not searched for: they would blank ordinary words.
    assert redact("an error", ("an",)) == "an error"
    assert len(redact("e" * 1000, ())) == MAX_ERROR_CHARS

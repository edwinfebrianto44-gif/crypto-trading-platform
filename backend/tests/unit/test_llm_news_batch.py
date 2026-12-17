"""News batch: Gemini labels for items the rules left open, merged with the rule labels.

The pipeline must give usable labels with the LLM disabled, out of budget or failing; the budget holds per
day and per minute; ``merge_labels`` never produces VERY_* and never removes an asset or a category."""

from __future__ import annotations

import itertools
import json
import random
from collections.abc import Mapping, Sequence
from typing import Any

import httpx
import pytest

from app.core.clock import FakeClock
from app.llm.budget import LlmBudget
from app.llm.gemini import GeminiClient
from app.llm.news_batch import (
    IMPACTS,
    MAX_BATCH,
    RULE_SENTIMENTS,
    VERY_IMPACTS,
    LlmVerdict,
    MergedLabels,
    assessed_by,
    classify_batch,
    classify_items,
    merge_labels,
    needs_llm,
    normalize_symbol,
)
from app.llm.schemas import IMPACT_HINTS, NEWS_CATEGORIES, SENTIMENTS
from tests.unit.test_llm_budget import max_in_window, row
from tests.unit.test_llm_gemini import (
    NOW,
    CallLog,
    FakeGemini,
    Reply,
    fail,
    make_budget,
    make_client,
    reply_error,
    reply_ok,
)
from tests.unit.test_llm_privacy import sent_items

ASSET_POOL = ("BTC", "eth", "$sol", "#usdt", "x", "1234", "bitcoin", "DOGE", "", "a-b", "Z" * 16)


def news(item_id: int, *, assets: Sequence[str] = (), categories: Sequence[str] = ()) -> dict[str, Any]:
    return {
        "id": item_id,
        "title": f"Headline {item_id}",
        "summary": "Body text.",
        "sentiment": "neutral",
        "impact": "NEUTRAL",
        "assets": list(assets),
        "categories": list(categories),
    }


def label(item_id: int, **changes: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": item_id,
        "sentiment": "negative",
        "impact_hint": "NEGATIVE",
        "assets": [],
        "categories": [],
    }
    item.update(changes)
    return item


def labels_for_sent_ids(**changes: Any) -> Reply:
    """Answers every requested id with the same label."""

    def handler(request: httpx.Request) -> httpx.Response:
        labels = [label(item["id"], **changes) for item in sent_items(request)]
        return reply_ok(json.dumps({"items": labels}))(request)

    return handler


def random_labels(rng: random.Random) -> Reply:
    """Any answer the response schema allows, for the requested ids."""

    def handler(request: httpx.Request) -> httpx.Response:
        labels = [
            label(
                item["id"],
                sentiment=rng.choice(SENTIMENTS),
                impact_hint=rng.choice(IMPACT_HINTS),
                assets=rng.sample(ASSET_POOL, rng.randint(0, 4)),
                categories=rng.sample(NEWS_CATEGORIES, rng.randint(0, 3)),
            )
            for item in sent_items(request)
        ]
        return reply_ok(json.dumps({"items": labels}))(request)

    return handler


async def label_items(
    client: GeminiClient | None,
    budget: LlmBudget | None,
    items: Sequence[Mapping[str, Any]],
    log: CallLog,
    *,
    batch_size: int = 25,
) -> dict[int, tuple[MergedLabels, str]]:
    """What a runner does: classify, merge each item with its verdict, set ``assessed_by``."""
    verdicts = await classify_items(client, budget, items, record=log.record, batch_size=batch_size)
    result: dict[int, tuple[MergedLabels, str]] = {}
    for item in items:
        verdict = verdicts.get(item["id"])
        merged = merge_labels(
            sentiment=item["sentiment"],
            impact=item["impact"],
            assets=item["assets"],
            categories=item["categories"],
            verdict=verdict,
        )
        result[item["id"]] = (merged, assessed_by(verdict))
    return result


def rule_labels(item: Mapping[str, Any]) -> MergedLabels:
    return MergedLabels(
        sentiment=item["sentiment"],
        impact=item["impact"],
        assets=tuple(item["assets"]),
        categories=tuple(item["categories"]),
    )


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW)


# --- classify_batch -------------------------------------------------------------------------------------


async def test_verdicts_add_known_normalized_assets_and_new_categories(clock: FakeClock) -> None:
    log = CallLog(clock)
    answer = {
        "items": [
            label(1, assets=["btc", "$ETH", "eth", "bitcoin", "x"], categories=["security_exploits"]),
            label(2, sentiment="positive", impact_hint="POSITIVE", categories=["etf_institutional_adoption"]),
            label(99),  # not requested: ignored
        ]
    }
    fake = FakeGemini(clock, [reply_ok(json.dumps(answer))])
    items = [news(1, assets=["BTC"], categories=["security_exploits"]), news(2), news(3)]
    async with fake.http() as http:
        verdicts = await classify_batch(
            make_client(http, clock),
            make_budget(clock, log),
            items,
            record=log.record,
            known_assets=frozenset({"BTC", "ETH", "SOL"}),
        )
    assert verdicts == {
        1: LlmVerdict(id=1, sentiment="negative", impact_hint="NEGATIVE", assets_added=("ETH",)),
        2: LlmVerdict(
            id=2,
            sentiment="positive",
            impact_hint="POSITIVE",
            assets_added=(),
            categories_added=("etf_institutional_adoption",),
        ),
    }
    (record,) = log.rows
    assert (record.purpose, record.status, record.items) == ("news_batch", "ok", 3)


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        json.dumps({"items": [label(1), label(1)]}),
        json.dumps({"items": [label(1, impact_hint="VERY_NEGATIVE")]}),
        json.dumps({"items": [label(1, sentiment="uncertain")]}),
        json.dumps({"items": [label(1, categories=["memes"])]}),
    ],
)
async def test_an_invalid_answer_gives_no_verdicts(clock: FakeClock, text: str) -> None:
    log = CallLog(clock)
    fake = FakeGemini(clock, [reply_ok(text)])
    async with fake.http() as http:
        verdicts = await classify_batch(
            make_client(http, clock), make_budget(clock, log), [news(1), news(2)], record=log.record
        )
    assert verdicts == {}
    assert log.statuses() == ["invalid_output"]
    assert len(fake.requests) == 1


async def test_bad_batches_are_refused_before_any_request(clock: FakeClock) -> None:
    log = CallLog(clock)
    fake = FakeGemini(clock, [reply_ok('{"items": []}')])
    async with fake.http() as http:
        client, budget = make_client(http, clock), make_budget(clock, log)
        assert await classify_batch(client, budget, [], record=log.record) == {}
        with pytest.raises(ValueError, match="unique"):
            await classify_batch(client, budget, [news(1), news(1)], record=log.record)
        with pytest.raises(ValueError, match="at most"):
            await classify_batch(
                client, budget, [news(i) for i in range(1, MAX_BATCH + 2)], record=log.record
            )
        for size in (0, MAX_BATCH + 1):
            with pytest.raises(ValueError, match="batch_size"):
                await classify_items(client, budget, [news(1)], record=log.record, batch_size=size)
    assert fake.requests == []
    assert log.rows == []


# --- the pipeline without a usable LLM ------------------------------------------------------------------


async def test_with_the_llm_disabled_items_keep_their_rule_labels(clock: FakeClock) -> None:
    log = CallLog(clock)
    items = [news(1, assets=["BTC"]), news(2)]
    result = await label_items(None, None, items, log)
    assert result == {item["id"]: (rule_labels(item), "rules") for item in items}
    assert log.rows == []


@pytest.mark.parametrize(
    ("replies", "status"),
    [
        ([reply_error(503, "UNAVAILABLE")], "server_error"),
        ([reply_error(429, "RESOURCE_EXHAUSTED", retry_delay="40000s")], "rate_limited"),
        ([reply_error(500, "INTERNAL")], "server_error"),
        ([reply_error(400, "INVALID_ARGUMENT")], "permanent_error"),
        ([reply_ok('{"items": [{"id": 1', finish="MAX_TOKENS")], "permanent_error"),
        ([fail(httpx.ReadTimeout)], "timeout"),
        ([fail(httpx.ConnectError)], "server_error"),
        ([reply_ok("<html>")], "invalid_output"),
    ],
)
async def test_with_the_llm_failing_items_keep_their_rule_labels(
    clock: FakeClock, replies: list[Reply], status: str
) -> None:
    log = CallLog(clock)
    items = [news(1, assets=["BTC"], categories=["exchange_operations"]), news(2)]
    fake = FakeGemini(clock, replies)
    async with fake.http() as http:
        result = await label_items(make_client(http, clock), make_budget(clock, log), items, log)
    assert result == {item["id"]: (rule_labels(item), "rules") for item in items}
    assert set(log.statuses()) == {status}


async def test_out_of_budget_items_keep_their_rule_labels_and_nothing_is_sent(clock: FakeClock) -> None:
    log = CallLog(clock)
    log.rows.extend(row(clock.now()) for _ in range(3))  # today's budget is used
    items = [news(i) for i in range(1, 8)]
    fake = FakeGemini(clock, [labels_for_sent_ids()])
    async with fake.http() as http:
        result = await label_items(
            make_client(http, clock), make_budget(clock, log, daily=3), items, log, batch_size=2
        )
    assert result == {item["id"]: (rule_labels(item), "rules") for item in items}
    assert fake.requests == []
    # One refusal row, then the pass stops instead of asking for every batch.
    assert log.statuses()[3:] == ["budget_exhausted"]


async def test_a_pass_stops_at_an_outage_but_not_at_one_invalid_answer(clock: FakeClock) -> None:
    items = [news(i) for i in range(1, 7)]
    log = CallLog(clock)
    fake = FakeGemini(clock, [reply_error(503, "UNAVAILABLE")])
    async with fake.http() as http:
        verdicts = await classify_items(
            make_client(http, clock), make_budget(clock, log), items, record=log.record, batch_size=2
        )
    assert verdicts == {}
    assert len(fake.requests) == 3  # three attempts for the first batch, no further batches
    assert log.statuses() == ["server_error"] * 3

    log = CallLog(clock)
    fake = FakeGemini(clock, [reply_ok("not json"), labels_for_sent_ids()])
    async with fake.http() as http:
        verdicts = await classify_items(
            make_client(http, clock), make_budget(clock, log), items, record=log.record, batch_size=2
        )
    assert sorted(verdicts) == [3, 4, 5, 6]
    assert log.statuses() == ["invalid_output", "ok", "ok"]
    assert [[item["id"] for item in sent_items(request)] for request in fake.requests] == [
        [1, 2],
        [3, 4],
        [5, 6],
    ]


async def test_the_pipeline_never_exceeds_the_daily_or_the_minute_budget(clock: FakeClock) -> None:
    log = CallLog(clock)
    fake = FakeGemini(clock, [labels_for_sent_ids()])
    items = [news(i) for i in range(1, 101)]
    async with fake.http() as http:
        client, budget = make_client(http, clock), make_budget(clock, log, daily=12, per_minute=10)
        for _ in range(3):  # three runner passes on the same day
            await classify_items(client, budget, items, record=log.record, batch_size=5)
            clock.advance(600)
    assert len(fake.requests) == 12
    assert max_in_window(fake.times, 60) <= 10
    assert min((b - a).total_seconds() for a, b in itertools.pairwise(fake.times)) >= 6
    assert log.statuses().count("budget_exhausted") == 3


# --- merge_labels ---------------------------------------------------------------------------------------


def verdict(**changes: Any) -> LlmVerdict:
    fields: dict[str, Any] = {
        "id": 1,
        "sentiment": "negative",
        "impact_hint": "NEGATIVE",
        "assets_added": (),
        "categories_added": (),
    }
    fields.update(changes)
    return LlmVerdict(**fields)


def merge(
    sentiment: str = "neutral",
    impact: str = "NEUTRAL",
    assets: Sequence[str] = ("BTC",),
    categories: Sequence[str] = (),
    found: LlmVerdict | None = None,
) -> MergedLabels:
    return merge_labels(
        sentiment=sentiment, impact=impact, assets=assets, categories=categories, verdict=found
    )


@pytest.mark.parametrize(
    ("rule_sentiment", "rule_impact", "found", "expected_sentiment", "expected_impact"),
    [
        ("neutral", "NEUTRAL", verdict(), "negative", "NEGATIVE"),
        (
            "uncertain",
            "NEUTRAL",
            verdict(sentiment="positive", impact_hint="POSITIVE"),
            "positive",
            "POSITIVE",
        ),
        ("neutral", "NEUTRAL", verdict(sentiment="neutral", impact_hint="UNCERTAIN"), "neutral", "UNCERTAIN"),
        # A hint against Gemini's own sentiment is dropped.
        ("neutral", "NEUTRAL", verdict(sentiment="positive", impact_hint="NEGATIVE"), "positive", "NEUTRAL"),
        ("neutral", "NEUTRAL", verdict(sentiment="negative", impact_hint="POSITIVE"), "negative", "NEUTRAL"),
        # A clear rule sentiment and a non-NEUTRAL rule impact stay.
        ("negative", "NEUTRAL", verdict(sentiment="positive", impact_hint="NEUTRAL"), "negative", "NEUTRAL"),
        (
            "neutral",
            "NEGATIVE",
            verdict(sentiment="positive", impact_hint="POSITIVE"),
            "positive",
            "NEGATIVE",
        ),
        ("neutral", "UNCERTAIN", verdict(), "negative", "UNCERTAIN"),
        # Values outside the schema (a verdict built by hand) are ignored.
        (
            "neutral",
            "NEUTRAL",
            verdict(sentiment="bearish", impact_hint="VERY_NEGATIVE"),
            "neutral",
            "NEUTRAL",
        ),
    ],
)
def test_merge_rules(
    rule_sentiment: str, rule_impact: str, found: LlmVerdict, expected_sentiment: str, expected_impact: str
) -> None:
    merged = merge(rule_sentiment, rule_impact, found=found)
    assert (merged.sentiment, merged.impact) == (expected_sentiment, expected_impact)


def test_merge_adds_assets_and_categories_after_the_rule_values() -> None:
    found = verdict(assets_added=("eth", "BTC", "$sol", "x"), categories_added=("security_exploits", "memes"))
    merged = merge(assets=("BTC", "USDT"), categories=("exchange_operations",), found=found)
    assert merged.assets == ("BTC", "USDT", "ETH", "SOL")
    assert merged.categories == ("exchange_operations", "security_exploits")


@pytest.mark.parametrize("impact", sorted(VERY_IMPACTS))
def test_a_very_rule_impact_keeps_every_rule_label(impact: str) -> None:
    found = verdict(sentiment="positive", impact_hint="POSITIVE", assets_added=("ETH",))
    merged = merge("negative", impact, assets=("BTC",), categories=("security_exploits",), found=found)
    assert merged == MergedLabels("negative", impact, ("BTC",), ("security_exploits",))


def test_no_verdict_keeps_the_rule_labels_and_says_rules() -> None:
    assert merge(found=None) == MergedLabels("neutral", "NEUTRAL", ("BTC",), ())
    assert assessed_by(None) == "rules"
    assert assessed_by(verdict()) == "rules+llm"


@pytest.mark.parametrize(("sentiment", "impact"), [("bullish", "NEUTRAL"), ("neutral", "HIGH")])
def test_unknown_rule_labels_are_refused(sentiment: str, impact: str) -> None:
    with pytest.raises(ValueError, match="unknown"):
        merge(sentiment, impact, found=verdict())


def test_random_verdicts_never_give_very_impacts_or_remove_labels() -> None:
    rng = random.Random(20261217)
    strings = (*SENTIMENTS, *IMPACT_HINTS, *VERY_IMPACTS, "bearish", "", "very_negative")
    for _ in range(5000):
        impact = rng.choice(IMPACTS)
        assets = tuple(rng.sample(("BTC", "ETH", "USDT", "SOL"), rng.randint(0, 3)))
        categories = tuple(rng.sample(NEWS_CATEGORIES, rng.randint(0, 2)))
        found = None
        if rng.random() < 0.9:
            found = verdict(
                sentiment=rng.choice(strings),
                impact_hint=rng.choice(strings),
                assets_added=tuple(rng.sample(ASSET_POOL, rng.randint(0, 4))),
                categories_added=tuple(rng.sample((*NEWS_CATEGORIES, "memes"), rng.randint(0, 3))),
            )
        merged = merge(rng.choice(RULE_SENTIMENTS), impact, assets, categories, found)
        assert merged.impact in IMPACTS
        assert merged.impact not in VERY_IMPACTS or merged.impact == impact
        assert impact == "NEUTRAL" or merged.impact == impact
        assert merged.assets[: len(assets)] == assets
        assert merged.categories[: len(categories)] == categories
        assert merged.sentiment in RULE_SENTIMENTS
        assert len(set(merged.assets)) == len(merged.assets)


async def test_random_answers_through_the_pipeline_never_give_very_impacts(clock: FakeClock) -> None:
    rng = random.Random(42)
    items = []
    for index in range(1, 121):
        item = news(index, assets=rng.sample(("BTC", "ETH", "USDT"), rng.randint(0, 2)))
        item["impact"] = rng.choice(IMPACTS)
        item["sentiment"] = rng.choice(RULE_SENTIMENTS)
        items.append(item)
    log = CallLog(clock)
    fake = FakeGemini(clock, [random_labels(rng)])
    async with fake.http() as http:
        result = await label_items(make_client(http, clock), make_budget(clock, log), items, log)
    assert len(fake.requests) == 5
    assert sum(1 for _, by in result.values() if by == "rules+llm") == 120
    for item in items:
        merged, _ = result[item["id"]]
        assert merged.impact not in VERY_IMPACTS or merged.impact == item["impact"]
        assert merged.assets[: len(item["assets"])] == tuple(item["assets"])


# --- selection and symbols ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("relevant", "impact", "confidence", "sentiment", "expected"),
    [
        (True, "NEUTRAL", "low", "negative", True),
        (True, "NEUTRAL", "high", None, True),
        (True, "NEUTRAL", "high", "neutral", True),
        (True, "NEUTRAL", "medium", "uncertain", True),
        (True, "NEUTRAL", "high", "negative", False),
        (True, "NEGATIVE", "low", None, False),
        (True, "VERY_NEGATIVE", "low", None, False),
        (False, "NEUTRAL", "low", None, False),
    ],
)
def test_only_open_relevant_items_are_sent(
    relevant: bool, impact: str, confidence: str, sentiment: str | None, expected: bool
) -> None:
    assert needs_llm(relevant=relevant, impact=impact, confidence=confidence, sentiment=sentiment) is expected


@pytest.mark.parametrize(
    ("raw", "symbol"),
    [("eth", "ETH"), (" $SOL ", "SOL"), ("#usdt", "USDT"), ("1INCH", "1INCH"), ("x", None), ("1234", None)],
)
def test_symbols_are_normalized(raw: str, symbol: str | None) -> None:
    assert normalize_symbol(raw) == symbol

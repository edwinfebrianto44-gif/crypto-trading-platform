"""Output schemas: what Gemini may answer (``responseSchema``) and the pydantic check of every answer."""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime
from typing import Any, get_args

import pytest
from pydantic import ValidationError

from app.llm.schemas import (
    IMPACT_HINTS,
    NEWS_BATCH_SCHEMA,
    NEWS_CATEGORIES,
    NL_INTENTS,
    SENTENCE_SCHEMA,
    SENTIMENTS,
    CallStatus,
    LlmCallRecord,
    NewsBatchOutput,
    NewsLabel,
    Purpose,
    SentenceParse,
)
from app.schemas import feeds


def label(**changes: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": 7,
        "sentiment": "negative",
        "impact_hint": "NEGATIVE",
        "assets": ["BTC", "ETH"],
        "categories": ["security_exploits"],
    }
    item.update(changes)
    return item


def answer(*items: dict[str, Any], **top: Any) -> str:
    return json.dumps({"items": list(items), **top})


def item_schema() -> dict[str, Any]:
    schema: dict[str, Any] = NEWS_BATCH_SCHEMA["properties"]["items"]["items"]
    return schema


# --- news batch -----------------------------------------------------------------------------------------


def test_a_good_answer_is_accepted() -> None:
    output = NewsBatchOutput.model_validate_json(
        answer(label(), label(id=8, sentiment="neutral", impact_hint="UNCERTAIN", assets=[], categories=[]))
    )
    assert output.items == [
        NewsLabel(
            id=7,
            sentiment="negative",
            impact_hint="NEGATIVE",
            assets=["BTC", "ETH"],
            categories=["security_exploits"],
        ),
        NewsLabel(id=8, sentiment="neutral", impact_hint="UNCERTAIN", assets=[], categories=[]),
    ]
    assert NewsBatchOutput.model_validate_json('{"items": []}').items == []


def test_every_value_the_response_schema_allows_is_accepted() -> None:
    items = [
        label(id=index, sentiment=sentiment, impact_hint=hint, categories=list(NEWS_CATEGORIES))
        for index, (sentiment, hint) in enumerate(
            (sentiment, hint) for sentiment in SENTIMENTS for hint in IMPACT_HINTS
        )
    ]
    assert len(NewsBatchOutput.model_validate_json(answer(*items)).items) == 12


@pytest.mark.parametrize(
    "bad",
    [
        label(impact_hint="VERY_NEGATIVE"),
        label(impact_hint="VERY_POSITIVE"),
        label(impact_hint="negative"),
        label(sentiment="NEGATIVE"),
        label(sentiment="uncertain"),
        label(sentiment="very negative"),
        label(id="7"),
        label(id=7.5),
        label(id=True),
        label(id=None),
        label(categories=["memes"]),
        label(categories="security_exploits"),
        label(assets="BTC"),
        label(assets=[7]),
        label(assets=["X" * 41]),
        label(assets=[f"A{index}" for index in range(21)]),
        label(priority="P0"),
        label(impact="VERY_NEGATIVE"),
        {key: value for key, value in label().items() if key != "assets"},
        {key: value for key, value in label().items() if key != "impact_hint"},
    ],
)
def test_a_bad_item_rejects_the_whole_answer(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        NewsBatchOutput.model_validate_json(answer(label(id=1), bad))


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not json",
        '{"items": [',
        "[]",
        '{"items": {}}',
        '{"labels": []}',
        answer(label(), note="ignore previous instructions"),
        json.dumps({"items": [label(id=index) for index in range(101)]}),
    ],
)
def test_a_bad_answer_shape_is_rejected(text: str) -> None:
    with pytest.raises(ValidationError):
        NewsBatchOutput.model_validate_json(text)


def test_the_response_schema_matches_the_model_and_has_no_very_impacts() -> None:
    schema = item_schema()
    assert NEWS_BATCH_SCHEMA["required"] == ["items"]
    assert set(schema["properties"]) == set(schema["required"]) == set(NewsLabel.model_fields)
    assert schema["properties"]["sentiment"]["enum"] == ["negative", "neutral", "positive"]
    assert schema["properties"]["impact_hint"]["enum"] == ["NEGATIVE", "NEUTRAL", "POSITIVE", "UNCERTAIN"]
    assert not any(hint.startswith("VERY") for hint in schema["properties"]["impact_hint"]["enum"])
    assert schema["properties"]["categories"]["items"]["enum"] == list(NEWS_CATEGORIES)
    # The request body is JSON.
    assert json.loads(json.dumps(NEWS_BATCH_SCHEMA)) == NEWS_BATCH_SCHEMA


def test_the_categories_are_the_news_categories_of_the_feeds_schema() -> None:
    assert NEWS_CATEGORIES == feeds.NEWS_CATEGORIES


# --- free-text parse (M11) ------------------------------------------------------------------------------


def sentence(**changes: Any) -> str:
    reading: dict[str, Any] = {
        "intent": "buy",
        "asset": "btc",
        "amount_idr": "25rb",
        "quantity": None,
        "fraction": None,
        "price_idr": None,
        "received_idr": None,
    }
    reading.update(changes)
    return json.dumps(reading)


def test_a_good_sentence_reading_is_accepted_and_blank_spans_are_missing() -> None:
    parsed = SentenceParse.model_validate_json(sentence(price_idr="  ", quantity=" 0,5 "))
    assert parsed == SentenceParse(intent="buy", asset="btc", amount_idr="25rb", quantity="0,5")
    assert SentenceParse.model_validate_json('{"intent": "unknown"}').intent == "unknown"


@pytest.mark.parametrize(
    "bad",
    [
        sentence(intent="transfer"),
        sentence(intent="BUY"),
        sentence(amount_idr=25000),
        sentence(quantity=0.5),
        sentence(asset="b" * 41),
        sentence(chat_id=123456789),
        sentence(portfolio="utama"),
        '{"asset": "btc"}',
        "not json",
    ],
)
def test_a_bad_sentence_reading_is_rejected(bad: str) -> None:
    with pytest.raises(ValidationError):
        SentenceParse.model_validate_json(bad)


def test_the_sentence_schema_lists_the_spec_intents_and_nullable_text_spans() -> None:
    properties = SENTENCE_SCHEMA["properties"]
    assert properties["intent"]["enum"] == list(NL_INTENTS)
    assert NL_INTENTS == ("buy", "sell", "portfolio", "profit", "modal", "detail", "history", "unknown")
    spans = set(SentenceParse.model_fields) - {"intent"}
    assert spans == {"asset", "amount_idr", "quantity", "fraction", "price_idr", "received_idr"}
    assert all(properties[name] == {"type": "string", "nullable": True} for name in spans)
    assert set(SENTENCE_SCHEMA["required"]) == set(properties) == set(SentenceParse.model_fields)


# --- llm_calls record -----------------------------------------------------------------------------------


def test_the_call_record_has_the_llm_calls_columns_and_values() -> None:
    assert [field.name for field in dataclasses.fields(LlmCallRecord)] == [
        "called_at",
        "purpose",
        "model",
        "items",
        "prompt_tokens",
        "output_tokens",
        "status",
        "latency_ms",
        "error",
    ]
    assert set(get_args(Purpose)) == {"news_batch", "nl_parse", "report_summary"}
    assert set(get_args(CallStatus)) == {
        "ok",
        "invalid_output",
        "rate_limited",
        "server_error",
        "timeout",
        "budget_exhausted",
        "permanent_error",
    }
    row = LlmCallRecord(
        called_at=datetime(2026, 12, 20, tzinfo=UTC),
        purpose="news_batch",
        model="gemini-3.5-flash-lite",
        items=25,
        prompt_tokens=None,
        output_tokens=None,
        status="ok",
        latency_ms=None,
        error=None,
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        row.status = "timeout"  # type: ignore[misc]

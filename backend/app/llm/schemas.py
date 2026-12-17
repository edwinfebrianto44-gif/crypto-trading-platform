"""Shapes exchanged with Gemini and with the ``llm_calls`` audit table (SPEC §B.8 M9, §B.10 M11).

The JSON schemas go into ``generationConfig.responseSchema`` (OpenAPI subset with enums; the lowercase type
names are the form verified against the live API in Phase 2, docs/upgrade/evidence/probe_gemini.py and
gemini_headlines.py). The pydantic models check the answer again: Gemini output is untrusted until it passes.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Final, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

Sentiment = Literal["negative", "neutral", "positive"]
ImpactHint = Literal["NEGATIVE", "NEUTRAL", "POSITIVE", "UNCERTAIN"]
# The nine news categories of SPEC §B.1. They must stay equal to app.intel.classify.CATEGORIES, which is not
# imported here because both packages were written in parallel.
NewsCategory = Literal[
    "rates_central_banks",
    "inflation_macro_data",
    "regulation_enforcement",
    "geopolitics_sanctions",
    "exchange_operations",
    "security_exploits",
    "etf_institutional_adoption",
    "equities_global_risk",
    "crypto_asset_specific",
]
NlIntent = Literal["buy", "sell", "portfolio", "profit", "modal", "detail", "history", "unknown"]
Purpose = Literal["news_batch", "nl_parse", "report_summary"]
ErrorStatus = Literal["rate_limited", "server_error", "timeout", "permanent_error", "invalid_output"]
CallStatus = Literal[
    "ok", "invalid_output", "rate_limited", "server_error", "timeout", "budget_exhausted", "permanent_error"
]

SENTIMENTS: Final[tuple[str, ...]] = get_args(Sentiment)
IMPACT_HINTS: Final[tuple[str, ...]] = get_args(ImpactHint)
NEWS_CATEGORIES: Final[tuple[str, ...]] = get_args(NewsCategory)
NL_INTENTS: Final[tuple[str, ...]] = get_args(NlIntent)
# llm_calls.error is capped at this length and never holds prompt text or the key.
MAX_ERROR_CHARS: Final = 300

_Text40 = Annotated[str, Field(max_length=40)]


class OutputError(ValueError):
    """Gemini's answer is valid JSON for the schema but unusable. The message never quotes the answer."""


class NewsLabel(BaseModel):
    """Gemini's label for one news item."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: StrictInt
    sentiment: Sentiment
    impact_hint: ImpactHint
    assets: list[_Text40] = Field(max_length=20)
    categories: list[NewsCategory] = Field(max_length=20)


class NewsBatchOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    items: list[NewsLabel] = Field(max_length=100)


NEWS_BATCH_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "sentiment": {"type": "string", "enum": list(SENTIMENTS)},
                    "impact_hint": {"type": "string", "enum": list(IMPACT_HINTS)},
                    "assets": {"type": "array", "items": {"type": "string"}},
                    "categories": {
                        "type": "array",
                        "items": {"type": "string", "enum": list(NEWS_CATEGORIES)},
                    },
                },
                "required": ["id", "sentiment", "impact_hint", "assets", "categories"],
            },
        }
    },
    "required": ["items"],
}

_SPAN_FIELDS: Final = ("asset", "amount_idr", "quantity", "fraction", "price_idr", "received_idr")


class SentenceParse(BaseModel):
    """Gemini's reading of one chat message. Amounts are the text spans as written ("25rb", "setengah"); the
    portfolio parser's validators turn them into numbers (app.llm.nl_parse)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    intent: NlIntent
    asset: _Text40 | None = None
    amount_idr: _Text40 | None = None
    quantity: _Text40 | None = None
    fraction: _Text40 | None = None
    price_idr: _Text40 | None = None
    received_idr: _Text40 | None = None

    @field_validator(*_SPAN_FIELDS, mode="before")
    @classmethod
    def _blank_is_missing(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip() or None
        return value


SENTENCE_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "properties": {
        "intent": {"type": "string", "enum": list(NL_INTENTS)},
        **{name: {"type": "string", "nullable": True} for name in _SPAN_FIELDS},
    },
    "required": ["intent", *_SPAN_FIELDS],
}


@dataclass(frozen=True, slots=True)
class LlmCallRecord:
    """One ``llm_calls`` row: one HTTP request to Gemini, or one call the budget refused (status
    ``budget_exhausted``, not a request). Holds counts and status only, never prompt text or the key."""

    called_at: datetime
    purpose: Purpose
    model: str
    items: int
    prompt_tokens: int | None
    output_tokens: int | None
    status: CallStatus
    latency_ms: int | None
    error: str | None

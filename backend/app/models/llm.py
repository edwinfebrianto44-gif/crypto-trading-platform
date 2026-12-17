"""Gemini call audit (migration 0019, SPEC B.8 M9).

``llm_calls`` holds one row per HTTP request to Gemini, plus one per call the budget refused
(``budget_exhausted``). The daily budget is counted from it, so it survives Redis restarts. It holds counts
and status only, never prompt text or the key. TimescaleDB hypertable (Core ``Table``; 7-day chunks and the
90-day retention live in the migration).
"""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    Identity,
    Integer,
    PrimaryKeyConstraint,
    Table,
    Text,
)

from app.models.base import Base

LLM_PURPOSES = ("news_batch", "nl_parse", "report_summary")
LLM_CALL_STATUSES = (
    "ok",
    "invalid_output",
    "rate_limited",
    "server_error",
    "timeout",
    "budget_exhausted",
    "permanent_error",
)
LLM_ERROR_MAX_CHARS = 300


def _one_of(column: str, values: tuple[str, ...]) -> str:
    quoted = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({quoted})"


llm_calls = Table(
    "llm_calls",
    Base.metadata,
    Column("id", BigInteger, Identity(), nullable=False),
    Column("called_at", DateTime(timezone=True), nullable=False),
    Column("purpose", Text, nullable=False),
    Column("model", Text, nullable=False),
    Column("items", Integer, nullable=False),
    Column("prompt_tokens", Integer, nullable=True),
    Column("output_tokens", Integer, nullable=True),
    Column("status", Text, nullable=False),
    Column("latency_ms", Integer, nullable=True),
    Column("error", Text, nullable=True),
    # A unique key on a hypertable must include the time column.
    PrimaryKeyConstraint("id", "called_at", name="pk_llm_calls"),
    CheckConstraint(_one_of("purpose", LLM_PURPOSES), name="purpose_valid"),
    CheckConstraint(_one_of("status", LLM_CALL_STATUSES), name="status_valid"),
    CheckConstraint(f"length(error) <= {LLM_ERROR_MAX_CHARS}", name="error_length"),
)

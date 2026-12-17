"""Shadow observations recorded next to a paper run (migration 0013): risk, news, sentiment, alert quality.

Append-only: the application role has no UPDATE or DELETE on ``paper_observations`` (migration 0013).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

OBSERVATION_KINDS = ("risk", "news", "sentiment", "alert_quality")


class PaperObservation(Base):
    """One observation of one kind for one run at ``as_of``; ``code_version`` names the producing code."""

    __tablename__ = "paper_observations"
    __table_args__ = (
        CheckConstraint("kind IN ('risk', 'news', 'sentiment', 'alert_quality')", name="kind_valid"),
        UniqueConstraint("run_id", "kind", "as_of", name="uq_paper_observations_run_id_kind_as_of"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("paper_runs.id"), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    data: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=sql_text("'{}'::jsonb"), nullable=False
    )
    code_version: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

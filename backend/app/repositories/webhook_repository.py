"""
Webhook and Signal repositories for storing and querying incoming webhook events and trading signals.
"""

import uuid
from typing import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.webhook_event import TradingSignal, WebhookEvent
from app.repositories.base import BaseRepository


class WebhookEventRepository(BaseRepository[WebhookEvent]):
    def __init__(self, db: AsyncSession):
        super().__init__(WebhookEvent, db)

    async def get_by_signal_id(self, signal_id: str) -> WebhookEvent | None:
        """Find webhook event by idempotency key (signal_id)."""
        query = select(WebhookEvent).where(WebhookEvent.signal_id == signal_id)
        result = await self.db.execute(query)
        return result.scalar_one_or_none()

    async def list_by_strategy(
        self, strategy_id: uuid.UUID, skip: int = 0, limit: int = 50
    ) -> Sequence[WebhookEvent]:
        query = (
            select(WebhookEvent)
            .where(WebhookEvent.strategy_id == strategy_id)
            .order_by(WebhookEvent.received_at.desc())
            .offset(skip)
            .limit(limit)
        )
        result = await self.db.execute(query)
        return result.scalars().all()


class TradingSignalRepository(BaseRepository[TradingSignal]):
    def __init__(self, db: AsyncSession):
        super().__init__(TradingSignal, db)

    async def get_with_strategy(self, signal_id: uuid.UUID) -> TradingSignal | None:
        query = (
            select(TradingSignal)
            .where(TradingSignal.id == signal_id)
            .options(selectinload(TradingSignal.strategy))
        )
        result = await self.db.execute(query)
        return result.scalar_one_or_none()

    async def list_by_strategy(
        self, strategy_id: uuid.UUID, skip: int = 0, limit: int = 50
    ) -> Sequence[TradingSignal]:
        query = (
            select(TradingSignal)
            .where(TradingSignal.strategy_id == strategy_id)
            .order_by(TradingSignal.signal_time.desc())
            .offset(skip)
            .limit(limit)
        )
        result = await self.db.execute(query)
        return result.scalars().all()

"""
Concrete repositories for User, Strategy, ExchangeCredential, Order, and Audit models.
"""

import uuid
from datetime import UTC, datetime
from typing import Sequence

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.exchange_credential import ExchangeCredential
from app.models.order import Order, OrderExecution
from app.models.strategy import Strategy, StrategyRule
from app.models.supporting import AuditLog
from app.models.user import User, UserSession
from app.repositories.base import BaseRepository


class UserRepository(BaseRepository[User]):
    def __init__(self, db: AsyncSession):
        super().__init__(User, db)

    async def get_by_email(self, email: str) -> User | None:
        query = select(User).where(
            User.email == email.lower(),
            User.deleted_at.is_(None),
        )
        result = await self.db.execute(query)
        return result.scalar_one_or_none()

    async def get_by_username(self, username: str) -> User | None:
        query = select(User).where(
            User.username == username,
            User.deleted_at.is_(None),
        )
        result = await self.db.execute(query)
        return result.scalar_one_or_none()


class UserSessionRepository(BaseRepository[UserSession]):
    def __init__(self, db: AsyncSession):
        super().__init__(UserSession, db)

    async def get_valid_session(self, token_hash: str) -> UserSession | None:
        query = select(UserSession).where(
            UserSession.refresh_token_hash == token_hash,
            UserSession.expires_at > datetime.now(UTC),
        )
        result = await self.db.execute(query)
        return result.scalar_one_or_none()

    async def delete_all_for_user(self, user_id: uuid.UUID) -> int:
        query = select(UserSession).where(UserSession.user_id == user_id)
        result = await self.db.execute(query)
        sessions = result.scalars().all()
        for session in sessions:
            await self.db.delete(session)
        await self.db.flush()
        return len(sessions)


class ExchangeCredentialRepository(BaseRepository[ExchangeCredential]):
    def __init__(self, db: AsyncSession):
        super().__init__(ExchangeCredential, db)

    async def list_by_user(self, user_id: uuid.UUID) -> Sequence[ExchangeCredential]:
        query = (
            select(ExchangeCredential)
            .where(
                ExchangeCredential.user_id == user_id,
                ExchangeCredential.deleted_at.is_(None),
            )
            .order_by(ExchangeCredential.created_at.desc())
        )
        result = await self.db.execute(query)
        return result.scalars().all()

    async def get_active_by_id(
        self, credential_id: uuid.UUID, user_id: uuid.UUID
    ) -> ExchangeCredential | None:
        query = select(ExchangeCredential).where(
            ExchangeCredential.id == credential_id,
            ExchangeCredential.user_id == user_id,
            ExchangeCredential.is_active.is_(True),
            ExchangeCredential.deleted_at.is_(None),
        )
        result = await self.db.execute(query)
        return result.scalar_one_or_none()


class StrategyRepository(BaseRepository[Strategy]):
    def __init__(self, db: AsyncSession):
        super().__init__(Strategy, db)

    async def get_with_rules(
        self, strategy_id: uuid.UUID, user_id: uuid.UUID | None = None
    ) -> Strategy | None:
        query = (
            select(Strategy)
            .where(
                Strategy.id == strategy_id,
                Strategy.deleted_at.is_(None),
            )
            .options(selectinload(Strategy.rules))
        )
        if user_id:
            query = query.where(Strategy.user_id == user_id)

        result = await self.db.execute(query)
        return result.scalar_one_or_none()

    async def list_by_user(
        self,
        user_id: uuid.UUID,
        *,
        skip: int = 0,
        limit: int = 20,
        status_filter: str | None = None,
        market_type: str | None = None,
    ) -> Sequence[Strategy]:
        filters = [Strategy.user_id == user_id, Strategy.deleted_at.is_(None)]
        if status_filter:
            filters.append(Strategy.status == status_filter.upper())
        if market_type:
            filters.append(Strategy.market_type == market_type.upper())

        query = (
            select(Strategy)
            .where(and_(*filters))
            .order_by(Strategy.created_at.desc())
            .offset(skip)
            .limit(limit)
        )
        result = await self.db.execute(query)
        return result.scalars().all()


class AuditRepository(BaseRepository[AuditLog]):
    def __init__(self, db: AsyncSession):
        super().__init__(AuditLog, db)

    async def log_event(
        self,
        *,
        event_type: str,
        user_id: uuid.UUID | None = None,
        entity_type: str | None = None,
        entity_id: uuid.UUID | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
        old_values: dict | None = None,
        new_values: dict | None = None,
        metadata: dict | None = None,
    ) -> AuditLog:
        return await self.create(
            user_id=user_id,
            event_type=event_type,
            entity_type=entity_type,
            entity_id=entity_id,
            ip_address=ip_address,
            user_agent=user_agent,
            old_values=old_values,
            new_values=new_values,
            metadata_json=metadata,
        )

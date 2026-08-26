"""
Strategy Service — Manages trading strategies and validation rules.
"""

import uuid
from typing import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.logging import get_logger
from app.core.security import generate_webhook_secret
from app.models.strategy import Strategy, StrategyRule
from app.repositories.repositories import (
    ExchangeCredentialRepository,
    StrategyRepository,
)
from app.schemas.strategy import (
    StrategyCreate,
    StrategyListResponse,
    StrategyResponse,
    StrategyRuleResponse,
    StrategyUpdate,
)

logger = get_logger("strategy_service")


class StrategyService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.repo = StrategyRepository(db)
        self.cred_repo = ExchangeCredentialRepository(db)

    async def list_strategies(
        self,
        user_id: uuid.UUID,
        page: int = 1,
        per_page: int = 20,
        status_filter: str | None = None,
        market_type: str | None = None,
    ) -> tuple[list[StrategyListResponse], int]:
        """List strategies for a user with pagination and filters."""
        skip = (page - 1) * per_page
        strategies = await self.repo.list_by_user(
            user_id,
            skip=skip,
            limit=per_page,
            status_filter=status_filter,
            market_type=market_type,
        )
        total = await self.repo.count()

        items = [
            StrategyListResponse(
                id=str(s.id),
                name=s.name,
                exchange=s.exchange,
                market_type=s.market_type,
                symbol=s.symbol,
                trading_mode=s.trading_mode,
                status=s.status,
                created_at=s.created_at,
            )
            for s in strategies
        ]
        return items, total

    async def create_strategy(
        self, user_id: uuid.UUID, data: StrategyCreate
    ) -> tuple[StrategyResponse | None, str | None]:
        """Create a new strategy with associated rules."""
        if data.market_type == "FUTURES" and data.margin_type is None:
            return None, "Futures strategies require margin_type (ISOLATED or CROSS)"

        cred_id = uuid.UUID(data.credential_id) if data.credential_id else None
        if cred_id and data.trading_mode == "REAL":
            cred = await self.cred_repo.get_active_by_id(cred_id, user_id)
            if not cred:
                return None, "Active exchange credentials not found"

        strategy = Strategy(
            user_id=user_id,
            credential_id=cred_id,
            name=data.name,
            description=data.description,
            exchange=data.exchange,
            market_type=data.market_type,
            symbol=data.symbol.upper(),
            leverage=data.leverage,
            margin_type=data.margin_type,
            order_type=data.order_type,
            position_side=data.position_side,
            trading_mode=data.trading_mode,
            status="DRAFT",
            webhook_secret=generate_webhook_secret(),
            metadata_json=data.metadata,
        )
        self.db.add(strategy)
        await self.db.flush()

        # Add rules
        for rule_data in data.rules:
            rule = StrategyRule(
                strategy_id=strategy.id,
                rule_type=rule_data.rule_type,
                priority=rule_data.priority,
                target_price=rule_data.target_price,
                percentage=rule_data.percentage,
                quantity_percent=rule_data.quantity_percent,
                parameters=rule_data.parameters,
                is_active=rule_data.is_active,
            )
            self.db.add(rule)

        await self.db.flush()

        full_strategy = await self.repo.get_with_rules(strategy.id, user_id)
        logger.info("Strategy created", strategy_id=str(strategy.id), user_id=str(user_id))
        return self._to_response(full_strategy), None

    async def get_strategy(
        self, strategy_id: uuid.UUID, user_id: uuid.UUID
    ) -> StrategyResponse | None:
        """Get strategy by ID."""
        strategy = await self.repo.get_with_rules(strategy_id, user_id)
        if not strategy:
            return None
        return self._to_response(strategy)

    async def update_strategy(
        self, strategy_id: uuid.UUID, user_id: uuid.UUID, data: StrategyUpdate
    ) -> tuple[StrategyResponse | None, str | None]:
        """Update a strategy."""
        strategy = await self.repo.get_with_rules(strategy_id, user_id)
        if not strategy:
            return None, "Strategy not found"

        if strategy.status not in ("DRAFT", "PAUSED"):
            return None, f"Cannot update strategy in {strategy.status} status"

        update_dict = data.model_dump(exclude_unset=True)
        if "credential_id" in update_dict and update_dict["credential_id"] is not None:
            update_dict["credential_id"] = uuid.UUID(update_dict["credential_id"])

        for key, val in update_dict.items():
            setattr(strategy, key, val)

        await self.db.flush()
        return self._to_response(strategy), None

    async def activate_strategy(
        self, strategy_id: uuid.UUID, user_id: uuid.UUID
    ) -> tuple[bool, str | None]:
        """Activate a strategy."""
        strategy = await self.repo.get_by_id(strategy_id)
        if not strategy or strategy.user_id != user_id:
            return False, "Strategy not found"

        if strategy.status not in ("DRAFT", "PAUSED"):
            return False, f"Cannot activate from {strategy.status} status"

        if strategy.trading_mode == "REAL" and strategy.credential_id is None:
            return False, "Real trading requires configured exchange credentials"

        strategy.status = "ACTIVE"
        await self.db.flush()
        logger.info("Strategy activated", strategy_id=str(strategy_id))
        return True, None

    async def pause_strategy(
        self, strategy_id: uuid.UUID, user_id: uuid.UUID
    ) -> tuple[bool, str | None]:
        """Pause an active strategy."""
        strategy = await self.repo.get_by_id(strategy_id)
        if not strategy or strategy.user_id != user_id:
            return False, "Strategy not found"

        if strategy.status != "ACTIVE":
            return False, "Only active strategies can be paused"

        strategy.status = "PAUSED"
        await self.db.flush()
        logger.info("Strategy paused", strategy_id=str(strategy_id))
        return True, None

    async def delete_strategy(
        self, strategy_id: uuid.UUID, user_id: uuid.UUID
    ) -> tuple[bool, str | None]:
        """Soft delete a strategy."""
        strategy = await self.repo.get_by_id(strategy_id)
        if not strategy or strategy.user_id != user_id:
            return False, "Strategy not found"

        if strategy.status == "ACTIVE":
            return False, "Cannot delete an active strategy. Pause it first."

        await self.repo.soft_delete(strategy_id)
        strategy.status = "ARCHIVED"
        await self.db.flush()
        logger.info("Strategy soft-deleted", strategy_id=str(strategy_id))
        return True, None

    def _to_response(self, strategy: Strategy) -> StrategyResponse:
        rules = [
            StrategyRuleResponse(
                id=str(r.id),
                rule_type=r.rule_type,
                priority=r.priority,
                target_price=r.target_price,
                percentage=r.percentage,
                quantity_percent=r.quantity_percent,
                parameters=r.parameters,
                is_active=r.is_active,
            )
            for r in (strategy.rules or [])
        ]
        return StrategyResponse(
            id=str(strategy.id),
            name=strategy.name,
            description=strategy.description,
            exchange=strategy.exchange,
            market_type=strategy.market_type,
            symbol=strategy.symbol,
            leverage=strategy.leverage,
            margin_type=strategy.margin_type,
            order_type=strategy.order_type,
            position_side=strategy.position_side,
            trading_mode=strategy.trading_mode,
            status=strategy.status,
            webhook_secret=strategy.webhook_secret,
            rules=rules,
            created_at=strategy.created_at,
            updated_at=strategy.updated_at,
        )

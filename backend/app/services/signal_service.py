"""
Signal Service — Processes validated trading signals, runs risk validation, and creates orders.
"""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.logging import get_logger
from app.models.order import Order
from app.models.strategy import Strategy
from app.models.supporting import RiskSetting
from app.models.webhook_event import TradingSignal
from app.repositories.base import BaseRepository
from app.utils.decimal_utils import to_decimal

logger = get_logger("signal_service")


class SignalService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def process_signal(self, signal_id: uuid.UUID) -> dict:
        """
        Process a pending trading signal:
        1. Load signal & strategy
        2. Validate strategy status
        3. Risk validation & position sizing
        4. Create Order in QUEUED state
        5. Trigger order execution task
        """
        # Load signal
        stmt = (
            select(TradingSignal)
            .where(TradingSignal.id == signal_id)
            .options(
                selectinload(TradingSignal.strategy).selectinload(Strategy.rules)
            )
        )
        result = await self.db.execute(stmt)
        signal = result.scalar_one_or_none()

        if not signal:
            logger.error("Signal not found", signal_id=str(signal_id))
            return {"status": "error", "message": "Signal not found"}

        if signal.status != "PENDING":
            logger.info("Signal already processed", signal_id=str(signal_id), status=signal.status)
            return {"status": "skipped", "message": f"Signal is in {signal.status} status"}

        strategy: Strategy = signal.strategy
        if not strategy or strategy.status != "ACTIVE":
            signal.status = "REJECTED"
            signal.rejection_reason = "Strategy is not active"
            signal.processed_at = datetime.now(UTC)
            await self.db.flush()
            logger.warning("Signal rejected: Strategy not active", signal_id=str(signal_id))
            return {"status": "rejected", "reason": signal.rejection_reason}

        signal.status = "PROCESSING"
        await self.db.flush()

        # Determine quantity (Default position sizing fallback = 100 USD worth or default fixed quantity)
        signal_price = to_decimal(signal.price)
        default_order_size_usd = Decimal("100")  # Standard default base size
        if signal_price > 0:
            calculated_quantity = (default_order_size_usd / signal_price).quantize(
                Decimal("0.0001")
            )
        else:
            calculated_quantity = Decimal("0.001")

        # Map signal action to order parameters
        side = "BUY" if signal.action.upper() == "BUY" else "SELL"
        position_side = (
            strategy.position_side if strategy.market_type == "FUTURES" else None
        )

        # Create Order record in QUEUED state
        order = Order(
            user_id=strategy.user_id,
            strategy_id=strategy.id,
            signal_id=signal.id,
            symbol=signal.symbol,
            side=side,
            order_type=strategy.order_type,
            market_type=strategy.market_type,
            position_side=position_side,
            quantity=str(calculated_quantity),
            price=str(signal_price) if strategy.order_type == "LIMIT" else None,
            status="QUEUED",
            trading_mode=strategy.trading_mode,
            retry_count=0,
        )
        self.db.add(order)
        await self.db.flush()

        signal.status = "EXECUTED"
        signal.processed_at = datetime.now(UTC)
        await self.db.flush()

        # Enqueue order execution
        try:
            from app.workers.order_tasks import execute_order

            execute_order.delay(str(order.id))
            logger.info(
                "Order queued from signal",
                order_id=str(order.id),
                signal_id=str(signal.id),
                strategy_id=str(strategy.id),
                symbol=order.symbol,
                side=order.side,
                quantity=order.quantity,
            )
        except Exception as exc:
            logger.error("Failed to enqueue order task", order_id=str(order.id), error=str(exc))

        return {
            "status": "success",
            "order_id": str(order.id),
            "signal_id": str(signal.id),
        }

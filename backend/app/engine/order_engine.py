"""
Order Execution Engine — Orchestrates order submission, state transitions, circuit breaker, retries, and trade settlement.
"""

import time
import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.logging import get_logger
from app.engine.circuit_breaker import CircuitBreaker
from app.engine.state_machine import validate_transition
from app.integrations.exchange.factory import ExchangeFactory
from app.models.order import Order, OrderExecution
from app.models.position import Position, Trade
from app.models.strategy import Strategy
from app.utils.decimal_utils import calculate_pnl, to_decimal

logger = get_logger("order_engine")

# Global circuit breaker instance
exchange_circuit_breaker = CircuitBreaker(failure_threshold=5, reset_timeout=60.0)

# Exponential backoff schedule (seconds)
RETRY_DELAYS = [2, 5, 15, 30]

# Non-retryable error messages/codes
NON_RETRYABLE_PATTERNS = [
    "invalid api-key",
    "insufficient balance",
    "invalid order parameter",
    "account suspended",
    "symbol not tradeable",
    "lot size",
    "min_notional",
]


def is_error_retryable(error_message: str) -> bool:
    err_lower = error_message.lower()
    for pattern in NON_RETRYABLE_PATTERNS:
        if pattern in err_lower:
            return False
    return True


class OrderEngine:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def execute_order(self, order_id: uuid.UUID) -> dict:
        """
        Execute an order through the full lifecycle:
        1. Check Circuit Breaker
        2. Validate & advance state (QUEUED -> PROCESSING)
        3. Submit to Exchange via ExchangeFactory
        4. Log execution metrics & audit trail
        5. Settle positions & trades
        """
        # 1. Circuit Breaker check
        if not exchange_circuit_breaker.can_execute():
            logger.warning("Circuit breaker is OPEN. Order execution halted.", order_id=str(order_id))
            return {"status": "circuit_open", "message": "Exchange circuit breaker is OPEN"}

        # 2. Fetch order with strategy and credentials
        stmt = (
            select(Order)
            .where(Order.id == order_id)
            .options(
                selectinload(Order.strategy).selectinload(Strategy.credential)
            )
        )
        result = await self.db.execute(stmt)
        order = result.scalar_one_or_none()

        if not order:
            logger.error("Order not found for execution", order_id=str(order_id))
            return {"status": "not_found", "message": "Order not found"}

        # Advance state to PROCESSING
        try:
            validate_transition(order.status, "PROCESSING")
            order.status = "PROCESSING"
            await self.db.flush()
        except Exception as exc:
            logger.error("Invalid state transition", order_id=str(order_id), error=str(exc))
            return {"status": "invalid_state", "message": str(exc)}

        strategy: Strategy | None = order.strategy
        credential = strategy.credential if strategy else None

        # 3. Instantiate exchange
        try:
            exchange = ExchangeFactory.create_exchange(strategy, credential)
        except Exception as exc:
            order.status = "FAILED"
            order.error_message = f"Exchange initialization failed: {str(exc)}"
            await self.db.flush()
            return {"status": "failed", "message": order.error_message}

        # 4. Submit Order to Exchange
        start_time = time.time()
        attempt_number = order.retry_count + 1

        try:
            qty_decimal = to_decimal(order.quantity)
            price_decimal = to_decimal(order.price) if order.price else None

            if order.order_type == "LIMIT" and price_decimal:
                response = await exchange.place_limit_order(
                    symbol=order.symbol,
                    side=order.side,
                    quantity=qty_decimal,
                    price=price_decimal,
                    position_side=order.position_side,
                )
            else:
                response = await exchange.place_market_order(
                    symbol=order.symbol,
                    side=order.side,
                    quantity=qty_decimal,
                    position_side=order.position_side,
                )

            latency_ms = int((time.time() - start_time) * 1000)
            exchange_circuit_breaker.record_success()

            # Record successful execution log
            execution = OrderExecution(
                order_id=order.id,
                execution_type="SUBMIT",
                status="SUCCESS",
                attempt_number=attempt_number,
                response_payload=response,
                latency_ms=latency_ms,
                executed_at=datetime.now(UTC),
            )
            self.db.add(execution)

            # Update Order to SUBMITTED / FILLED
            exchange_order_id = str(response.get("id", ""))
            fill_price = response.get("average") or response.get("price") or order.price or "0"
            filled_qty = response.get("filled") or order.quantity

            order.exchange_order_id = exchange_order_id
            order.exchange_response = response
            order.submitted_at = datetime.now(UTC)
            order.filled_at = datetime.now(UTC)
            order.average_fill_price = str(fill_price)
            order.filled_quantity = str(filled_qty)
            order.status = "FILLED"
            await self.db.flush()

            # 5. Settle Position and Trade
            await self._settle_trade_and_position(order, to_decimal(fill_price), to_decimal(filled_qty))

            logger.info(
                "Order executed successfully",
                order_id=str(order.id),
                exchange_order_id=exchange_order_id,
                fill_price=str(fill_price),
                status=order.status,
            )
            return {"status": "filled", "order_id": str(order.id), "fill_price": str(fill_price)}

        except Exception as exc:
            latency_ms = int((time.time() - start_time) * 1000)
            err_msg = str(exc)
            logger.error("Order submission failed", order_id=str(order.id), error=err_msg)

            # Record failure in circuit breaker
            exchange_circuit_breaker.record_failure()

            # Record failed execution log
            execution = OrderExecution(
                order_id=order.id,
                execution_type="SUBMIT",
                status="FAILED",
                attempt_number=attempt_number,
                error_message=err_msg,
                latency_ms=latency_ms,
                executed_at=datetime.now(UTC),
            )
            self.db.add(execution)

            # Decide on Retry vs Permanent Failure
            retryable = is_error_retryable(err_msg)
            if retryable and order.retry_count < len(RETRY_DELAYS):
                order.status = "RETRYING"
                order.retry_count += 1
                order.error_message = f"Attempt {order.retry_count} failed: {err_msg}"
                await self.db.flush()

                # Schedule retry with exponential backoff delay
                delay_sec = RETRY_DELAYS[order.retry_count - 1]
                from app.workers.order_tasks import execute_order

                execute_order.apply_async(args=[str(order.id)], countdown=delay_sec)
                logger.info("Order scheduled for retry", order_id=str(order.id), countdown=delay_sec)
                return {"status": "retrying", "delay": delay_sec}
            else:
                order.status = "FAILED"
                order.error_message = f"Permanent failure: {err_msg}"
                await self.db.flush()
                return {"status": "failed", "error": err_msg}

    async def _settle_trade_and_position(
        self, order: Order, fill_price: Decimal, fill_quantity: Decimal
    ) -> None:
        """Create trade record and manage active positions."""
        trade = Trade(
            user_id=order.user_id,
            order_id=order.id,
            symbol=order.symbol,
            side=order.side,
            price=str(fill_price),
            quantity=str(fill_quantity),
            commission="0",
            realized_pnl="0",
            trading_mode=order.trading_mode,
            traded_at=datetime.now(UTC),
        )
        self.db.add(trade)

        # Create or update position for the strategy
        pos_stmt = select(Position).where(
            Position.user_id == order.user_id,
            Position.strategy_id == order.strategy_id,
            Position.symbol == order.symbol,
            Position.status == "OPEN",
        )
        pos_result = await self.db.execute(pos_stmt)
        position = pos_result.scalar_one_or_none()

        if not position:
            position = Position(
                user_id=order.user_id,
                strategy_id=order.strategy_id,
                symbol=order.symbol,
                side="LONG" if order.side == "BUY" else "SHORT",
                market_type=order.market_type,
                entry_price=str(fill_price),
                current_price=str(fill_price),
                quantity=str(fill_quantity),
                unrealized_pnl="0",
                realized_pnl="0",
                status="OPEN",
                trading_mode=order.trading_mode,
                opened_at=datetime.now(UTC),
            )
            self.db.add(position)
        else:
            # Position already exists — update quantity or close if opposite side
            current_qty = to_decimal(position.quantity)
            if position.side == ("LONG" if order.side == "BUY" else "SHORT"):
                # Adding to position
                new_qty = current_qty + fill_quantity
                position.quantity = str(new_qty)
            else:
                # Closing / reducing position
                realized = calculate_pnl(to_decimal(position.entry_price), fill_price, fill_quantity, position.side)
                trade.realized_pnl = str(realized)
                if fill_quantity >= current_qty:
                    position.status = "CLOSED"
                    position.closed_at = datetime.now(UTC)
                    position.realized_pnl = str(to_decimal(position.realized_pnl) + realized)
                else:
                    position.quantity = str(current_qty - fill_quantity)
                    position.realized_pnl = str(to_decimal(position.realized_pnl) + realized)

        await self.db.flush()
        trade.position_id = position.id

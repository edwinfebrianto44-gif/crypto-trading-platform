"""
Order execution Celery task.

Executes orders via the OrderEngine in high_priority queue.
"""

import asyncio
import uuid

from app.core.celery_app import celery_app
from app.core.database import async_session_factory
from app.core.logging import get_logger
from app.engine.order_engine import OrderEngine

logger = get_logger("order_tasks")


async def _async_execute_order(order_id_str: str) -> dict:
    async with async_session_factory() as session:
        try:
            engine = OrderEngine(session)
            result = await engine.execute_order(uuid.UUID(order_id_str))
            await session.commit()
            return result
        except Exception as exc:
            await session.rollback()
            logger.error("Order execution failed in task", order_id=order_id_str, error=str(exc))
            raise exc


@celery_app.task(
    name="app.workers.order_tasks.execute_order",
    bind=True,
    max_retries=4,
    queue="high_priority",
)
def execute_order(self, order_id: str) -> dict:
    """
    Execute an order on the exchange using OrderEngine:
    - Runs in the high_priority Celery worker
    - Manages state transitions and circuit breaker
    - Dispatches to Binance Spot / Futures or Paper Trading
    """
    logger.info("Starting order execution worker task", order_id=order_id)
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

    return loop.run_until_complete(_async_execute_order(order_id))

"""
Signal processing Celery task.

Runs in the background worker to transform TradingSignals into queued Orders.
"""

import asyncio
import uuid

from app.core.celery_app import celery_app
from app.core.database import async_session_factory
from app.core.logging import get_logger
from app.services.signal_service import SignalService

logger = get_logger("signal_tasks")


async def _async_process_signal(signal_id_str: str) -> dict:
    async with async_session_factory() as session:
        try:
            service = SignalService(session)
            result = await service.process_signal(uuid.UUID(signal_id_str))
            await session.commit()
            return result
        except Exception as exc:
            await session.rollback()
            logger.error("Signal processing failed", signal_id=signal_id_str, error=str(exc))
            raise exc


@celery_app.task(
    name="app.workers.signal_tasks.process_trading_signal",
    bind=True,
    max_retries=3,
    default_retry_delay=5,
    queue="default",
)
def process_trading_signal(self, signal_id: str) -> dict:
    """
    Process a trading signal from the webhook:
    1. Runs in the Celery worker process
    2. Validates strategy & position sizing
    3. Creates order and schedules execution
    """
    logger.info("Starting signal processing task", signal_id=signal_id)
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

    return loop.run_until_complete(_async_process_signal(signal_id))

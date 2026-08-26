"""
Webhook Service — Validates and logs incoming TradingView signals, enforcing idempotency and replay protection.
"""

import time
import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.logging import get_logger
from app.models.strategy import Strategy
from app.models.webhook_event import TradingSignal, WebhookEvent
from app.repositories.repositories import StrategyRepository
from app.repositories.webhook_repository import (
    TradingSignalRepository,
    WebhookEventRepository,
)
from app.schemas.webhook import TradingViewWebhookPayload, WebhookResponse

settings = get_settings()
logger = get_logger("webhook_service")


class WebhookService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.webhook_repo = WebhookEventRepository(db)
        self.signal_repo = TradingSignalRepository(db)
        self.strategy_repo = StrategyRepository(db)

    async def handle_tradingview_webhook(
        self, payload: TradingViewWebhookPayload, source_ip: str | None = None
    ) -> WebhookResponse:
        """
        Validate incoming webhook and save event & trading signal asynchronously.
        Does NOT execute orders synchronously.
        """
        received_at = datetime.now(UTC)

        # 1. Idempotency Check (signal_id)
        existing_event = await self.webhook_repo.get_by_signal_id(payload.signal_id)
        if existing_event:
            logger.info(
                "Duplicate webhook detected",
                signal_id=payload.signal_id,
                source_ip=source_ip,
            )
            # Log duplicate attempt for audit
            await self.webhook_repo.create(
                strategy_id=None,
                signal_id=f"{payload.signal_id}_dup_{int(time.time())}",
                source_ip=source_ip,
                raw_payload=payload.model_dump(),
                validation_status="DUPLICATE",
                rejection_reason="Duplicate signal_id",
                received_at=received_at,
            )
            return WebhookResponse(
                status="duplicate",
                signal_id=payload.signal_id,
                message="Signal already received and processed",
            )

        # 2. Timestamp Validation (replay attack prevention)
        current_ts = int(time.time())
        time_diff = abs(current_ts - payload.timestamp)
        if time_diff > settings.WEBHOOK_TIMESTAMP_TOLERANCE_SECONDS:
            logger.warning(
                "Webhook timestamp tolerance exceeded",
                signal_id=payload.signal_id,
                diff_seconds=time_diff,
            )
            await self.webhook_repo.create(
                strategy_id=None,
                signal_id=payload.signal_id,
                source_ip=source_ip,
                raw_payload=payload.model_dump(),
                validation_status="EXPIRED",
                rejection_reason=f"Timestamp difference of {time_diff}s exceeds {settings.WEBHOOK_TIMESTAMP_TOLERANCE_SECONDS}s",
                received_at=received_at,
            )
            return WebhookResponse(
                status="rejected",
                signal_id=payload.signal_id,
                message="Signal timestamp expired",
            )

        # 3. Strategy Existence & Secret Validation
        try:
            strategy_id = uuid.UUID(payload.strategy_id)
        except ValueError:
            await self.webhook_repo.create(
                strategy_id=None,
                signal_id=payload.signal_id,
                source_ip=source_ip,
                raw_payload=payload.model_dump(),
                validation_status="INVALID",
                rejection_reason="Invalid strategy_id UUID format",
                received_at=received_at,
            )
            return WebhookResponse(
                status="rejected",
                signal_id=payload.signal_id,
                message="Invalid strategy identifier format",
            )

        strategy = await self.strategy_repo.get_by_id(strategy_id)
        if not strategy:
            await self.webhook_repo.create(
                strategy_id=None,
                signal_id=payload.signal_id,
                source_ip=source_ip,
                raw_payload=payload.model_dump(),
                validation_status="INVALID",
                rejection_reason="Strategy not found",
                received_at=received_at,
            )
            return WebhookResponse(
                status="rejected",
                signal_id=payload.signal_id,
                message="Target strategy does not exist",
            )

        # 4. Secret check
        if strategy.webhook_secret != payload.secret:
            logger.warning(
                "Webhook secret mismatch",
                strategy_id=payload.strategy_id,
                signal_id=payload.signal_id,
            )
            await self.webhook_repo.create(
                strategy_id=strategy.id,
                signal_id=payload.signal_id,
                source_ip=source_ip,
                raw_payload=payload.model_dump(),
                validation_status="INVALID",
                rejection_reason="Invalid webhook secret",
                received_at=received_at,
            )
            return WebhookResponse(
                status="rejected",
                signal_id=payload.signal_id,
                message="Invalid webhook authentication secret",
            )

        # 5. Check if Strategy is ACTIVE
        if strategy.status != "ACTIVE":
            logger.info(
                "Strategy not active for webhook",
                strategy_id=payload.strategy_id,
                strategy_status=strategy.status,
            )
            await self.webhook_repo.create(
                strategy_id=strategy.id,
                signal_id=payload.signal_id,
                source_ip=source_ip,
                raw_payload=payload.model_dump(),
                validation_status="INVALID",
                rejection_reason=f"Strategy is in {strategy.status} state, must be ACTIVE",
                received_at=received_at,
            )
            return WebhookResponse(
                status="rejected",
                signal_id=payload.signal_id,
                message=f"Strategy is not ACTIVE (current: {strategy.status})",
            )

        # 6. Save Valid Webhook Event
        webhook_event = await self.webhook_repo.create(
            strategy_id=strategy.id,
            signal_id=payload.signal_id,
            source_ip=source_ip,
            raw_payload=payload.model_dump(),
            validation_status="VALID",
            received_at=received_at,
        )

        # 7. Create Trading Signal record
        signal = await self.signal_repo.create(
            webhook_event_id=webhook_event.id,
            strategy_id=strategy.id,
            symbol=payload.symbol.upper(),
            action=payload.action,
            price=str(payload.price),
            status="PENDING",
            signal_time=datetime.fromtimestamp(payload.timestamp, tz=UTC),
        )

        # 8. Enqueue Async Processing to Celery
        try:
            from app.workers.signal_tasks import process_trading_signal

            process_trading_signal.delay(str(signal.id))
            logger.info(
                "Trading signal queued",
                signal_id=str(signal.id),
                strategy_id=str(strategy.id),
                action=signal.action,
                symbol=signal.symbol,
            )
        except Exception as exc:
            logger.error(
                "Failed to enqueue signal task",
                signal_id=str(signal.id),
                error=str(exc),
            )

        return WebhookResponse(
            status="accepted",
            signal_id=payload.signal_id,
            message="Signal accepted and enqueued for execution",
        )

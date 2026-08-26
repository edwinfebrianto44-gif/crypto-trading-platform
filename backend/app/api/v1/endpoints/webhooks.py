from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.schemas.webhook import TradingViewWebhookPayload, WebhookResponse
from app.services.webhook_service import WebhookService

router = APIRouter(prefix="/webhooks", tags=["Webhooks"])


@router.post(
    "/tradingview",
    response_model=WebhookResponse,
    status_code=status.HTTP_200_OK,
)
async def receive_tradingview_webhook(
    payload: TradingViewWebhookPayload,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> WebhookResponse:
    """
    Receive a webhook signal from TradingView.

    Processing flow:
    1. Schema validation (Pydantic)
    2. Idempotency check (signal_id duplicate detection)
    3. Timestamp validation (replay attack prevention)
    4. Validate webhook secret against strategy
    5. Save webhook event
    6. Create trading signal (PENDING)
    7. Enqueue signal processing task to Celery
    8. Return 200 OK immediately
    """
    source_ip = request.client.host if request.client else None
    service = WebhookService(db)
    return await service.handle_tradingview_webhook(payload, source_ip=source_ip)


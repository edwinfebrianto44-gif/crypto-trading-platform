"""
Positions endpoints — Monitor active and closed portfolio positions.
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.dependencies import get_current_active_user
from app.core.database import get_db
from app.models.position import Position
from app.models.user import User
from app.schemas.common import APIResponse
from app.schemas.order import PositionResponse

router = APIRouter(prefix="/positions", tags=["Positions"])


@router.get("", response_model=APIResponse[list[PositionResponse]])
async def list_positions(
    status_filter: str = Query(default="OPEN", alias="status"),
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> APIResponse[list[PositionResponse]]:
    """List positions for the user (default: OPEN)."""
    query = select(Position).where(
        Position.user_id == current_user.id,
        Position.status == status_filter.upper(),
    )
    result = await db.execute(query)
    positions = result.scalars().all()

    items = [
        PositionResponse(
            id=str(p.id),
            strategy_id=str(p.strategy_id) if p.strategy_id else None,
            symbol=p.symbol,
            side=p.side,
            market_type=p.market_type,
            entry_price=p.entry_price,
            current_price=p.current_price,
            quantity=p.quantity,
            unrealized_pnl=p.unrealized_pnl,
            realized_pnl=p.realized_pnl,
            margin_used=p.margin_used,
            leverage=p.leverage,
            status=p.status,
            trading_mode=p.trading_mode,
            opened_at=p.opened_at,
            closed_at=p.closed_at,
        )
        for p in positions
    ]

    return APIResponse(success=True, data=items)

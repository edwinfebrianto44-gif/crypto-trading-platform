"""
Orders endpoints — List, inspect, and cancel orders.
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.dependencies import get_current_active_user
from app.core.database import get_db
from app.models.order import Order
from app.models.user import User
from app.schemas.common import APIResponse, PaginationMeta
from app.schemas.order import OrderResponse

router = APIRouter(prefix="/orders", tags=["Orders"])


@router.get("", response_model=APIResponse[list[OrderResponse]])
async def list_orders(
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=20, ge=1, le=100),
    symbol: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> APIResponse[list[OrderResponse]]:
    """List orders for the user with pagination and filtering."""
    query = select(Order).where(Order.user_id == current_user.id)

    if symbol:
        query = query.where(Order.symbol == symbol.upper())
    if status_filter:
        query = query.where(Order.status == status_filter.upper())

    count_query = select(func.count()).select_from(query.subquery())
    total = (await db.execute(count_query)).scalar() or 0

    offset = (page - 1) * per_page
    query = query.order_by(Order.created_at.desc()).offset(offset).limit(per_page)
    result = await db.execute(query)
    orders = result.scalars().all()

    items = [
        OrderResponse(
            id=str(o.id),
            strategy_id=str(o.strategy_id) if o.strategy_id else None,
            exchange_order_id=o.exchange_order_id,
            symbol=o.symbol,
            side=o.side,
            order_type=o.order_type,
            market_type=o.market_type,
            position_side=o.position_side,
            quantity=o.quantity,
            price=o.price,
            filled_quantity=o.filled_quantity,
            average_fill_price=o.average_fill_price,
            commission=o.commission,
            status=o.status,
            trading_mode=o.trading_mode,
            retry_count=o.retry_count,
            error_message=o.error_message,
            submitted_at=o.submitted_at,
            filled_at=o.filled_at,
            created_at=o.created_at,
            updated_at=o.updated_at,
        )
        for o in orders
    ]

    return APIResponse(
        success=True,
        data=items,
        meta=PaginationMeta(
            page=page,
            per_page=per_page,
            total=total,
            total_pages=(total + per_page - 1) // per_page if per_page > 0 else 0,
        ),
    )


@router.get("/{order_id}", response_model=APIResponse[OrderResponse])
async def get_order_detail(
    order_id: str,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> APIResponse[OrderResponse]:
    """Get single order detail."""
    try:
        oid = uuid.UUID(order_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid order ID"
        )

    result = await db.execute(
        select(Order).where(Order.id == oid, Order.user_id == current_user.id)
    )
    order = result.scalar_one_or_none()
    if not order:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Order not found"
        )

    return APIResponse(
        success=True,
        data=OrderResponse(
            id=str(order.id),
            strategy_id=str(order.strategy_id) if order.strategy_id else None,
            exchange_order_id=order.exchange_order_id,
            symbol=order.symbol,
            side=order.side,
            order_type=order.order_type,
            market_type=order.market_type,
            position_side=order.position_side,
            quantity=order.quantity,
            price=order.price,
            filled_quantity=order.filled_quantity,
            average_fill_price=order.average_fill_price,
            commission=order.commission,
            status=order.status,
            trading_mode=order.trading_mode,
            retry_count=order.retry_count,
            error_message=order.error_message,
            submitted_at=order.submitted_at,
            filled_at=order.filled_at,
            created_at=order.created_at,
            updated_at=order.updated_at,
        ),
    )

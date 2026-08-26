"""
Strategies endpoints — CRUD for trading strategies.
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.dependencies import get_current_active_user
from app.core.database import get_db
from app.models.user import User
from app.schemas.common import APIResponse, PaginationMeta
from app.schemas.strategy import (
    StrategyCreate,
    StrategyListResponse,
    StrategyResponse,
    StrategyUpdate,
)
from app.services.strategy_service import StrategyService

router = APIRouter(prefix="/strategies", tags=["Strategies"])


@router.get("", response_model=APIResponse[list[StrategyListResponse]])
async def list_strategies(
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=20, ge=1, le=100),
    status_filter: str | None = Query(default=None, alias="status"),
    market_type: str | None = Query(default=None),
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> APIResponse[list[StrategyListResponse]]:
    """List user's strategies with pagination and filtering."""
    service = StrategyService(db)
    items, total = await service.list_strategies(
        current_user.id,
        page=page,
        per_page=per_page,
        status_filter=status_filter,
        market_type=market_type,
    )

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


@router.post(
    "",
    response_model=APIResponse[StrategyResponse],
    status_code=status.HTTP_201_CREATED,
)
async def create_strategy(
    request: StrategyCreate,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> APIResponse[StrategyResponse]:
    """Create a new trading strategy."""
    service = StrategyService(db)
    result, error = await service.create_strategy(current_user.id, request)
    if error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=error,
        )

    return APIResponse(
        success=True,
        data=result,
        message="Strategy created successfully",
    )


@router.get("/{strategy_id}", response_model=APIResponse[StrategyResponse])
async def get_strategy(
    strategy_id: str,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> APIResponse[StrategyResponse]:
    """Get strategy details."""
    try:
        sid = uuid.UUID(strategy_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid strategy ID",
        )

    service = StrategyService(db)
    strategy = await service.get_strategy(sid, current_user.id)
    if not strategy:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Strategy not found",
        )

    return APIResponse(success=True, data=strategy)


@router.patch("/{strategy_id}", response_model=APIResponse[StrategyResponse])
async def update_strategy(
    strategy_id: str,
    request: StrategyUpdate,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> APIResponse[StrategyResponse]:
    """Update a strategy (partial update)."""
    try:
        sid = uuid.UUID(strategy_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid strategy ID",
        )

    service = StrategyService(db)
    result, error = await service.update_strategy(sid, current_user.id, request)
    if error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=error,
        )

    return APIResponse(
        success=True,
        data=result,
        message="Strategy updated successfully",
    )


@router.delete("/{strategy_id}")
async def delete_strategy(
    strategy_id: str,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> APIResponse[None]:
    """Soft delete a strategy."""
    try:
        sid = uuid.UUID(strategy_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid strategy ID",
        )

    service = StrategyService(db)
    success, error = await service.delete_strategy(sid, current_user.id)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=error or "Strategy not found",
        )

    return APIResponse(success=True, message="Strategy deleted successfully")


@router.post("/{strategy_id}/activate")
async def activate_strategy(
    strategy_id: str,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> APIResponse[None]:
    """Activate a strategy to start receiving webhook signals."""
    try:
        sid = uuid.UUID(strategy_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid strategy ID",
        )

    service = StrategyService(db)
    success, error = await service.activate_strategy(sid, current_user.id)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=error or "Failed to activate strategy",
        )

    return APIResponse(success=True, message="Strategy activated")


@router.post("/{strategy_id}/pause")
async def pause_strategy(
    strategy_id: str,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> APIResponse[None]:
    """Pause an active strategy."""
    try:
        sid = uuid.UUID(strategy_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid strategy ID",
        )

    service = StrategyService(db)
    success, error = await service.pause_strategy(sid, current_user.id)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=error or "Failed to pause strategy",
        )

    return APIResponse(success=True, message="Strategy paused")


"""
Analytics endpoints — Overview performance metrics for the trading dashboard.
"""

from decimal import Decimal

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.dependencies import get_current_active_user
from app.core.database import get_db
from app.models.position import Position, Trade
from app.models.strategy import Strategy
from app.models.user import User
from app.schemas.analytics import DashboardOverview
from app.schemas.common import APIResponse
from app.utils.decimal_utils import to_decimal

router = APIRouter(prefix="/analytics", tags=["Analytics"])


@router.get("/overview", response_model=APIResponse[DashboardOverview])
async def get_overview(
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> APIResponse[DashboardOverview]:
    """Retrieve overall portfolio performance, active positions, win rate, and total balance metrics."""
    # Count active strategies
    strat_query = select(func.count()).where(
        Strategy.user_id == current_user.id,
        Strategy.status == "ACTIVE",
        Strategy.deleted_at.is_(None),
    )
    active_strategies = (await db.execute(strat_query)).scalar() or 0

    # Count active positions
    pos_query = select(Position).where(
        Position.user_id == current_user.id,
        Position.status == "OPEN",
    )
    open_positions = (await db.execute(pos_query)).scalars().all()
    active_positions_count = len(open_positions)

    # Calculate total unrealized PnL
    unrealized_total = sum(
        (to_decimal(p.unrealized_pnl) for p in open_positions), Decimal("0")
    )

    # Calculate realized PnL and win rate from trades
    trades_query = select(Trade).where(Trade.user_id == current_user.id)
    trades = (await db.execute(trades_query)).scalars().all()
    total_trades = len(trades)

    realized_total = sum(
        (to_decimal(t.realized_pnl) for t in trades), Decimal("0")
    )
    winning_trades = sum(
        1 for t in trades if to_decimal(t.realized_pnl) > Decimal("0")
    )
    win_rate = (
        f"{(winning_trades / total_trades) * 100:.1f}%"
        if total_trades > 0
        else "0.0%"
    )

    # Base balance simulation (10,000 baseline + realized PnL)
    total_balance = Decimal("10000") + realized_total

    overview = DashboardOverview(
        total_balance=f"{total_balance:.2f}",
        available_balance=f"{total_balance:.2f}",
        unrealized_pnl=f"{unrealized_total:.2f}",
        realized_pnl=f"{realized_total:.2f}",
        win_rate=win_rate,
        total_trades=total_trades,
        active_positions=active_positions_count,
        active_strategies=active_strategies,
    )

    return APIResponse(success=True, data=overview)

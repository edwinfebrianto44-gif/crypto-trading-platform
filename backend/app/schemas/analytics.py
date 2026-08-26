"""
Analytics schemas — DTOs for dashboard and performance metrics.
"""

from pydantic import BaseModel


class DashboardOverview(BaseModel):
    """Dashboard overview metrics."""
    total_balance: str
    available_balance: str
    unrealized_pnl: str
    realized_pnl: str
    win_rate: str
    total_trades: int
    active_positions: int
    active_strategies: int


class PerformanceMetrics(BaseModel):
    """Detailed performance metrics."""
    total_pnl: str
    win_rate: str
    loss_rate: str
    profit_factor: str
    average_win: str
    average_loss: str
    max_drawdown: str
    total_trades: int
    winning_trades: int
    losing_trades: int


class StrategyPerformance(BaseModel):
    """Per-strategy performance summary."""
    strategy_id: str
    strategy_name: str
    total_pnl: str
    win_rate: str
    total_trades: int
    active_positions: int

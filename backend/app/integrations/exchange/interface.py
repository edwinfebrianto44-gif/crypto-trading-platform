"""
Exchange Interface — Abstract base class for all exchange adapters.

All exchange implementations (Binance Spot, Binance Futures, Paper Trading)
must implement this interface. This ensures business logic is never
directly coupled to a specific exchange API.
"""

from abc import ABC, abstractmethod
from decimal import Decimal
from typing import Any


class ExchangeInterface(ABC):
    """Abstract interface for exchange operations."""

    @abstractmethod
    async def get_balance(self, asset: str = "USDT") -> Decimal:
        """Get available balance for a specific asset."""
        ...

    @abstractmethod
    async def get_price(self, symbol: str) -> Decimal:
        """Get current market price for a symbol."""
        ...

    @abstractmethod
    async def place_market_order(
        self,
        symbol: str,
        side: str,
        quantity: Decimal,
        position_side: str | None = None,
    ) -> dict[str, Any]:
        """Place a market order."""
        ...

    @abstractmethod
    async def place_limit_order(
        self,
        symbol: str,
        side: str,
        quantity: Decimal,
        price: Decimal,
        position_side: str | None = None,
    ) -> dict[str, Any]:
        """Place a limit order."""
        ...

    @abstractmethod
    async def cancel_order(
        self,
        symbol: str,
        order_id: str,
    ) -> dict[str, Any]:
        """Cancel an open order."""
        ...

    @abstractmethod
    async def get_order(
        self,
        symbol: str,
        order_id: str,
    ) -> dict[str, Any]:
        """Get order status and details."""
        ...

    @abstractmethod
    async def get_open_positions(
        self,
        symbol: str | None = None,
    ) -> list[dict[str, Any]]:
        """Get currently open positions."""
        ...

    @abstractmethod
    async def get_exchange_info(
        self,
        symbol: str,
    ) -> dict[str, Any]:
        """Get exchange/symbol trading rules (min qty, tick size, etc.)."""
        ...

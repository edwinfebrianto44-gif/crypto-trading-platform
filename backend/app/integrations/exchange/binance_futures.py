"""
Binance Futures Exchange Adapter — Implements ExchangeInterface for USD-M Futures.
"""

from decimal import Decimal
from typing import Any

import ccxt.async_support as ccxt_async

from app.core.config import get_settings
from app.core.logging import get_logger
from app.integrations.exchange.interface import ExchangeInterface
from app.utils.decimal_utils import to_decimal

settings = get_settings()
logger = get_logger("binance_futures")


class BinanceFuturesExchange(ExchangeInterface):
    def __init__(
        self,
        api_key: str,
        api_secret: str,
        leverage: int = 1,
        margin_type: str = "ISOLATED",
        testnet: bool = True,
    ):
        self.api_key = api_key
        self.api_secret = api_secret
        self.leverage = leverage
        self.margin_type = margin_type.lower()
        self.testnet = testnet
        self._exchange = ccxt_async.binance(
            {
                "apiKey": api_key,
                "secret": api_secret,
                "enableRateLimit": True,
                "options": {
                    "defaultType": "future",
                },
            }
        )
        if testnet:
            self._exchange.set_sandbox_mode(True)

    async def set_leverage_and_margin(self, symbol: str) -> None:
        """Configure leverage and margin mode for the symbol before placing orders."""
        try:
            # Set leverage
            await self._exchange.set_leverage(self.leverage, symbol)
            # Set margin mode (isolated/cross)
            await self._exchange.set_margin_mode(self.margin_type, symbol)
        except Exception as exc:
            logger.warning(
                "Margin/leverage configuration notice",
                symbol=symbol,
                error=str(exc),
            )

    async def get_balance(self, asset: str = "USDT") -> Decimal:
        try:
            balance_info = await self._exchange.fetch_balance()
            free_balance = balance_info.get("free", {}).get(asset, 0)
            return to_decimal(free_balance)
        finally:
            await self._exchange.close()

    async def get_price(self, symbol: str) -> Decimal:
        try:
            ticker = await self._exchange.fetch_ticker(symbol)
            last_price = ticker.get("last", 0)
            return to_decimal(last_price)
        finally:
            await self._exchange.close()

    async def place_market_order(
        self,
        symbol: str,
        side: str,
        quantity: Decimal,
        position_side: str | None = None,
    ) -> dict[str, Any]:
        try:
            await self.set_leverage_and_margin(symbol)
            params: dict[str, Any] = {}
            if position_side:
                params["positionSide"] = position_side.upper()

            order = await self._exchange.create_order(
                symbol=symbol,
                type="market",
                side=side.lower(),
                amount=float(quantity),
                params=params,
            )
            return order
        finally:
            await self._exchange.close()

    async def place_limit_order(
        self,
        symbol: str,
        side: str,
        quantity: Decimal,
        price: Decimal,
        position_side: str | None = None,
    ) -> dict[str, Any]:
        try:
            await self.set_leverage_and_margin(symbol)
            params: dict[str, Any] = {}
            if position_side:
                params["positionSide"] = position_side.upper()

            order = await self._exchange.create_order(
                symbol=symbol,
                type="limit",
                side=side.lower(),
                amount=float(quantity),
                price=float(price),
                params=params,
            )
            return order
        finally:
            await self._exchange.close()

    async def cancel_order(self, symbol: str, order_id: str) -> dict[str, Any]:
        try:
            return await self._exchange.cancel_order(order_id, symbol)
        finally:
            await self._exchange.close()

    async def get_order(self, symbol: str, order_id: str) -> dict[str, Any]:
        try:
            return await self._exchange.fetch_order(order_id, symbol)
        finally:
            await self._exchange.close()

    async def get_open_positions(
        self, symbol: str | None = None
    ) -> list[dict[str, Any]]:
        try:
            positions = await self._exchange.fetch_positions([symbol] if symbol else None)
            open_pos = []
            for p in positions:
                contracts = float(p.get("contracts", 0))
                if contracts > 0:
                    open_pos.append(
                        {
                            "symbol": p.get("symbol"),
                            "side": p.get("side", "").upper(),
                            "quantity": str(contracts),
                            "entry_price": str(p.get("entryPrice", 0)),
                            "unrealized_pnl": str(p.get("unrealizedPnl", 0)),
                            "leverage": p.get("leverage", self.leverage),
                            "market_type": "FUTURES",
                        }
                    )
            return open_pos
        finally:
            await self._exchange.close()

    async def get_exchange_info(self, symbol: str) -> dict[str, Any]:
        try:
            markets = await self._exchange.load_markets()
            return markets.get(symbol, {})
        finally:
            await self._exchange.close()

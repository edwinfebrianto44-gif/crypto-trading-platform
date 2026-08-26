"""
Binance Spot Exchange Adapter — Implements ExchangeInterface using CCXT.
"""

from decimal import Decimal
from typing import Any

import ccxt.async_support as ccxt_async

from app.core.config import get_settings
from app.core.logging import get_logger
from app.integrations.exchange.interface import ExchangeInterface
from app.utils.decimal_utils import to_decimal

settings = get_settings()
logger = get_logger("binance_spot")


class BinanceSpotExchange(ExchangeInterface):
    def __init__(self, api_key: str, api_secret: str, testnet: bool = True):
        self.api_key = api_key
        self.api_secret = api_secret
        self.testnet = testnet
        self._exchange = ccxt_async.binance(
            {
                "apiKey": api_key,
                "secret": api_secret,
                "enableRateLimit": True,
                "options": {
                    "defaultType": "spot",
                },
            }
        )
        if testnet:
            self._exchange.set_sandbox_mode(True)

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
            order = await self._exchange.create_order(
                symbol=symbol,
                type="market",
                side=side.lower(),
                amount=float(quantity),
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
            order = await self._exchange.create_order(
                symbol=symbol,
                type="limit",
                side=side.lower(),
                amount=float(quantity),
                price=float(price),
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
        # Spot market does not have margin positions, returns non-zero balances
        try:
            balance = await self._exchange.fetch_balance()
            positions = []
            for asset, free in balance.get("free", {}).items():
                if float(free) > 0 and asset != "USDT":
                    positions.append(
                        {
                            "symbol": f"{asset}/USDT",
                            "side": "LONG",
                            "quantity": free,
                            "market_type": "SPOT",
                        }
                    )
            return positions
        finally:
            await self._exchange.close()

    async def get_exchange_info(self, symbol: str) -> dict[str, Any]:
        try:
            markets = await self._exchange.load_markets()
            return markets.get(symbol, {})
        finally:
            await self._exchange.close()

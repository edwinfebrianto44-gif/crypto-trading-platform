"""
Exchange Factory — Creates exchange instances dynamically based on strategy configuration.
"""

from app.core.config import get_settings
from app.core.security import decrypt_value
from app.integrations.exchange.binance_futures import BinanceFuturesExchange
from app.integrations.exchange.binance_spot import BinanceSpotExchange
from app.integrations.exchange.interface import ExchangeInterface
from app.integrations.exchange.paper_trading import PaperTradingExchange
from app.models.exchange_credential import ExchangeCredential
from app.models.strategy import Strategy

settings = get_settings()


class ExchangeFactory:
    @staticmethod
    def create_exchange(
        strategy: Strategy, credential: ExchangeCredential | None = None
    ) -> ExchangeInterface:
        """
        Instantiate the appropriate exchange adapter:
        - PAPER mode -> PaperTradingExchange
        - REAL + SPOT -> BinanceSpotExchange
        - REAL + FUTURES -> BinanceFuturesExchange
        """
        if strategy.trading_mode == "PAPER":
            return PaperTradingExchange()

        if not credential:
            raise ValueError(
                f"Strategy {strategy.id} is in REAL mode but has no exchange credentials configured"
            )

        api_key = decrypt_value(credential.api_key_encrypted)
        api_secret = decrypt_value(credential.api_secret_encrypted)

        if strategy.market_type == "FUTURES":
            return BinanceFuturesExchange(
                api_key=api_key,
                api_secret=api_secret,
                leverage=strategy.leverage,
                margin_type=strategy.margin_type or "ISOLATED",
                testnet=settings.BINANCE_TESTNET,
            )
        else:
            return BinanceSpotExchange(
                api_key=api_key,
                api_secret=api_secret,
                testnet=settings.BINANCE_TESTNET,
            )

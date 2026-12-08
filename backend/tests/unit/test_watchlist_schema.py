from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from app.schemas.watchlist import WatchlistSpec, load_watchlist
from tests.conftest import WATCHLIST_FILE


def _asset(symbol: str, *markets: dict[str, Any]) -> dict[str, Any]:
    return {"symbol": symbol, "name": symbol, "markets": list(markets)}


def _market(symbol: str, primary: bool = True) -> dict[str, Any]:
    return {"exchange": "binance", "exchange_symbol": symbol, "quote": "USDT", "primary": primary}


def test_repository_watchlist_file_is_valid() -> None:
    spec = load_watchlist(WATCHLIST_FILE)
    assert [a.symbol for a in spec.assets] == ["BTC", "ETH", "SOL", "BNB", "XRP"]
    assert all(sum(m.primary for m in a.markets) == 1 for a in spec.assets)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"assets": [_asset("BTC", _market("BTCUSDT", primary=False))]}, "exactly one primary"),
        (
            {"assets": [_asset("BTC", _market("BTCUSDT")), _asset("BTC", _market("XBTUSDT"))]},
            "duplicate asset symbols",
        ),
        (
            {"assets": [_asset("BTC", _market("BTCUSDT")), _asset("WBTC", _market("BTCUSDT"))]},
            "duplicate markets",
        ),
        ({"assets": [_asset("btc", _market("BTCUSDT"))]}, "String should match pattern"),
        ({"assets": []}, "at least 1 item"),
    ],
)
def test_invalid_watchlists_are_rejected(data: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        WatchlistSpec.model_validate(data)

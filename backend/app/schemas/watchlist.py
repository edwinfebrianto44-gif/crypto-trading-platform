"""Schema for ``config/watchlist.yaml``."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class MarketSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    exchange: str = Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")
    exchange_symbol: str = Field(pattern=r"^[A-Z0-9]{2,30}$")
    quote: str = Field(pattern=r"^[A-Z0-9]{2,10}$")
    primary: bool = False


class AssetSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str = Field(pattern=r"^[A-Z0-9]{2,15}$")
    name: str = Field(min_length=1, max_length=100)
    coingecko_id: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9-]{0,99}$")
    markets: list[MarketSpec] = Field(min_length=1)

    @model_validator(mode="after")
    def _exactly_one_primary_market(self) -> AssetSpec:
        primaries = sum(1 for market in self.markets if market.primary)
        if primaries != 1:
            raise ValueError(f"asset {self.symbol} must have exactly one primary market, found {primaries}")
        return self


class WatchlistSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    assets: list[AssetSpec] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_symbols_and_markets(self) -> WatchlistSpec:
        symbols = [asset.symbol for asset in self.assets]
        duplicates = sorted({s for s in symbols if symbols.count(s) > 1})
        if duplicates:
            raise ValueError(f"duplicate asset symbols: {', '.join(duplicates)}")
        markets = [(m.exchange, m.exchange_symbol) for asset in self.assets for m in asset.markets]
        duplicate_markets = sorted({f"{e}:{s}" for e, s in markets if markets.count((e, s)) > 1})
        if duplicate_markets:
            raise ValueError(f"duplicate markets: {', '.join(duplicate_markets)}")
        return self


def load_watchlist(path: Path) -> WatchlistSpec:
    with path.open(encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    return WatchlistSpec.model_validate(data)

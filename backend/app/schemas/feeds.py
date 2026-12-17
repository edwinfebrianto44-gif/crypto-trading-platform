"""Schemas for ``config/feeds.yaml`` (news sources) and ``config/asset_aliases.yaml`` (asset names).

The nine news categories are a proposal for the paper-trading brief's list, which is not in the repository
(docs/paper-trading/BLUEPRINT.md §8); the user confirms or replaces them.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

NEWS_CATEGORIES: tuple[str, ...] = (
    "rates_central_banks",
    "inflation_macro_data",
    "regulation_enforcement",
    "geopolitics_sanctions",
    "exchange_operations",
    "security_exploits",
    "etf_institutional_adoption",
    "equities_global_risk",
    "crypto_asset_specific",
)
SourceKind = Literal["rss", "gdelt", "html"]
SourceTier = Literal["official", "major", "crypto_media", "aggregator", "community"]
# HTML lists need a parser of their own (app/intel/bi_html.py, app/intel/ojk_html.py).
HTML_PARSERS: tuple[str, ...] = ("bi_html", "ojk_html")
MIN_POLL_INTERVAL_S = 60  # news_sources.poll_interval_s CHECK

_CODE = r"^[a-z][a-z0-9_]{1,39}$"
_SYMBOL = r"^[A-Z0-9]{2,15}$"


class FeedSpec(BaseModel):
    """One news source. ``owner_group``: the publisher; two items count as independent confirmations only when
    their owner groups differ (FeedBurner and CoinDesk's own feed share ``coindesk``)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str = Field(pattern=_CODE)
    name: str = Field(min_length=1, max_length=100)
    url: str = Field(pattern=r"^https://[^\s]+$", max_length=500)
    kind: SourceKind
    tier: SourceTier
    owner_group: str = Field(pattern=_CODE)
    lang: str = Field(pattern=r"^[a-z]{2}$")
    categories: list[str] = Field(default_factory=list)
    poll_interval_s: int = Field(ge=MIN_POLL_INTERVAL_S, le=86_400)
    enabled: bool
    parser: str | None = None

    @model_validator(mode="after")
    def _known_categories_and_parser(self) -> FeedSpec:
        unknown = sorted(set(self.categories) - set(NEWS_CATEGORIES))
        if unknown:
            raise ValueError(f"source {self.code}: unknown categories {', '.join(unknown)}")
        if self.kind == "html" and self.parser not in HTML_PARSERS:
            raise ValueError(f"source {self.code}: kind html needs parser one of {', '.join(HTML_PARSERS)}")
        if self.kind != "html" and self.parser is not None:
            raise ValueError(f"source {self.code}: only kind html takes a parser")
        return self


class GdeltQuery(BaseModel):
    """A GDELT DOC 2.0 article-list query (owner group of each result = the article's domain)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str = Field(pattern=_CODE)
    query: str = Field(min_length=1, max_length=500)
    timespan: str = Field(default="20min", pattern=r"^[1-9][0-9]{0,3}(min|h|d)$")
    max_records: int = Field(default=75, ge=1, le=250)
    enabled: bool


class FeedsFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    sources: list[FeedSpec] = Field(min_length=1)
    gdelt_queries: list[GdeltQuery] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_codes(self) -> FeedsFile:
        codes = [s.code for s in self.sources] + [q.code for q in self.gdelt_queries]
        duplicates = sorted({c for c in codes if codes.count(c) > 1})
        if duplicates:
            raise ValueError(f"duplicate source codes: {', '.join(duplicates)}")
        return self

    def enabled_sources(self) -> list[FeedSpec]:
        return [source for source in self.sources if source.enabled]


class AliasesFile(BaseModel):
    """``assets``: symbol -> names and aliases, matched case-insensitively as whole words. Symbols themselves
    are matched upper-case only, so "sol" in lower case is not Solana. ``exchanges``: id -> names.
    ``crypto_terms``: words that make an item crypto-related without naming an asset."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    assets: dict[str, list[str]] = Field(min_length=1)
    exchanges: dict[str, list[str]] = Field(default_factory=dict)
    crypto_terms: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _valid_keys_and_names(self) -> AliasesFile:
        bad = sorted(symbol for symbol in self.assets if not re.fullmatch(_SYMBOL, symbol))
        if bad:
            raise ValueError(f"asset symbols must be 2-15 upper-case letters or digits: {', '.join(bad)}")
        bad_exchanges = sorted(code for code in self.exchanges if not re.fullmatch(_CODE, code))
        if bad_exchanges:
            raise ValueError(f"exchange ids must be lower-case identifiers: {', '.join(bad_exchanges)}")
        names: dict[str, str] = {}
        for symbol, aliases in self.assets.items():
            for alias in aliases:
                key = " ".join(alias.lower().split())
                if not key:
                    raise ValueError(f"asset {symbol}: empty alias")
                owner = names.setdefault(key, symbol)
                if owner != symbol:
                    raise ValueError(f"alias {alias!r} belongs to both {owner} and {symbol}")
        return self


def _load_yaml(path: Path) -> object:
    with path.open(encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def load_feeds(path: Path) -> FeedsFile:
    return FeedsFile.model_validate(_load_yaml(path))


def load_aliases(path: Path) -> AliasesFile:
    return AliasesFile.model_validate(_load_yaml(path))

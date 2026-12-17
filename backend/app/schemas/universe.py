"""Schema for ``config/universe.yaml``: the maintained symbol lists of the universe discovery (M8).

Thresholds (volume, spread, listing age, top N) are ``UNIVERSE_*`` settings, not part of the file.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# Base assets as Binance spells them; the stablecoin "U" has one letter, so one character is allowed here.
_LISTED_SYMBOL = re.compile(r"[A-Z0-9]{1,20}")
_SUFFIX = re.compile(r"[A-Z]{2,10}")


class UniverseFileSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    quote: str = Field(default="USDT", pattern=r"^[A-Z0-9]{2,10}$")
    stable_or_pegged: list[str] = Field(min_length=1)
    stock_tokens: list[str]
    leveraged_suffixes: list[str] = Field(default=["UP", "DOWN", "BULL", "BEAR"], min_length=1)

    @field_validator("stable_or_pegged", "stock_tokens")
    @classmethod
    def _symbols_are_valid_and_unique(cls, values: list[str]) -> list[str]:
        return _checked(values, _LISTED_SYMBOL, "symbol")

    @field_validator("leveraged_suffixes")
    @classmethod
    def _suffixes_are_valid_and_unique(cls, values: list[str]) -> list[str]:
        return _checked(values, _SUFFIX, "suffix")

    @model_validator(mode="after")
    def _lists_are_disjoint(self) -> UniverseFileSpec:
        both = sorted(set(self.stable_or_pegged) & set(self.stock_tokens))
        if both:
            raise ValueError(f"symbols in both stable_or_pegged and stock_tokens: {', '.join(both)}")
        return self


def _checked(values: list[str], pattern: re.Pattern[str], what: str) -> list[str]:
    invalid = [value for value in values if not pattern.fullmatch(value)]
    if invalid:
        raise ValueError(f"invalid {what}(s) {', '.join(invalid)}: expected upper-case letters and digits")
    duplicates = sorted(value for value, count in Counter(values).items() if count > 1)
    if duplicates:
        raise ValueError(f"duplicate {what}(s): {', '.join(duplicates)}")
    return values


def load_universe_file(path: Path) -> UniverseFileSpec:
    with path.open(encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    return UniverseFileSpec.model_validate(data)

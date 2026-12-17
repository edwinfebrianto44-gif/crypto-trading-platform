"""Data gate of the risk agent, evaluated before any question (SPEC M4-M11 §B.6, AGENT_DESIGN.md §7.1).

The gate fails, and the level is INSUFFICIENT ("BELUM CUKUP BUKTI") without any warning of a fall, with
these codes in ``GateResult.missing``:

- ``price_missing``: neither an IDX nor a BUSD price;
- ``price_stale``: the primary reference is older than ``max_age_s`` (RISK_PRICE_MAX_AGE_S, 180 s);
- ``price_mismatch``: IDX and BUSD are both fresh and differ by more than ``max_diff_pct``
  (RISK_REF_MAX_DIFF_PCT, 1.5%), measured as (IDX - BUSD) / BUSD like app.portfolio.valuation;
- ``warmup``: fewer than 150 closed 1h candles (ATR14(1h), RSI and MACD not settled, app/ta/indicators.py);
- ``warmup_4h``: fewer than 15 closed 4h candles, so no ATR14(4h) for the scenarios at all (question 5 has
  its own 150-candle rule and answers ``unknown`` below it);
- ``no_usdt_market``: no Binance USDT market (indicators and levels are computed on Binance USDT candles).

The primary reference follows app.portfolio.valuation.choose_primary: a fresh IDX price, else a fresh BUSD
price, else the newest stale one, where fresh means at most ``max_age_s`` old. A price that is not positive
and finite counts as absent.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from typing import TypeGuard

from app.portfolio.prices import Price
from app.portfolio.valuation import REFERENCES

MAX_AGE_S = 180.0
MAX_DIFF_PCT = 1.5
MIN_BARS_1H = 150
MIN_BARS_4H = 15
MISSING_CODES = ("price_missing", "price_stale", "price_mismatch", "warmup", "warmup_4h", "no_usdt_market")
_CONTEXT = Context(prec=50, rounding=ROUND_HALF_EVEN)


@dataclass(frozen=True, slots=True)
class GateInput:
    now: datetime  # timezone-aware
    prices: Mapping[str, Price]  # by reference: "IDX", "BUSD"
    bars_1h: int  # closed 1h candles available for the indicators
    bars_4h: int  # closed 4h candles
    has_usdt_market: bool


@dataclass(frozen=True, slots=True)
class GateResult:
    ok: bool
    primary: Price | None
    missing: tuple[str, ...]  # MISSING_CODES in that order; empty when ok


def _usable(price: Price | None) -> TypeGuard[Price]:
    return price is not None and price.price_idr.is_finite() and price.price_idr > 0


def _fresh(price: Price, now: datetime, max_age_s: float) -> bool:
    return price.age_s(now) <= max_age_s


def primary_price(
    prices: Mapping[str, Price], now: datetime, *, max_age_s: float = MAX_AGE_S
) -> Price | None:
    """A fresh IDX price, else a fresh BUSD price, else the newest stale one; None without a usable price.

    With the default age this is app.portfolio.valuation.choose_primary (FRESH_S = 180 s).
    """
    usable = [price for price in (prices.get(ref) for ref in REFERENCES) if _usable(price)]
    for price in usable:
        if _fresh(price, now, max_age_s):
            return price
    return max(usable, key=lambda price: price.observed_at) if usable else None


def data_gate(
    inp: GateInput, *, max_age_s: float = MAX_AGE_S, max_diff_pct: float = MAX_DIFF_PCT
) -> GateResult:
    """Check prices, warm-up and market before the 10 questions; ``missing`` lists every gap found.

    Raises ValueError for a time without a time zone or a limit that is not positive.
    """
    if inp.now.utcoffset() is None:
        raise ValueError(f"time {inp.now.isoformat()} has no time zone")
    if max_age_s <= 0 or max_diff_pct <= 0:
        raise ValueError("max_age_s and max_diff_pct must be positive")
    missing: list[str] = []
    primary = primary_price(inp.prices, inp.now, max_age_s=max_age_s)
    if primary is None:
        missing.append("price_missing")
    elif not _fresh(primary, inp.now, max_age_s):
        missing.append("price_stale")
    idx, busd = inp.prices.get("IDX"), inp.prices.get("BUSD")
    # Only two fresh prices are compared: with an old one the gap is mostly market movement.
    if (
        _usable(idx)
        and _usable(busd)
        and _fresh(idx, inp.now, max_age_s)
        and _fresh(busd, inp.now, max_age_s)
    ):
        with localcontext(_CONTEXT):
            gap = abs((idx.price_idr - busd.price_idr) / busd.price_idr * 100)
            if gap > Decimal(repr(max_diff_pct)):
                missing.append("price_mismatch")
    if inp.bars_1h < MIN_BARS_1H:
        missing.append("warmup")
    if inp.bars_4h < MIN_BARS_4H:
        missing.append("warmup_4h")
    if not inp.has_usdt_market:
        missing.append("no_usdt_market")
    return GateResult(ok=not missing, primary=primary, missing=tuple(missing))

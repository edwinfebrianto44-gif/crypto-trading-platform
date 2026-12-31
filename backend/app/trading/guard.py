"""Order sizing and the limits every order must pass. Pure functions: no network, no clock, no storage."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from app.connectors.indodax.trade import PairRules, Quote, Side
from app.core.config import TradingSettings
from app.trading.journal import ZERO, Book, Position


@dataclass(frozen=True, slots=True)
class PlannedOrder:
    symbol: str
    side: Side
    price: Decimal  # limit: the worst price accepted
    quantity: Decimal

    @property
    def notional_idr(self) -> Decimal:
        return self.price * self.quantity


def _step(value: Decimal, step: Decimal, rounding: str) -> Decimal:
    return (value / step).to_integral_value(rounding=rounding) * step


def plan_buy(rules: PairRules, quote: Quote, idr: Decimal, max_slippage: Decimal) -> PlannedOrder:
    """Spend at most ``idr``, fee included, at no more than the ask plus the allowed slippage."""
    price = _step(quote.ask * (1 + max_slippage), rules.tick, ROUND_FLOOR)
    quantity = (
        _step(idr / (price * (1 + rules.taker_fee)), rules.quantity_step, ROUND_FLOOR) if price else ZERO
    )
    return PlannedOrder(rules.symbol, "BUY", price, quantity)


def plan_sell(rules: PairRules, quote: Quote, quantity: Decimal, max_slippage: Decimal) -> PlannedOrder:
    price = _step(quote.bid * (1 - max_slippage), rules.tick, ROUND_CEILING)
    return PlannedOrder(rules.symbol, "SELL", price, _step(quantity, rules.quantity_step, ROUND_FLOOR))


def loss_today(book: Book, marks: Mapping[str, Decimal]) -> Decimal:
    """Today's realised result plus the open result of every position, as a loss (0 when positive)."""
    unrealized = sum((p.quantity * marks[s] - p.cost_idr for s, p in book.positions.items()), ZERO)
    return max(ZERO, -(book.realized_today_idr + unrealized))


def violations(
    order: PlannedOrder,
    *,
    rules: PairRules,
    quote: Quote,
    book: Book,
    marks: Mapping[str, Decimal],
    settings: TradingSettings,
    now_s: float,
    halted: bool,
) -> list[str]:
    """Every reason not to send the order; empty means allowed.

    Limits on size, exposure, count and loss apply to buys only, so they never block an exit.
    """
    found: list[str] = []
    if halted:
        found.append("trading is halted (trade-resume)")
    if order.symbol not in {f"{asset}IDR" for asset in settings.asset_list}:
        found.append(f"{order.symbol} is not in TRADING_ASSETS")
    if book.unresolved:
        found.append(f"unresolved orders, run trade-reconcile: {', '.join(book.unresolved)}")
    if rules.suspended:
        found.append("the market is suspended")
    if abs(now_s - quote.server_time_s) > settings.max_quote_age_s:
        found.append("the price is stale or this computer's clock is wrong")
    if quote.ask < quote.bid:
        found.append("the order book is crossed")
    elif (quote.ask - quote.bid) / quote.ask > settings.max_spread_pct / 100:
        found.append(f"the spread is above {settings.max_spread_pct} %")
    if order.quantity <= 0 or order.quantity < rules.min_quantity or order.notional_idr < rules.min_idr:
        found.append(f"below the exchange minimum (IDR {rules.min_idr:f}, {rules.min_quantity:f})")
    if order.side == "SELL":
        held = book.positions.get(order.symbol, Position()).quantity
        if order.quantity > held:
            found.append(f"only positions bought by this module can be sold (held: {held:f})")
        return found

    if rules.maintenance:
        found.append("the coin is under maintenance")
    total = order.notional_idr * (1 + rules.taker_fee)
    exposure = sum((p.cost_idr for p in book.positions.values()), ZERO)
    if total > settings.max_order_idr:
        found.append(f"above TRADING_MAX_ORDER_IDR ({settings.max_order_idr:f})")
    if exposure + total > settings.max_exposure_idr:
        found.append(f"above TRADING_MAX_EXPOSURE_IDR ({settings.max_exposure_idr:f})")
    if book.buys_today >= settings.max_buys_per_day:
        found.append(f"TRADING_MAX_BUYS_PER_DAY reached ({settings.max_buys_per_day})")
    if loss_today(book, marks) >= settings.max_daily_loss_idr:
        found.append(f"TRADING_MAX_DAILY_LOSS_IDR reached ({settings.max_daily_loss_idr:f})")
    return found

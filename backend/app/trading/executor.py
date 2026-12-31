"""Send one order through the limits, follow it to a final state and record the result."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Literal

import structlog

from app.connectors.indodax.trade import (
    Fills,
    IndodaxTradeClient,
    OrderUnknownError,
    Quote,
    Side,
    TradeApiError,
)
from app.core.clock import Clock
from app.core.config import TradingSettings
from app.core.resilience.backoff import TransientError
from app.trading.guard import PlannedOrder, plan_buy, plan_sell, violations
from app.trading.journal import OPEN, REJECTED, UNRESOLVED, ZERO, Journal, OrderRow

log = structlog.get_logger(__name__)

Mode = Literal["dry_run", "live"]
FINAL = frozenset({"FILLED", "CANCELLED", "REJECTED"})
# An order the exchange still does not know after this long was never accepted.
NEVER_ACCEPTED_AFTER = timedelta(minutes=10)
# Trade history without a time range covers the last 24 hours, so older orders cannot be settled from it.
AUTO_SETTLE_WITHIN = timedelta(hours=23)


class TradeRefused(Exception):  # noqa: N818
    """The order was not sent."""

    def __init__(self, reasons: list[str]) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = reasons


class Halt:
    """Emergency stop: while the file exists no order is sent. Works even when the database does not."""

    def __init__(self, state_dir: Path) -> None:
        self._path = state_dir / "HALT"

    def active(self) -> bool:
        return self._path.exists()

    def set(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.touch()

    def clear(self) -> None:
        self._path.unlink(missing_ok=True)


class Executor:
    def __init__(
        self,
        client: IndodaxTradeClient,
        journal: Journal,
        halt: Halt,
        settings: TradingSettings,
        clock: Clock,
        mode: Mode,
    ) -> None:
        self._client = client
        self._journal = journal
        self._halt = halt
        self._settings = settings
        self._clock = clock
        self._mode: Mode = mode

    async def buy(self, asset: str, idr: Decimal) -> OrderRow:
        return await self._execute(asset, "BUY", idr)

    async def sell(self, asset: str, quantity: Decimal | None = None) -> OrderRow:
        """Sell ``quantity``, or the module's whole position."""
        return await self._execute(asset, "SELL", quantity)

    def _live_gate(self) -> None:
        reasons = []
        if self._settings.mode != "live":
            reasons.append("TRADING_MODE is not live")
        if self._clock.now() < self._settings.live_not_before:
            reasons.append(f"live trading is locked until {self._settings.live_not_before.isoformat()}")
        if reasons:
            raise TradeRefused(reasons)

    async def _execute(self, asset: str, side: Side, amount: Decimal | None) -> OrderRow:
        if self._mode == "live":
            self._live_gate()
        elif self._settings.mode == "off":
            raise TradeRefused(["TRADING_MODE is off"])
        symbol = f"{asset.upper()}IDR"
        rules = await self._client.pair_rules(symbol)
        marks: dict[str, Decimal] = {}
        for held in self._journal.book(self._mode, self._clock.now()).positions:
            marks[held] = (await self._client.quote(held)).bid
        quote = await self._client.quote(symbol)  # last, so it is the freshest
        marks[symbol] = quote.bid
        slippage = self._settings.max_slippage_pct / 100
        if side == "BUY":
            order = plan_buy(rules, quote, amount or ZERO, slippage)
        else:
            if amount is None:
                position = self._journal.book(self._mode, self._clock.now()).positions.get(symbol)
                amount = position.quantity if position else ZERO
            order = plan_sell(rules, quote, amount, slippage)
        if self._mode == "live":
            await self._check_account(asset.upper(), order, rules.taker_fee)

        client_id = f"ci-{uuid.uuid4().hex}"[:36]
        with self._journal.exclusive():
            book = self._journal.book(self._mode, self._clock.now())
            if set(book.positions) - set(marks):
                raise TradeRefused(["positions changed while checking; try again"])
            found = violations(
                order,
                rules=rules,
                quote=quote,
                book=book,
                marks=marks,
                settings=self._settings,
                now_s=self._clock.time(),
                halted=self._halt.active(),
            )
            if found:
                raise TradeRefused(found)
            self._journal.add(
                client_id=client_id,
                mode=self._mode,
                symbol=symbol,
                side=side,
                price=order.price,
                quantity=order.quantity,
                now=self._clock.now(),
            )
        log.info("order recorded", client_id=client_id, mode=self._mode, symbol=symbol, side=side)
        if self._mode == "dry_run":
            self._simulate(client_id, order, quote, rules.taker_fee)
        else:
            await self._send(client_id, order)
        return self._row(client_id)

    async def _check_account(self, asset: str, order: PlannedOrder, fee: Decimal) -> None:
        account = await self._client.account()
        reasons = []
        if not account.can_trade:
            reasons.append("the API key has no trading permission")
        if account.can_withdraw:
            reasons.append("the API key can withdraw; create a key without that permission")
        if order.side == "BUY" and account.free.get("IDR", ZERO) < order.notional_idr * (1 + fee):
            reasons.append("not enough IDR")
        if order.side == "SELL" and account.free.get(asset, ZERO) < order.quantity:
            reasons.append(f"not enough {asset}")
        if reasons:
            raise TradeRefused(reasons)

    def _simulate(self, client_id: str, order: PlannedOrder, quote: Quote, fee: Decimal) -> None:
        price = quote.ask if order.side == "BUY" else quote.bid
        value = price * order.quantity
        self._journal.settle(
            client_id, Fills(order.quantity, value, value * fee), self._clock.now(), "simulated"
        )

    async def _send(self, client_id: str, order: PlannedOrder) -> None:
        try:
            await self._client.place_limit(
                symbol=order.symbol,
                side=order.side,
                price=order.price,
                quantity=order.quantity,
                client_id=client_id,
            )
        except TradeApiError as exc:
            self._journal.set_state(client_id, REJECTED, str(exc))
            return
        except OrderUnknownError as exc:
            # Stays SENDING and blocks new orders until it is known what happened.
            log.error("order outcome unknown", client_id=client_id, detail=str(exc))
        else:
            self._journal.set_state(client_id, OPEN)
        await self._follow(client_id)

    async def _follow(self, client_id: str) -> None:
        deadline = self._clock.monotonic() + self._settings.fill_wait_s
        cancelled = False
        while True:
            try:
                if await self._refresh(client_id):
                    return
                if self._clock.monotonic() >= deadline:
                    if cancelled:
                        return  # unresolved: trade-reconcile finishes it
                    await self._client.cancel(self._row(client_id).symbol, client_id)
                    cancelled = True
                    deadline = self._clock.monotonic() + self._settings.fill_wait_s
            except (TransientError, TradeApiError) as exc:
                log.warning("order check failed", client_id=client_id, detail=str(exc))
                if self._clock.monotonic() >= deadline + self._settings.fill_wait_s:
                    return
            await self._clock.sleep(self._settings.poll_s)

    async def _refresh(self, client_id: str) -> bool:
        """Copy the exchange's state into the journal. True when the order is final and settled."""
        row = self._row(client_id)
        state = await self._client.order(row.symbol, client_id)
        now: datetime = self._clock.now()
        if state is None:
            return False
        if state.status not in FINAL:
            self._journal.set_state(client_id, OPEN)
            return False
        fills = Fills(ZERO, ZERO, ZERO)
        if state.executed > 0:
            fills = await self._client.fills(row.symbol, client_id)
            if fills.quantity != state.executed:
                self._journal.set_state(client_id, OPEN, "waiting for the complete trade history")
                return False
        self._journal.settle(client_id, fills, now, state.status)
        return True

    async def reconcile(self) -> list[OrderRow]:
        """Resolve what an earlier run left open: cancel rests, settle fills, drop orders never accepted."""
        pending = [r for r in self._journal.rows("live") if r.state in UNRESOLVED]
        for row in pending:
            if await self._refresh(row.client_id):
                continue
            state = await self._client.order(row.symbol, row.client_id)
            age = self._clock.now() - row.created_at
            if state is not None and state.status not in FINAL:
                await self._client.cancel(row.symbol, row.client_id)
                await self._refresh(row.client_id)
            elif (
                state is None
                and row.state != OPEN
                and NEVER_ACCEPTED_AFTER < age < AUTO_SETTLE_WITHIN
                and (await self._client.fills(row.symbol, row.client_id)).quantity == 0
            ):
                self._journal.set_state(row.client_id, REJECTED, "never accepted by the exchange")
        return [self._row(r.client_id) for r in pending]

    def _row(self, client_id: str) -> OrderRow:
        return next(r for r in self._journal.rows(self._mode) if r.client_id == client_id)

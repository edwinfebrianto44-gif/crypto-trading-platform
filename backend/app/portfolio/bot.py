"""Portfolio commands in the Telegram bot (docs/PORTFOLIO.md).

One database transaction per update makes the change and stores the reply plan on the update row
(``telegram_updates.result``). A redelivered update therefore gets the same reply without repeating the
change; the poller checks for a stored plan before calling ``handle``.

- Slash commands that change data are recorded at once, with a "↩️ Batalkan" button for 10 minutes.
- Sentences are read with fixed patterns and always need "✅ Konfirmasi" before anything is recorded.
- A purchase without its quantity opens one question; the next number the user sends answers it.
- /paper only reads: the simulated accounts of the paper-trading run (app.paper.report.status_view).
- /contoh only reads: stored samples of the new message kinds (app.orchestrator.samples.samples_view).
- /watchlist (only when the bot service passes ``watchlist``, UNIVERSE_ENABLED): app.universe.commands.
- Free text the patterns cannot read goes to ``nl_parse`` (only when given: BOT_NL_LLM_FALLBACK and a
  GEMINI_API_KEY). A trade read that way still needs "✅ Konfirmasi" and is stored with parse_method "llm".
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import structlog

from app.notifier.messages import NotificationKind
from app.orchestrator.samples import samples_view
from app.paper.report import status_view as paper_status
from app.portfolio import store
from app.portfolio.ledger import LedgerError, Position, Sale, rebuild
from app.portfolio.numbers import AmbiguousNumberError, parse_quantity
from app.portfolio.parser import (
    Complete,
    History,
    Note,
    Problem,
    Summary,
    Trade,
    Void,
    parse_command,
    parse_text,
    plain,
)
from app.portfolio.prices import RateSource, latest_prices, usdt_idr
from app.portfolio.valuation import assumptions, valuation_view, value_position
from app.repositories.telegram import store_reply_plan
from app.risk.detail import detail_context
from app.telegram.router import BotAction, Button, ReplyPlan, help_reply

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.clock import Clock
    from app.llm.nl_parse import ParseResult
    from app.models import PendingAction, Portfolio, PortfolioPosition, PortfolioTransaction
    from app.telegram.updates import IncomingUpdate
    from app.universe.commands import WatchlistCommands

    # (text, known assets) -> the LLM reading of a sentence, or None.
    NlParse = Callable[[str, frozenset[str]], Awaitable[ParseResult]]

log = structlog.get_logger(__name__)

UNDO_S = 600.0
CONFIRM_S = 600.0
QUESTION_S = 3600.0
NO_KEYBOARD: tuple[tuple[Button, ...], ...] = ()
PAPER_COMMAND = "paper"
SAMPLES_COMMAND = "contoh"
SAMPLES_DAYS = 3  # NOTIFY_SAMPLES_DAYS default
WATCHLIST_COMMAND = "watchlist"
WATCHLIST_PENDING_KIND = "watchlist_change"  # app.universe.commands.PENDING_KIND
WATCHLIST_OFF = "watchlist_off"  # REPLY_NOTICE reason: /watchlist while UNIVERSE_ENABLED is off


@dataclass(frozen=True, slots=True)
class Handled:
    reply: ReplyPlan
    outcome: str
    # Short notice for a pressed button (answerCallbackQuery).
    callback_text: str | None = None
    # New keyboard for the message whose button was pressed; () removes it, None leaves it.
    keyboard: tuple[tuple[Button, ...], ...] | None = None

    def to_json(self) -> dict[str, Any]:
        keyboard = None
        if self.keyboard is not None:
            keyboard = [[{"text": b.text, "data": b.data} for b in row] for row in self.keyboard]
        return {
            "reply": self.reply.to_json(),
            "outcome": self.outcome,
            "callback_text": self.callback_text,
            "keyboard": keyboard,
        }

    @classmethod
    def from_json(cls, value: dict[str, Any]) -> Handled:
        keyboard = value.get("keyboard")
        rows = None
        if keyboard is not None:
            rows = tuple(tuple(Button(str(b["text"]), str(b["data"])) for b in row) for row in keyboard)
        return cls(
            ReplyPlan.from_json(value["reply"]),
            str(value.get("outcome") or "handled"),
            value.get("callback_text"),
            rows,
        )


def _s(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _d(value: Any) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def tx_view(tx: PortfolioTransaction, portfolio_code: str | None = None) -> dict[str, Any]:
    return {
        "seq": tx.seq,
        "side": tx.side,
        "asset": tx.asset_symbol,
        "status": tx.status,
        "cash_idr": _s(tx.cash_idr),
        "quantity": _s(tx.quantity),
        "quantity_source": tx.quantity_source,
        "sell_fraction": _s(tx.sell_fraction),
        "price_idr": _s(tx.price_idr),
        "fee_idr": _s(tx.fee_idr),
        "executed_at": tx.executed_at.isoformat(),
        "portfolio": portfolio_code,
    }


def position_view(asset: str, position: Position) -> dict[str, Any]:
    return {
        "asset": asset,
        "quantity": _s(position.quantity),
        "quantity_estimated": position.quantity_estimated,
        "cost_basis_idr": _s(position.cost_basis_idr),
        "avg_cost_idr": _s(position.avg_cost_idr),
        "realized_pnl_idr": _s(position.realized_pnl_idr),
        "total_bought_idr": _s(position.total_bought_idr),
        "total_sold_idr": _s(position.total_sold_idr),
        "status": position.status,
        "incomplete": position.incomplete_transactions,
    }


def stored_position_view(row: PortfolioPosition) -> dict[str, Any]:
    return {
        "asset": row.asset_symbol,
        "quantity": _s(row.quantity),
        "quantity_estimated": row.quantity_estimated,
        "cost_basis_idr": _s(row.cost_basis_idr),
        "avg_cost_idr": _s(row.avg_cost_idr),
        "realized_pnl_idr": _s(row.realized_pnl_idr),
        "total_bought_idr": _s(row.total_bought_idr),
        "total_sold_idr": _s(row.total_sold_idr),
        "status": row.status,
        "incomplete": row.incomplete_transactions,
    }


def _sale_view(sale: Sale | None) -> dict[str, Any] | None:
    if sale is None:
        return None
    pct = sale.realized_pct
    return {
        "realized_idr": _s(sale.realized_idr),
        "cost_out_idr": _s(sale.cost_out_idr),
        "realized_pct": None if pct is None else str(round(pct, 4)),
    }


def trade_json(trade: Trade) -> dict[str, Any]:
    return {
        "side": trade.side,
        "asset": trade.asset,
        "portfolio": trade.portfolio,
        "cash_idr": _s(trade.cash_idr),
        "quantity": _s(trade.quantity),
        "sell_fraction": _s(trade.sell_fraction),
        "price_idr": _s(trade.price_idr),
        "fee_idr": _s(trade.fee_idr),
        "executed_at": trade.executed_at.isoformat() if trade.executed_at else None,
        "note": trade.note,
    }


def trade_from_json(value: dict[str, Any]) -> Trade:
    executed = value.get("executed_at")
    return Trade(
        side=str(value["side"]),
        asset=str(value["asset"]),
        portfolio=str(value.get("portfolio") or "utama"),
        cash_idr=_d(value.get("cash_idr")),
        quantity=_d(value.get("quantity")),
        sell_fraction=_d(value.get("sell_fraction")),
        price_idr=_d(value.get("price_idr")),
        fee_idr=_d(value.get("fee_idr")),
        executed_at=datetime.fromisoformat(executed) if executed else None,
        note=value.get("note"),
    )


def _plan(
    kind: NotificationKind, data: dict[str, Any], buttons: tuple[tuple[Button, ...], ...] = ()
) -> ReplyPlan:
    return ReplyPlan(kind, data, buttons=buttons)


def _problem(reason: str, **details: Any) -> ReplyPlan:
    safe = {key: str(value) if isinstance(value, Decimal) else value for key, value in details.items()}
    return _plan(NotificationKind.REPLY_PORTFOLIO_PROBLEM, {"reason": reason, **safe})


def _done(action: str, **data: Any) -> ReplyPlan:
    return _plan(NotificationKind.REPLY_PORTFOLIO_DONE, {"action": action, **data})


class PortfolioCommands:
    def __init__(
        self,
        *,
        sessions: async_sessionmaker[AsyncSession],
        clock: Clock,
        undo_s: float = UNDO_S,
        confirm_s: float = CONFIRM_S,
        question_s: float = QUESTION_S,
        rates: RateSource | None = None,
        samples_days: int = SAMPLES_DAYS,
        watchlist: WatchlistCommands | None = None,
        nl_parse: NlParse | None = None,
    ) -> None:
        """``watchlist``: handles /watchlist and its buttons (None: as before M8). ``nl_parse``: the opt-in
        LLM reading of free text the patterns cannot read (None: patterns only)."""
        self._sessions = sessions
        self._clock = clock
        self._rates = rates
        self._samples_days = samples_days
        self._watchlist = watchlist
        self._nl_parse = nl_parse
        self._undo = timedelta(seconds=undo_s)
        self._confirm = timedelta(seconds=confirm_s)
        self._question = timedelta(seconds=question_s)

    async def handle(self, action: BotAction, update: IncomingUpdate) -> Handled:
        now = self._clock.now()
        try:
            async with self._sessions() as session, session.begin():
                handled = await self._dispatch(session, action, update, now)
                await store_reply_plan(session, update.update_id, handled.to_json())
        except LedgerError as exc:
            # The change was rolled back; keep only the reply.
            handled = Handled(
                _problem(exc.reason, **exc.details),
                f"rejected:{exc.reason}",
                callback_text="Tidak bisa diproses" if action.kind == "button" else None,
            )
            async with self._sessions() as session, session.begin():
                await store_reply_plan(session, update.update_id, handled.to_json())
        log.info("portfolio update handled", update_id=update.update_id, outcome=handled.outcome)
        return handled

    async def _dispatch(
        self, session: AsyncSession, action: BotAction, update: IncomingUpdate, now: datetime
    ) -> Handled:
        if action.kind == "button":
            return await self._button(session, action, update, now)
        if action.kind == "text":
            question = await store.open_question(session, now=now)
            if question is not None:
                answered = await self._answer(session, question, update)
                if answered is not None:
                    return answered
            known = await store.known_assets(session)
            intent = parse_text(action.args, known_assets=known)
            if intent is None and self._nl_parse is not None:
                read = await self._read_with_llm(action.args, known)
                if isinstance(read, Trade):
                    return await self._ask_confirmation(session, read, update, now, parse_method="llm")
                intent = read
            if intent is None:
                return Handled(help_reply("free_text"), "free_text")
            return await self._intent(session, intent, update, now, from_text=True)
        if action.name == PAPER_COMMAND:
            # Read only: an open quantity question stays open, and only the reply plan is stored.
            view = await paper_status(session, now=now)
            return Handled(_plan(NotificationKind.REPLY_PAPER, view), "paper")
        if action.name == SAMPLES_COMMAND:
            # Read only, like /paper: stored samples of the new (shadow) message kinds.
            samples = await samples_view(session, alias=action.args or None, now=now, days=self._samples_days)
            return Handled(_plan(NotificationKind.REPLY_SAMPLES, dict(samples)), "samples")
        if action.name == WATCHLIST_COMMAND:
            if self._watchlist is None:
                # UNIVERSE_ENABLED is off: the menu still lists /watchlist, so say why nothing changes.
                return Handled(
                    _plan(NotificationKind.REPLY_NOTICE, {"reason": WATCHLIST_OFF}), "watchlist_off"
                )
            # /watchlist list, tambah, hapus (with confirmation); an open quantity question stays open.
            return await self._watchlist.handle(session, action.args, update, now)
        cancelled = await store.close_questions(session, now=now)
        # waktu= ("10:00", "kemarin") is relative to when the message was sent, not to when it is processed.
        sent = update.date or now
        handled = await self._intent(
            session, parse_command(action.name, action.args, now=sent), update, now, from_text=False
        )
        if cancelled:
            data = {
                **handled.reply.data,
                "cancelled_question": [int(q.payload.get("seq", 0)) for q in cancelled],
            }
            handled = replace(handled, reply=replace(handled.reply, data=data))
        return handled

    async def _intent(
        self,
        session: AsyncSession,
        intent: Trade | History | Summary | Void | Complete | Note | Problem,
        update: IncomingUpdate,
        now: datetime,
        *,
        from_text: bool,
    ) -> Handled:
        if isinstance(intent, Problem):
            return Handled(_problem(intent.reason, **intent.details), f"problem:{intent.reason}")
        if isinstance(intent, Trade):
            if from_text:
                return await self._ask_confirmation(session, intent, update, now)
            return await self._record(
                session,
                intent,
                update,
                now,
                executed_at=intent.executed_at or update.date or now,
                idempotency_key=f"tg:{update.chat_id}:{update.message_id}",
                parse_method="command",
                source_text=update.text,
                source_update_id=update.update_id,
            )
        if isinstance(intent, History):
            portfolio = await store.portfolio_by_code(session, intent.portfolio)
            rows = await store.history(
                session, portfolio_id=portfolio.id, asset=intent.asset, limit=intent.limit
            )
            data = {"portfolio": portfolio.code, "asset": intent.asset, "rows": [tx_view(t) for t in rows]}
            return Handled(_plan(NotificationKind.REPLY_PORTFOLIO_HISTORY, data), "history")
        if isinstance(intent, Summary):
            return await self._summary(session, intent, now)
        if isinstance(intent, Void):
            return await self._ask_void(session, intent, update, now)
        if isinstance(intent, Complete):
            return await self._complete(session, intent, update)
        return await self._note(session, intent, update)

    async def _record(
        self,
        session: AsyncSession,
        trade: Trade,
        update: IncomingUpdate,
        now: datetime,
        *,
        executed_at: datetime,
        idempotency_key: str,
        parse_method: str,
        source_text: str | None,
        source_update_id: int | None,
    ) -> Handled:
        portfolio = await store.portfolio_by_code(session, trade.portfolio)
        recorded = await store.record_trade(
            session,
            portfolio=portfolio,
            trade=trade,
            executed_at=executed_at,
            idempotency_key=idempotency_key,
            parse_method=parse_method,
            source_update_id=source_update_id,
            source_text=source_text,
        )
        tx = recorded.transaction
        undo = await store.create_pending(
            session,
            kind="void_transaction",
            payload={"seq": tx.seq, "reason": "undo"},
            expires_at=now + self._undo,
            source_update_id=update.update_id,
        )
        row = [Button("↩️ Batalkan", f"ok:{undo.id}")]
        asks_quantity = tx.side == "buy" and tx.quantity_source != "user"
        if asks_quantity:
            await store.close_questions(session, now=now)
            question = await store.create_pending(
                session,
                kind="complete_transaction",
                payload={"seq": tx.seq, "field": "qty", "asset": tx.asset_symbol, "undo_id": str(undo.id)},
                expires_at=now + self._question,
                source_update_id=update.update_id,
            )
            row.append(Button("Lewati", f"no:{question.id}"))
        known = tx.asset_symbol in await store.known_assets(session)
        data = {
            "portfolio": portfolio.code,
            "portfolio_kind": portfolio.kind,
            "tx": tx_view(tx, portfolio.code),
            "position": position_view(tx.asset_symbol, recorded.position),
            "sale": _sale_view(recorded.position.sale(tx.seq)),
            "asks_quantity": asks_quantity,
            "known_asset": known,
            "undo_minutes": round(self._undo.total_seconds() / 60),
            "note": tx.notes,
        }
        outcome = "recorded" if recorded.created else "recorded_before"
        return Handled(_plan(NotificationKind.REPLY_PORTFOLIO_RECORDED, data, (tuple(row),)), outcome)

    async def _read_with_llm(self, text: str, known: frozenset[str]) -> ParseResult:
        """The opt-in LLM reading of ``text``; None when it fails, so the usual help reply is sent."""
        if self._nl_parse is None:
            return None
        try:
            read = await self._nl_parse(text, known)
        except Exception as exc:
            log.warning("llm free-text reading failed", error=f"{type(exc).__name__}: {exc}"[:300])
            return None
        log.info("free text read by the llm fallback", result=type(read).__name__ if read else None)
        return read

    async def _ask_confirmation(
        self,
        session: AsyncSession,
        trade: Trade,
        update: IncomingUpdate,
        now: datetime,
        *,
        parse_method: str = "pattern",
    ) -> Handled:
        executed_at = trade.executed_at or update.date or now
        payload: dict[str, Any] = {
            "trade": trade_json(replace(trade, executed_at=executed_at)),
            "source_text": (update.text or "")[:500],
            "source_update_id": update.update_id,
        }
        if parse_method != "pattern":
            payload["parse_method"] = parse_method  # read on confirmation; pattern rows stay as before
        pending = await store.create_pending(
            session,
            kind="record_transaction",
            payload=payload,
            expires_at=now + self._confirm,
            source_update_id=update.update_id,
        )
        data = {
            "action": "record",
            "trade": payload["trade"],
            "known_asset": trade.asset in await store.known_assets(session),
            "expires_minutes": round(self._confirm.total_seconds() / 60),
        }
        buttons = ((Button("✅ Konfirmasi", f"ok:{pending.id}"), Button("❌ Batal", f"no:{pending.id}")),)
        return Handled(_plan(NotificationKind.REPLY_PORTFOLIO_CONFIRM, data, buttons), "confirm_requested")

    async def _ask_void(
        self, session: AsyncSession, intent: Void, update: IncomingUpdate, now: datetime
    ) -> Handled:
        tx = await store.transaction_by_seq(session, intent.seq)
        if tx is None:
            return Handled(_problem("unknown_transaction", seq=intent.seq), "problem:unknown_transaction")
        if tx.status == "voided":
            return Handled(_problem("already_voided", seq=intent.seq), "problem:already_voided")
        portfolio = await store.transaction_portfolio(session, tx)
        before = await store.current_position(session, tx.portfolio_id, tx.asset_symbol)
        try:
            after = rebuild(
                await store.entries(session, tx.portfolio_id, tx.asset_symbol, exclude_seq=tx.seq)
            )
        except LedgerError as exc:
            return Handled(_problem("void_blocked", seq=tx.seq, cause=exc.reason), "problem:void_blocked")
        pending = await store.create_pending(
            session,
            kind="void_transaction",
            payload={"seq": tx.seq, "reason": "user"},
            expires_at=now + self._confirm,
            source_update_id=update.update_id,
        )
        data = {
            "action": "void",
            "tx": tx_view(tx, portfolio.code),
            "before": position_view(tx.asset_symbol, before),
            "after": position_view(tx.asset_symbol, after),
            "expires_minutes": round(self._confirm.total_seconds() / 60),
        }
        buttons = ((Button("✅ Ya, void", f"ok:{pending.id}"), Button("❌ Batal", f"no:{pending.id}")),)
        return Handled(_plan(NotificationKind.REPLY_PORTFOLIO_CONFIRM, data, buttons), "void_requested")

    async def _complete(self, session: AsyncSession, intent: Complete, update: IncomingUpdate) -> Handled:
        tx = await store.transaction_by_seq(session, intent.seq, for_update=True)
        if tx is None:
            return Handled(_problem("unknown_transaction", seq=intent.seq), "problem:unknown_transaction")
        changes, position = await store.complete_transaction(
            session,
            tx,
            quantity=intent.quantity,
            price_idr=intent.price_idr,
            fee_idr=intent.fee_idr,
            cash_idr=intent.cash_idr,
            source_update_id=update.update_id,
        )
        data = {
            "seq": tx.seq,
            "asset": tx.asset_symbol,
            "tx": tx_view(tx),
            "changes": [{"field": c.field, "old": c.old, "new": c.new} for c in changes],
            "position": position_view(tx.asset_symbol, position),
        }
        return Handled(_done("completed", **data), "completed")

    async def _note(self, session: AsyncSession, intent: Note, update: IncomingUpdate) -> Handled:
        portfolio = await store.portfolio_by_code(session, intent.portfolio)
        await store.add_note(
            session,
            portfolio=portfolio,
            asset=intent.asset,
            text=intent.text,
            source_update_id=update.update_id,
        )
        return Handled(_done("note_saved", asset=intent.asset, portfolio=portfolio.code), "note_saved")

    async def _summary(self, session: AsyncSession, intent: Summary, now: datetime) -> Handled:
        portfolio = await store.portfolio_by_code(session, intent.portfolio)
        rows = await store.positions(session, portfolio.id)
        data: dict[str, Any] = {"view": intent.name, "portfolio": portfolio.code, "asset": intent.asset}
        if intent.name == "detail" and intent.asset:
            rows = [r for r in rows if r.asset_symbol == intent.asset]
            recent = await store.history(session, portfolio_id=portfolio.id, asset=intent.asset, limit=5)
            note = await store.last_note(session, portfolio_id=portfolio.id, asset=intent.asset)
            data["recent"] = [tx_view(t) for t in recent]
            data["note"] = (
                None if note is None else {"text": note.text, "created_at": note.created_at.isoformat()}
            )
            if any(r.status == "open" for r in rows):
                data["context"] = await self._detail_context(session, portfolio.code, intent.asset, now)
        data["positions"] = [stored_position_view(r) for r in rows]
        if intent.name != "modal":
            # A portfolio snapshot only for views of the whole portfolio, not for /detail of one asset.
            data |= await self._valuations(
                session, portfolio, rows, now, snapshot=intent.name in ("portfolio", "profit")
            )
        return Handled(_plan(NotificationKind.REPLY_PORTFOLIO_POSITIONS, data), f"summary:{intent.name}")

    async def _detail_context(
        self, session: AsyncSession, portfolio_code: str, asset: str, now: datetime
    ) -> dict[str, Any] | None:
        """Risk, scenarios, technical context and news of /detail (M7); None when they cannot be read, so
        the position lines are still answered."""
        try:
            async with session.begin_nested():
                context = await detail_context(session, portfolio_code=portfolio_code, asset=asset, now=now)
        except Exception as exc:
            log.warning("detail context failed", asset=asset, error=f"{type(exc).__name__}: {exc}"[:300])
            return None
        return dict(context)

    async def _valuations(
        self,
        session: AsyncSession,
        portfolio: Portfolio,
        rows: list[PortfolioPosition],
        now: datetime,
        *,
        snapshot: bool,
    ) -> dict[str, Any]:
        """Value the open positions; keep the prices used and, if asked, a snapshot (M3)."""
        open_rows = [r for r in rows if r.status == "open"]
        rate = await usdt_idr(session, self._rates, now=now)
        prices = await latest_prices(session, [r.asset_symbol for r in open_rows], now=now, rate=rate)
        valuations = {
            r.asset_symbol: value_position(
                r.asset_symbol,
                quantity=r.quantity,
                cost_basis_idr=r.cost_basis_idr,
                prices=prices.get(r.asset_symbol, {}),
                now=now,
                estimated=r.quantity_estimated,
            )
            for r in open_rows
        }
        await store.record_valuation(
            session,
            portfolio=portfolio,
            rows=rows,
            valuations=valuations,
            rate=rate,
            now=now,
            snapshot=snapshot,
        )
        return {
            "valuations": {asset: valuation_view(v, now) for asset, v in valuations.items()},
            "usdt_idr": None if rate is None else plain(rate.rate),
            "usdt_idr_age_s": None if rate is None else round((now - rate.observed_at).total_seconds()),
            "assumptions": assumptions(),
        }

    async def _answer(
        self, session: AsyncSession, question: PendingAction, update: IncomingUpdate
    ) -> Handled | None:
        """The quantity for an open question, or None when the text is not an answer."""
        asset = str(question.payload.get("asset") or "")
        text = (update.text or "").strip()
        if asset and text.lower().endswith(asset.lower()):
            text = text[: -len(asset)].strip()
        try:
            quantity = parse_quantity(text)
        except AmbiguousNumberError as exc:
            reply = _problem(
                "ambiguous_number",
                command="answer",
                text=exc.text[:40],
                kind=exc.kind,
                readings=[plain(r) for r in exc.readings],
            )
            return Handled(reply, "problem:ambiguous_number")
        if quantity is None:
            return None
        seq = int(question.payload.get("seq") or 0)
        tx = await store.transaction_by_seq(session, seq, for_update=True)
        now = self._clock.now()
        if tx is None or tx.status == "voided":
            store.resolve_pending(question, status="cancelled", now=now, result={"by": "transaction_gone"})
            return None
        changes, position = await store.complete_transaction(
            session, tx, quantity=quantity, source_update_id=update.update_id
        )
        store.resolve_pending(question, status="confirmed", now=now, result={"update_id": update.update_id})
        data = {
            "seq": tx.seq,
            "asset": tx.asset_symbol,
            "tx": tx_view(tx),
            "changes": [{"field": c.field, "old": c.old, "new": c.new} for c in changes],
            "position": position_view(tx.asset_symbol, position),
        }
        return Handled(_done("completed", **data), "question_answered")

    async def _button(
        self, session: AsyncSession, action: BotAction, update: IncomingUpdate, now: datetime
    ) -> Handled:
        pending = await store.claim_pending(session, uuid.UUID(action.args))
        if pending is None or pending.status != "pending":
            return Handled(_done("stale"), "button_stale", "Tombol ini sudah tidak berlaku", NO_KEYBOARD)
        if pending.expires_at <= now:
            store.resolve_pending(pending, status="expired", now=now, result={"update_id": update.update_id})
            return Handled(_done("expired"), "button_expired", "Tombol ini sudah kedaluwarsa", NO_KEYBOARD)
        if pending.kind == WATCHLIST_PENDING_KIND and self._watchlist is not None:
            return await self._watchlist.button(session, pending, action.name, now)
        seq = int(pending.payload.get("seq") or 0)
        if pending.kind == "void_transaction":
            return await self._void_button(session, pending, action, update, now, seq)
        if pending.kind == "record_transaction":
            if action.name == "no":
                store.resolve_pending(
                    pending, status="cancelled", now=now, result={"update_id": update.update_id}
                )
                return Handled(_done("record_cancelled"), "record_cancelled", "Dibatalkan", NO_KEYBOARD)
            trade = trade_from_json(dict(pending.payload["trade"]))
            handled = await self._record(
                session,
                trade,
                update,
                now,
                executed_at=trade.executed_at or now,
                idempotency_key=f"pa:{pending.id}",
                parse_method=str(pending.payload.get("parse_method") or "pattern"),
                source_text=pending.payload.get("source_text"),
                source_update_id=pending.payload.get("source_update_id"),
            )
            store.resolve_pending(
                pending, status="confirmed", now=now, result={"update_id": update.update_id}
            )
            return replace(handled, callback_text="Dicatat", keyboard=NO_KEYBOARD)
        # complete_transaction: "Lewati" ends the question; the undo button stays while it is valid.
        store.resolve_pending(pending, status="cancelled", now=now, result={"update_id": update.update_id})
        keyboard = NO_KEYBOARD
        undo_id = pending.payload.get("undo_id")
        if undo_id:
            undo = await store.claim_pending(session, uuid.UUID(str(undo_id)))
            if undo is not None and undo.status == "pending" and undo.expires_at > now:
                keyboard = ((Button("↩️ Batalkan", f"ok:{undo.id}"),),)
        return Handled(_done("question_skipped", seq=seq), "question_skipped", "Dilewati", keyboard)

    async def _void_button(
        self,
        session: AsyncSession,
        pending: PendingAction,
        action: BotAction,
        update: IncomingUpdate,
        now: datetime,
        seq: int,
    ) -> Handled:
        reason = str(pending.payload.get("reason") or "user")
        if action.name == "no":
            store.resolve_pending(
                pending, status="cancelled", now=now, result={"update_id": update.update_id}
            )
            return Handled(_done("void_cancelled", seq=seq), "void_cancelled", "Dibatalkan", NO_KEYBOARD)
        tx = await store.transaction_by_seq(session, seq, for_update=True)
        if tx is None or tx.status == "voided":
            store.resolve_pending(
                pending, status="cancelled", now=now, result={"update_id": update.update_id}
            )
            return Handled(_done("stale"), "button_stale", "Tombol ini sudah tidak berlaku", NO_KEYBOARD)
        try:
            position = await store.void_transaction(
                session,
                tx,
                reason="dibatalkan lewat tombol" if reason == "undo" else "hapus_transaksi",
                now=now,
            )
        except LedgerError as exc:
            raise LedgerError("void_blocked", seq=seq, cause=exc.reason) from exc
        store.resolve_pending(pending, status="confirmed", now=now, result={"update_id": update.update_id})
        question = await store.open_question(session, now=now)
        if question is not None and int(question.payload.get("seq") or 0) == seq:
            store.resolve_pending(question, status="cancelled", now=now, result={"by": "voided"})
        portfolio = await store.transaction_portfolio(session, tx)
        data = {"seq": seq, "asset": tx.asset_symbol, "portfolio": portfolio.code}
        data["position"] = position_view(tx.asset_symbol, position)
        action_name = "undone" if reason == "undo" else "voided"
        text = "Transaksi dibatalkan" if reason == "undo" else "Transaksi di-void"
        return Handled(_done(action_name, **data), action_name, text, NO_KEYBOARD)

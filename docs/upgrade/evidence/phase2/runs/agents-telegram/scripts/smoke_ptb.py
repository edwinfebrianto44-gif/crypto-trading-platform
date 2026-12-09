"""Offline smoke test for python-telegram-bot 22.8 (venv 'ptbnopin': httpx 0.28.1 because PTB needs httpx<0.29).

A fake BaseRequest answers Bot API calls, so the real PTB pipeline runs without network:
(a) Application.process_update for each sample update, (b) Updater.start_polling inside our own event loop
(initialize/start/updater.start_polling/stop/shutdown, no run_polling), checking the getUpdates offsets.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
import warnings
from importlib.metadata import version
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    ApplicationBuilder,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    TypeHandler,
    filters,
)
from telegram.request import BaseRequest, RequestData

sys.path.insert(0, str(Path(__file__).resolve().parent))
import botlogic as bl  # noqa: E402
from samples import BOT, OWNER, UPDATES  # noqa: E402

warnings.simplefilter("ignore")  # PTBUserWarning about per_message in ConversationHandler


class FakeRequest(BaseRequest):
    def __init__(self, batches: list[list[dict]] | None = None) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.batches = list(batches or [])
        self.msg_id = 100

    async def initialize(self) -> None:
        return None

    async def shutdown(self) -> None:
        return None

    @property
    def read_timeout(self) -> float | None:
        return 5.0

    async def do_request(self, url: str, method: str, request_data: RequestData | None = None,
                         read_timeout=None, write_timeout=None, connect_timeout=None, pool_timeout=None):  # noqa: ANN001
        api = url.rsplit("/", 1)[-1]
        params = dict(request_data.parameters) if request_data else {}
        self.calls.append((api, params))
        if api == "getMe":
            result: object = BOT
        elif api == "getUpdates":
            if self.batches:
                result = self.batches.pop(0)
            else:
                await asyncio.sleep(0.02)
                result = []
        elif api in ("deleteWebhook", "answerCallbackQuery"):
            result = True
        elif api in ("sendMessage", "editMessageText"):
            self.msg_id += 1
            result = {"message_id": int(params.get("message_id", self.msg_id)), "date": 0, "from": BOT,
                      "chat": {"id": int(params["chat_id"]), "type": "private"}, "text": params.get("text", "")}
        else:
            result = True
        return 200, json.dumps({"ok": True, "result": result}).encode()


ASK_PRICE, CONFIRM = range(2)


class Tracker:
    def __init__(self) -> None:
        self.dropped: list[int] = []
        self.processed: set[int] = set()
        self.ledger: list[dict] = []
        self.llm_fallbacks = 0


def build_app(req: FakeRequest, tr: Tracker) -> Application:
    app = ApplicationBuilder().token("123456:TEST-not-a-real-token").request(req).get_updates_request(req).build()
    owner = filters.User(user_id=OWNER) & filters.ChatType.PRIVATE

    async def gate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = update.effective_user
        if user is None or user.id != OWNER or update.update_id in tr.processed:
            tr.dropped.append(update.update_id)
            raise ApplicationHandlerStop
        tr.processed.add(update.update_id)

    def keyboard(draft_id: str) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup([[InlineKeyboardButton("Konfirmasi", callback_data=f"trx:ok:{draft_id}"),
                                      InlineKeyboardButton("Batal", callback_data=f"trx:no:{draft_id}")]])

    async def beli(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        asset, nominal = context.args[0].upper(), bl.parse_idr(context.args[1])
        context.user_data["draft"] = {"id": str(update.update_id), "intent": "beli", "asset": asset,
                                      "amount_idr": str(nominal)}
        await update.message.reply_text(f"Harga beli per {asset} dalam Rp? (atau /batal)")
        return ASK_PRICE

    async def got_price(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        price = bl.parse_idr(update.message.text)
        d = context.user_data["draft"]
        intent = bl.TradeIntent(d["intent"], d["asset"], bl.Decimal(d["amount_idr"]), None, price)
        d["price_idr"] = str(price)
        await update.message.reply_text(bl.draft_summary(intent), parse_mode=ParseMode.HTML,
                                        reply_markup=keyboard(d["id"]))
        return CONFIRM

    async def nl_trade(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        it = bl.parse_trade_nl(update.message.text)
        context.user_data["draft"] = {"id": str(update.update_id), "intent": it.intent, "asset": it.asset,
                                      "amount_idr": str(it.amount_idr)}
        await update.message.reply_text(bl.draft_summary(it), parse_mode=ParseMode.HTML,
                                        reply_markup=keyboard(str(update.update_id)))
        return CONFIRM

    async def on_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        q = update.callback_query
        await q.answer()
        action, _, draft_id = q.data.removeprefix("trx:").partition(":")
        d = context.user_data.pop("draft", None)
        if d and d["id"] == draft_id and action == "ok":
            tr.ledger.append(d)
            await q.edit_message_text("Transaksi tercatat.")
        else:
            await q.edit_message_text("Dibatalkan.")
        return ConversationHandler.END

    async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        context.user_data.pop("draft", None)
        await update.message.reply_text("Dibatalkan.")
        return ConversationHandler.END

    async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.message.reply_text(bl.HELP, parse_mode=ParseMode.HTML)

    async def portfolio(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        for chunk in bl.portfolio_text():
            await update.message.reply_text(chunk, parse_mode=ParseMode.HTML)

    async def detail(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.message.reply_text(f"<b>{context.args[0].upper()}</b>: detail (contoh)", parse_mode=ParseMode.HTML)

    async def fallback_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        tr.llm_fallbacks += 1
        await update.message.reply_text("Belum paham. Coba /help (pesan ini akan dicoba diproses AI).")

    app.add_handler(TypeHandler(Update, gate), group=-1)
    app.add_handler(ConversationHandler(
        entry_points=[CommandHandler("beli", beli, filters=owner, has_args=2),
                      MessageHandler(filters.Regex(bl.NL_TRADE) & owner, nl_trade)],
        states={ASK_PRICE: [MessageHandler(filters.TEXT & ~filters.COMMAND, got_price)],
                CONFIRM: [CallbackQueryHandler(on_confirm, pattern=r"^trx:(ok|no):")]},
        fallbacks=[CommandHandler("batal", cancel)],
        conversation_timeout=300,
    ))
    app.add_handler(CommandHandler(["help", "start"], help_cmd, filters=owner))
    app.add_handler(CommandHandler("portfolio", portfolio, filters=owner))
    app.add_handler(CommandHandler("detail", detail, filters=owner, has_args=True))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & owner, fallback_text))
    return app


def summarize(req: FakeRequest, tr: Tracker) -> dict:
    sends = [c for c in req.calls if c[0] == "sendMessage"]
    return {
        "sendMessage_calls": len(sends),
        "replies_to_stranger": sum(1 for c in sends if int(c[1]["chat_id"]) != OWNER),
        "dropped_by_gate": tr.dropped,
        "ledger": tr.ledger,
        "answerCallbackQuery": sum(1 for c in req.calls if c[0] == "answerCallbackQuery"),
        "edits": [c[1].get("text") for c in req.calls if c[0] == "editMessageText"],
        "llm_fallbacks": tr.llm_fallbacks,
        "keyboard_sent": next((c[1].get("reply_markup") for c in sends if c[1].get("reply_markup")), None),
    }


async def main() -> int:
    out: dict = {"python-telegram-bot": version("python-telegram-bot"), "httpx": version("httpx")}
    # (a) process_update
    req, tr = FakeRequest(), Tracker()
    app = build_app(req, tr)
    t0 = time.perf_counter()
    async with app:  # initialize() + shutdown(); calls getMe through the fake request
        for raw in UPDATES:
            await app.process_update(Update.de_json(raw, app.bot))
    out["a_process_update"] = summarize(req, tr) | {"elapsed_s": round(time.perf_counter() - t0, 3)}

    # (b) polling inside our own loop, updates delivered in two batches
    req2, tr2 = FakeRequest(batches=[UPDATES[:4], UPDATES[4:]]), Tracker()
    app2 = build_app(req2, tr2)
    t0 = time.perf_counter()
    await app2.initialize()
    await app2.start()
    await app2.updater.start_polling(poll_interval=0.0, timeout=1, allowed_updates=["message", "callback_query"])
    for _ in range(200):
        if len(tr2.processed) + len(tr2.dropped) >= len(UPDATES):
            break
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.1)
    await app2.updater.stop()
    await app2.stop()
    await app2.shutdown()
    offsets = [c[1].get("offset") for c in req2.calls if c[0] == "getUpdates"]
    out["b_polling"] = summarize(req2, tr2) | {
        "getUpdates_offsets_sent": offsets[:6] + (["..."] if len(offsets) > 6 else []) + offsets[-2:],
        "getUpdates_calls": len(offsets),
        "elapsed_s": round(time.perf_counter() - t0, 3),
        "api_methods_seen": sorted({c[0] for c in req2.calls}),
    }
    out["checks"] = {
        "a_no_reply_to_stranger": out["a_process_update"]["replies_to_stranger"] == 0,
        "a_ledger_once": len(out["a_process_update"]["ledger"]) == 1,
        "a_llm_fallback_once": out["a_process_update"]["llm_fallbacks"] == 1,
        "b_all_processed": len(out["b_polling"]["ledger"]) == 1,
        "b_offset_advanced_to_1011": 1011 in offsets,
    }
    print(json.dumps(out, indent=1, default=str, ensure_ascii=False))
    return 0 if all(out["checks"].values()) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

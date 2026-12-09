"""Offline smoke test for aiogram 3.34.0 with the project pins (pydantic 2.14.4).

A fake BaseSession answers Bot API calls. (a) Dispatcher.feed_raw_update per sample update; (b)
Dispatcher.start_polling(handle_signals=False) as a task inside our own loop, stopped with stop_polling().
FSM (MemoryStorage) handles the multi-step /beli flow; an outer middleware enforces the allowlist and dedupe.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from importlib.metadata import version
from pathlib import Path
from typing import Any

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import TelegramMethod
from aiogram.types import CallbackQuery, Message, Update
from aiogram.utils.keyboard import InlineKeyboardBuilder

sys.path.insert(0, str(Path(__file__).resolve().parent))
import botlogic as bl  # noqa: E402
from samples import BOT, OWNER, UPDATES  # noqa: E402


class FakeSession(BaseSession):
    def __init__(self, batches: list[list[dict]] | None = None) -> None:
        super().__init__()
        self.calls: list[tuple[str, dict]] = []
        self.batches = list(batches or [])
        self.msg_id = 100

    async def close(self) -> None:
        return None

    async def stream_content(self, url, headers=None, timeout=30, chunk_size=65536, raise_for_status=True):  # noqa: ANN001
        if False:  # pragma: no cover
            yield b""

    async def make_request(self, bot: Bot, method: TelegramMethod[Any], timeout: int | None = None) -> Any:
        api = method.__api_method__
        # Same conversion as AiohttpSession.build_form_data: resolves bot defaults (parse_mode etc.).
        params: dict[str, Any] = {}
        for key, value in method.model_dump(warnings=False).items():
            prepared = self.prepare_value(value, bot=bot, files={}, _dumps_json=False)
            if prepared is not None:
                params[key] = prepared
        self.calls.append((api, params))
        if api == "getMe":
            # aiogram 3.34 validates getMe as BotFullInfo; these flags are required there.
            flags = ["can_join_groups", "can_read_all_group_messages", "supports_guest_queries",
                     "supports_inline_queries", "needs_inline_query_location", "can_connect_to_business",
                     "has_main_web_app", "has_topics_enabled", "allows_users_to_create_topics",
                     "has_topic_sidebar", "can_manage_bots", "supports_join_request_queries"]
            result: Any = {**BOT, **dict.fromkeys(flags, False)}
        elif api == "getUpdates":
            if self.batches:
                result = self.batches.pop(0)
            else:
                await asyncio.sleep(0.02)
                result = []
        elif api in ("sendMessage", "editMessageText"):
            self.msg_id += 1
            result = {"message_id": params.get("message_id", self.msg_id), "date": 0, "from": BOT,
                      "chat": {"id": params["chat_id"], "type": "private"}, "text": params.get("text", "")}
        else:
            result = True
        response = self.check_response(bot=bot, method=method, status_code=200,
                                       content=json.dumps({"ok": True, "result": result}))
        return response.result


class Beli(StatesGroup):
    ask_price = State()
    confirm = State()


class Tracker:
    def __init__(self) -> None:
        self.dropped: list[int] = []
        self.processed: set[int] = set()
        self.ledger: list[dict] = []
        self.llm_fallbacks = 0


def build(tr: Tracker) -> Dispatcher:
    dp = Dispatcher(storage=MemoryStorage())
    router = Router()

    async def gate(handler, event: Update, data: dict):  # noqa: ANN001, ANN202
        src = event.message or event.callback_query
        user = getattr(src, "from_user", None)
        if user is None or user.id != OWNER or event.update_id in tr.processed:
            tr.dropped.append(event.update_id)
            return None
        tr.processed.add(event.update_id)
        return await handler(event, data)

    dp.update.outer_middleware(gate)

    def keyboard(draft_id: str):  # noqa: ANN202
        kb = InlineKeyboardBuilder()
        kb.button(text="Konfirmasi", callback_data=f"trx:ok:{draft_id}")
        kb.button(text="Batal", callback_data=f"trx:no:{draft_id}")
        return kb.as_markup()

    @router.message(Command("beli"))
    async def beli(message: Message, command: CommandObject, state: FSMContext, event_update: Update) -> None:
        asset, nominal = command.args.split()
        await state.set_state(Beli.ask_price)
        await state.update_data(draft={"id": str(event_update.update_id), "intent": "beli", "asset": asset.upper(),
                                       "amount_idr": str(bl.parse_idr(nominal))})
        await message.answer(f"Harga beli per {asset.upper()} dalam Rp? (atau /batal)")

    @router.message(Command("batal"))
    async def batal(message: Message, state: FSMContext) -> None:
        await state.clear()
        await message.answer("Dibatalkan.")

    @router.message(Beli.ask_price, F.text)
    async def got_price(message: Message, state: FSMContext) -> None:
        d = (await state.get_data())["draft"]
        price = bl.parse_idr(message.text)
        d["price_idr"] = str(price)
        await state.update_data(draft=d)
        await state.set_state(Beli.confirm)
        it = bl.TradeIntent(d["intent"], d["asset"], bl.Decimal(d["amount_idr"]), None, price)
        await message.answer(bl.draft_summary(it), reply_markup=keyboard(d["id"]))

    @router.message(F.text.regexp(bl.NL_TRADE))
    async def nl_trade(message: Message, state: FSMContext, event_update: Update) -> None:
        it = bl.parse_trade_nl(message.text)
        await state.set_state(Beli.confirm)
        await state.update_data(draft={"id": str(event_update.update_id), "intent": it.intent, "asset": it.asset,
                                       "amount_idr": str(it.amount_idr)})
        await message.answer(bl.draft_summary(it), reply_markup=keyboard(str(event_update.update_id)))

    @router.callback_query(Beli.confirm, F.data.startswith("trx:"))
    async def on_confirm(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        action, _, draft_id = callback.data.removeprefix("trx:").partition(":")
        d = (await state.get_data()).get("draft")
        await state.clear()
        if d and d["id"] == draft_id and action == "ok":
            tr.ledger.append(d)
            await callback.message.edit_text("Transaksi tercatat.")
        else:
            await callback.message.edit_text("Dibatalkan.")

    @router.message(Command("help", "start"))
    async def help_cmd(message: Message) -> None:
        await message.answer(bl.HELP)

    @router.message(Command("portfolio"))
    async def portfolio(message: Message) -> None:
        for chunk in bl.portfolio_text():
            await message.answer(chunk)

    @router.message(Command("detail"))
    async def detail(message: Message, command: CommandObject) -> None:
        await message.answer(f"<b>{(command.args or '').upper()}</b>: detail (contoh)")

    @router.message(F.text)
    async def fallback(message: Message) -> None:
        tr.llm_fallbacks += 1
        await message.answer("Belum paham. Coba /help (pesan ini akan dicoba diproses AI).")

    dp.include_router(router)
    return dp


def summarize(s: FakeSession, tr: Tracker) -> dict:
    sends = [c for c in s.calls if c[0] == "sendMessage"]
    return {
        "sendMessage_calls": len(sends),
        "replies_to_stranger": sum(1 for c in sends if c[1]["chat_id"] != OWNER),
        "dropped_by_gate": tr.dropped,
        "ledger": tr.ledger,
        "answerCallbackQuery": sum(1 for c in s.calls if c[0] == "answerCallbackQuery"),
        "edits": [c[1].get("text") for c in s.calls if c[0] == "editMessageText"],
        "llm_fallbacks": tr.llm_fallbacks,
        "keyboard_sent": next((c[1].get("reply_markup") for c in sends if c[1].get("reply_markup")), None),
        "parse_mode_sent": next((c[1].get("parse_mode") for c in sends), None),
    }


async def main() -> int:
    out: dict = {"aiogram": version("aiogram"), "pydantic": version("pydantic"), "aiohttp": version("aiohttp")}
    s, tr = FakeSession(), Tracker()
    bot = Bot("123456:TEST-not-a-real-token", session=s, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = build(tr)
    t0 = time.perf_counter()
    for raw in UPDATES:
        await dp.feed_raw_update(bot, raw)
    out["a_feed_raw_update"] = summarize(s, tr) | {"elapsed_s": round(time.perf_counter() - t0, 3)}

    async def polling_variant(handle_as_tasks: bool) -> tuple[dict, list]:
        s2, tr2 = FakeSession(batches=[UPDATES[:4], UPDATES[4:]]), Tracker()
        bot2 = Bot("123456:TEST-not-a-real-token", session=s2, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        dp2 = build(tr2)
        t0 = time.perf_counter()
        task = asyncio.create_task(dp2.start_polling(bot2, handle_signals=False, close_bot_session=False,
                                                     handle_as_tasks=handle_as_tasks, polling_timeout=1,
                                                     allowed_updates=["message", "callback_query"]))
        for _ in range(250):  # wait until both batches were consumed and two idle polls happened
            if sum(1 for c in s2.calls if c[0] == "getUpdates") >= 4:
                break
            await asyncio.sleep(0.02)
        await asyncio.sleep(1.0)  # generous: background handler tasks must be finished before stop
        await dp2.stop_polling()
        await asyncio.wait_for(task, 5)
        offsets = [c[1].get("offset") for c in s2.calls if c[0] == "getUpdates"]
        res = summarize(s2, tr2) | {"getUpdates_offsets_sent": offsets[:4] + offsets[-1:],
                                    "getUpdates_calls": len(offsets), "elapsed_s": round(time.perf_counter() - t0, 3)}
        return res, offsets

    out["b1_polling_handle_as_tasks_True_default"], _ = await polling_variant(True)
    out["b2_polling_handle_as_tasks_False"], offsets = await polling_variant(False)
    b2 = out["b2_polling_handle_as_tasks_False"]
    out["checks"] = {
        "a_no_reply_to_stranger": out["a_feed_raw_update"]["replies_to_stranger"] == 0,
        "a_ledger_once": len(out["a_feed_raw_update"]["ledger"]) == 1,
        "a_llm_fallback_once": out["a_feed_raw_update"]["llm_fallbacks"] == 1,
        "b2_ledger_once": len(b2["ledger"]) == 1,
        "b2_llm_fallback_once": b2["llm_fallbacks"] == 1,
        "b2_offset_advanced_to_1011": 1011 in offsets,
    }
    print(json.dumps(out, indent=1, default=str, ensure_ascii=False))
    return 0 if all(out["checks"].values()) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

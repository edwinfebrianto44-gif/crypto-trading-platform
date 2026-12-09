"""Sample Bot API updates shared by the Telegram smoke tests (own httpx client, PTB, aiogram).

The owner (allowlisted) is user 123456789 in a private chat; 555000111 is a stranger.
"""

from __future__ import annotations

import json
from pathlib import Path

OWNER = 123456789
STRANGER = 555000111
BOT = {"id": 4242000000, "is_bot": True, "first_name": "CTP Bot", "username": "ctp_test_bot"}
DATE = 1796700000  # 2026-12-08


def _user(uid: int) -> dict:
    return {"id": uid, "is_bot": False, "first_name": "Owner" if uid == OWNER else "Stranger", "language_code": "id"}


def _chat(uid: int) -> dict:
    return {"id": uid, "type": "private", "first_name": "Owner" if uid == OWNER else "Stranger"}


def message(update_id: int, uid: int, text: str, message_id: int) -> dict:
    msg: dict = {"message_id": message_id, "date": DATE, "chat": _chat(uid), "from": _user(uid), "text": text}
    if text.startswith("/"):
        cmd = text.split()[0]
        msg["entities"] = [{"type": "bot_command", "offset": 0, "length": len(cmd)}]
    return {"update_id": update_id, "message": msg}


def callback(update_id: int, uid: int, data: str, message_id: int) -> dict:
    bot_msg = {"message_id": message_id, "date": DATE, "chat": _chat(uid), "from": BOT, "text": "Konfirmasi?"}
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"cbq-{update_id}",
            "from": _user(uid),
            "chat_instance": "ci-1",
            "data": data,
            "message": bot_msg,
        },
    }


UPDATES = [
    message(1001, STRANGER, "/start", 11),
    message(1002, OWNER, "/help", 12),
    message(1003, OWNER, "/beli BTC 10000", 13),
    message(1004, OWNER, "1.500.000.000", 14),
    callback(1005, OWNER, "trx:ok:1003", 101),
    message(1006, OWNER, "Saya membeli BTC Rp10.000", 15),
    callback(1007, OWNER, "trx:no:1006", 102),
    message(1008, OWNER, "/portfolio", 16),
    message(1009, OWNER, "/detail BTC", 17),
    message(1010, OWNER, "beli apa ya enaknya hari ini?", 18),
]

if __name__ == "__main__":
    out = Path(__file__).resolve().parent.parent / "samples"
    out.mkdir(exist_ok=True)
    (out / "updates.json").write_text(json.dumps(UPDATES, indent=1), encoding="utf-8")
    print(f"wrote {len(UPDATES)} updates to {out / 'updates.json'}")

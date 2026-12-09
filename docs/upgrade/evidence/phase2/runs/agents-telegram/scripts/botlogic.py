"""Framework-independent bot logic shared by the Telegram smoke tests (stdlib only).

Deterministic Indonesian parsing first; anything not understood is marked for the LLM fallback.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

MAX_LEN = 4096
COMMANDS = {
    "beli", "jual", "portfolio", "detail", "riwayat", "modal", "profit", "watchlist", "hapus_transaksi", "help",
    "start", "batal",
}

_MULT = {"rb": 1_000, "ribu": 1_000, "k": 1_000, "jt": 1_000_000, "juta": 1_000_000, "m": 1_000_000_000,
         "miliar": 1_000_000_000, "milyar": 1_000_000_000}

NL_TRADE = re.compile(
    r"^\s*(?:saya\s+)?(?P<verb>membeli|beli|menjual|jual)\s+(?P<asset>[a-z0-9]{2,10})\s+"
    r"(?:sebesar\s+|senilai\s+|seharga\s+)?rp\.?\s*(?P<num>[\d.,]+)\s*(?P<mult>rb|ribu|k|jt|juta|m|miliar|milyar)?\s*$",
    re.IGNORECASE,
)


def parse_idr(text: str) -> Decimal | None:
    """'10.000' -> 10000, '1,5 juta' -> 1500000, 'Rp10.000,50' -> 10000.50, '10rb' -> 10000."""
    s = text.strip().lower().replace("rp", "").replace(" ", "")
    m = re.fullmatch(r"([\d.,]+)(rb|ribu|k|jt|juta|m|miliar|milyar)?", s)
    if not m:
        return None
    num, mult = m.group(1), m.group(2)
    if "," in num:  # Indonesian decimal comma; dots are thousand separators
        num = num.replace(".", "").replace(",", ".")
    elif num.count(".") >= 1 and all(len(p) == 3 for p in num.split(".")[1:]):
        num = num.replace(".", "")
    try:
        value = Decimal(num)
    except InvalidOperation:
        return None
    return value * _MULT[mult] if mult else value


@dataclass(frozen=True, slots=True)
class TradeIntent:
    intent: str  # "beli" | "jual"
    asset: str
    amount_idr: Decimal | None
    quantity: Decimal | None = None
    price_idr: Decimal | None = None


def parse_trade_nl(text: str) -> TradeIntent | None:
    m = NL_TRADE.match(text)
    if not m:
        return None
    amount = parse_idr(m.group("num") + (m.group("mult") or ""))
    verb = m.group("verb").lower()
    return TradeIntent("beli" if "beli" in verb else "jual", m.group("asset").upper(), amount)


def parse_command(text: str, bot_username: str) -> tuple[str, list[str]] | None:
    if not text.startswith("/"):
        return None
    head, *args = text.split()
    name, _, target = head[1:].partition("@")
    if target and target.lower() != bot_username.lower():
        return None
    name = name.lower()
    return (name, args) if name in COMMANDS else ("unknown", [name, *args])


def fmt_idr(value: Decimal) -> str:
    q = value.quantize(Decimal("1"))
    return "Rp" + f"{int(q):,}".replace(",", ".")


def confirm_keyboard(draft_id: str) -> dict:
    data_ok, data_no = f"trx:ok:{draft_id}", f"trx:no:{draft_id}"
    assert len(data_ok.encode()) <= 64 and len(data_no.encode()) <= 64  # Bot API callback_data limit
    return {"inline_keyboard": [[{"text": "Konfirmasi", "callback_data": data_ok},
                                 {"text": "Batal", "callback_data": data_no}]]}


def draft_summary(intent: TradeIntent) -> str:
    parts = [f"<b>Konfirmasi {html.escape(intent.intent)} {html.escape(intent.asset)}</b>"]
    if intent.amount_idr is not None:
        parts.append(f"Nominal: {fmt_idr(intent.amount_idr)}")
    if intent.price_idr is not None:
        parts.append(f"Harga: {fmt_idr(intent.price_idr)} per {html.escape(intent.asset)}")
    if intent.quantity is not None:
        parts.append(f"Jumlah: {intent.quantity.normalize():f} {html.escape(intent.asset)}")
    parts.append("<i>Catatan saja, tidak ada order ke bursa.</i>")
    return "\n".join(parts)


def utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def escaped_len(s: str) -> int:
    """Conservative length: escaped HTML in UTF-16 units. Telegram counts after entity parsing (smaller),
    but the project's TelegramClient.send_message rejects len(text) > 4096 on the raw HTML string."""
    return utf16_len(html.escape(s, quote=False))


def split_plain(text: str, limit: int = MAX_LEN, measure=escaped_len) -> list[str]:  # noqa: ANN001
    """Split plain text on line boundaries so that every escaped chunk fits the limit."""
    chunks, cur = [], ""
    for line in text.split("\n"):
        while measure(line) > limit:  # pathological long line: hard split
            cut = limit // 6  # worst case: every char escapes to '&quot;'-like 6 chars
            chunks.append(line[:cut])
            line = line[cut:]
        candidate = line if not cur else cur + "\n" + line
        if measure(candidate) > limit:
            chunks.append(cur)
            cur = line
        else:
            cur = candidate
    if cur:
        chunks.append(cur)
    return chunks


def portfolio_text() -> list[str]:
    """A deliberately long report with characters that need HTML escaping."""
    lines = ["Portofolio (contoh, 300 baris):"]
    for i in range(300):
        lines.append(f"{i:03d} TOKEN<{i}> & co: 0,{i:04d} unit @ {fmt_idr(Decimal(1_500_000_000 + i))}")
    plain_chunks = split_plain("\n".join(lines))
    return [html.escape(c, quote=False) for c in plain_chunks]


HELP = (
    "<b>Perintah</b>\n/beli KOIN NOMINAL, /jual KOIN NOMINAL, /portfolio, /detail KOIN, /riwayat, /modal, /profit,"
    " /watchlist, /hapus_transaksi ID, /help\nAtau tulis: <i>Saya membeli BTC Rp10.000</i>"
)

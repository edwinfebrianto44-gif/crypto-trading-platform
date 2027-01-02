"""Telegram messages of the virtual accounts 2, 3 and 4 (docs/paper-trading/DONCHIAN.md).

It only reads the account databases, so a Telegram problem never stops trading. Every message starts with the
number, icon and name of its account; the paper run (account 1) keeps its own messages from the notifier.
What was sent is remembered after Telegram accepted it: a crash can repeat a message, never lose it.
"""

from __future__ import annotations

import asyncio
import sqlite3
import sys
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from html import escape
from pathlib import Path

import httpx

from app.core.config import ConfigError, TelegramSettings, load_settings
from app.core.resilience.backoff import TransientError
from app.core.timefmt import WIB, format_date_wib, format_wib
from app.notifier.telegram import TelegramClient, TelegramPermanentError
from app.virtual.donchian import ASSETS, SLEEVE_IDR, STATE_DIR
from app.virtual.movers import price

POLL_S = 20
MINUS = "\N{MINUS SIGN}"
SUMMARY_FROM, SUMMARY_UNTIL = time(7, 10), time(12, 0)
QUIET_FROM, QUIET_UNTIL = time(23, 0), time(6, 0)  # messages still arrive, without sound
STALE_AFTER = timedelta(hours=2)
LABEL = "<i>SIMULASI, bukan uang sungguhan</i>"
ENV_FILE = Path(__file__).resolve().parents[3] / ".env"


@dataclass(frozen=True, slots=True)
class Account:
    key: str
    title: str
    rule: str
    file: str


ACCOUNTS = (
    Account("daily", "📅 <b>AKUN 2 · HARIAN</b>", "keputusan sekali sehari, 07:00 WIB", "donchian.sqlite3"),
    Account("realtime", "⚡ <b>AKUN 3 · REALTIME</b>", "harga dicek tiap menit", "donchian-realtime.sqlite3"),
    Account(
        "fast",
        "🚀 <b>AKUN 4 · KOIN CEPAT</b>",
        "koin Indodax yang cepat, modal Rp100.000 per bulan, target +5%, stop-loss -3%, maks. 24 jam",
        "fast.sqlite3",
    ),
)


@dataclass(frozen=True, slots=True)
class Message:
    keys: tuple[str, ...]
    text: str


def rupiah(value: Decimal, *, sign: bool = False) -> str:
    text = f"{abs(value):,.0f}".replace(",", ".")
    prefix = MINUS if value < 0 else "+" if sign and value > 0 else ""
    return f"{prefix}Rp{text}"


def percent(value: Decimal) -> str:
    text = f"{abs(value):.2f}".replace(".", ",")
    return f"{MINUS if value < 0 else '+'}{text}%"


def _at(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, UTC)


def _connect(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=30)


def _value_line(db: sqlite3.Connection) -> tuple[str, datetime | None]:
    row = db.execute("SELECT ts_ms, liquidation FROM equity ORDER BY ts_ms DESC LIMIT 1").fetchone()
    if row is None:
        return "Saldo: belum ada data", None
    value, initial, paid_in = Decimal(row[1]), SLEEVE_IDR * len(ASSETS), ""
    if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'deposits'").fetchone():
        deposits = db.execute("SELECT amount FROM deposits").fetchall()
        initial = sum((Decimal(a) for (a,) in deposits), Decimal(0))
        paid_in = f" dari modal {rupiah(initial)}"
    change = value - initial
    result = f"{percent(change / initial * 100)}, {rupiah(change, sign=True)}"
    line = f"Saldo: <b>{rupiah(value)}</b> ({result}){paid_in}"
    return line, _at(row[0])


def trades(account: Account, db: sqlite3.Connection) -> list[Message]:
    """One message per fill, oldest first."""
    found = []
    paid: dict[str, Decimal] = {}
    rows = db.execute("SELECT asset, fill_ms, side, mid_idr, cash FROM fills ORDER BY fill_ms, rowid")
    notes = {}
    if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'notes'").fetchone():
        notes = {(a, ms): escape(n) for a, ms, n in db.execute("SELECT asset, fill_ms, note FROM notes")}
    for asset, fill_ms, side, mid, cash_text in rows.fetchall():
        note = notes.get((asset, fill_ms))
        cash = Decimal(cash_text)
        lines = [account.title]
        if side == "buy":
            paid[asset] = cash
            lines += [
                f"🟢 <b>BELI {asset}</b> {rupiah(cash)}",
                note or "Alasan: harga menembus titik tertinggi 20 hari",
            ]
        else:
            lines += [f"🔴 <b>JUAL {asset}</b> {rupiah(cash)}"]
            if asset in paid:
                result = cash - paid.pop(asset)
                word = "Untung" if result >= 0 else "Rugi"
                lines.append(f"{word}: <b>{rupiah(result, sign=True)}</b> (setelah biaya)")
            lines.append(note or "Alasan: harga turun di bawah titik terendah 10 hari")
        lines += [
            f"Harga: Rp{price(mid)} · {format_wib(_at(fill_ms), with_utc=False)}",
            _value_line(db)[0],
            LABEL,
        ]
        found.append(Message((f"{account.key}:{asset}:{fill_ms}",), "\n".join(lines)))
    return found


def _section(account: Account, db: sqlite3.Connection, now: datetime) -> list[str]:
    value, stamp = _value_line(db)
    held: list[str] = []
    cash: list[str] = []
    for asset, quantity in db.execute("SELECT asset, quantity FROM sleeves"):
        (held if Decimal(quantity) > 0 else cash).append(asset)
    since = int((now - timedelta(days=1)).timestamp() * 1000)
    count = db.execute("SELECT count(*) FROM fills WHERE fill_ms > ?", (since,)).fetchone()[0]
    lines = [
        account.title,
        f"({account.rule})",
        value,
        f"Dipegang: {', '.join(held) or 'tidak ada'}",
        f"Menunggu sinyal beli: {', '.join(cash) or 'tidak ada'}",
        f"Transaksi 24 jam: {count}",
    ]
    if stamp is None or now - stamp > STALE_AFTER:
        when = format_wib(stamp, with_utc=False) if stamp else "belum pernah"
        lines.append(f"⚠️ Data tidak baru, terakhir {when}")
    return lines


def summary(databases: Sequence[tuple[Account, sqlite3.Connection]], now: datetime, key: str) -> Message:
    lines = [f"📊 <b>RINGKASAN AKUN VIRTUAL</b> · {format_date_wib(now)}"]
    for account, db in databases:
        lines += ["", *_section(account, db, now)]
    lines += ["", "Akun 1 (uji lama) punya laporan sendiri: <b>LAPORAN HARIAN PAPER TRADING</b>.", LABEL]
    return Message((key,), "\n".join(lines))


def is_quiet(now: datetime) -> bool:
    clock = now.astimezone(WIB).time()
    return clock >= QUIET_FROM or clock < QUIET_UNTIL


class Notifier:
    def __init__(self, telegram: TelegramClient, chat_id: int, state_dir: Path = STATE_DIR) -> None:
        self._telegram, self._chat_id, self._dir = telegram, chat_id, state_dir
        self._sent = sqlite3.connect(state_dir / "notify.sqlite3", isolation_level=None, timeout=30)
        self._sent.execute("CREATE TABLE IF NOT EXISTS sent (key TEXT PRIMARY KEY, at TEXT NOT NULL)")

    def close(self) -> None:
        self._sent.close()

    def _is_sent(self, key: str) -> bool:
        return self._sent.execute("SELECT 1 FROM sent WHERE key = ?", (key,)).fetchone() is not None

    def pending(self, now: datetime) -> list[Message]:
        databases = [(a, _connect(self._dir / a.file)) for a in ACCOUNTS if (self._dir / a.file).exists()]
        try:
            messages = [m for a, db in databases for m in trades(a, db)]
            if not self._is_sent("started"):
                # First start: one overview instead of a message for every older trade.
                overview = summary(databases, now, "started")
                return [
                    Message(
                        (*overview.keys, "started:fast", *(k for m in messages for k in m.keys)),
                        overview.text,
                    )
                ]
            if any(a.key == "fast" for a, _ in databases) and not self._is_sent("started:fast"):
                messages.append(summary(databases, now, "started:fast"))
            local = now.astimezone(WIB)
            if databases and SUMMARY_FROM <= local.time() < SUMMARY_UNTIL:
                messages.append(summary(databases, now, f"summary:{local.date()}"))
            return [m for m in messages if not self._is_sent(m.keys[0])]
        finally:
            for _, db in databases:
                db.close()

    async def step(self, now: datetime) -> int:
        messages = self.pending(now)
        for message in messages:
            await self._telegram.send_message(self._chat_id, message.text, disable_notification=is_quiet(now))
            self._sent.executemany(
                "INSERT OR IGNORE INTO sent VALUES (?, ?)", [(k, now.isoformat()) for k in message.keys]
            )
        return len(messages)


def telegram_settings(env_file: Path = ENV_FILE) -> TelegramSettings:
    """Only the two Telegram values of the project's .env; the other secrets are not kept."""
    values = {}
    for line in env_file.read_text(encoding="utf-8").splitlines():
        name, separator, value = line.partition("=")
        if separator and name.strip() in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
            values[name.strip().removeprefix("TELEGRAM_").lower()] = value.strip().strip("\"'")
    return load_settings(TelegramSettings, **values)


async def run() -> None:
    settings = telegram_settings()
    async with httpx.AsyncClient(timeout=settings.timeout_s) as http:
        client = TelegramClient(http, settings.bot_token.get_secret_value(), api_base=settings.api_base)
        with closing(Notifier(client, settings.require_chat_id())) as notifier:
            while True:
                wait: float = POLL_S
                try:
                    if count := await notifier.step(datetime.now(UTC)):
                        print(f"{count} pesan terkirim", flush=True)
                except (TransientError, TelegramPermanentError, sqlite3.Error) as exc:
                    print(f"belum terkirim, dicoba lagi: {exc}", file=sys.stderr, flush=True)
                    wait = max(60.0, getattr(exc, "retry_after_s", None) or 0)
                await asyncio.sleep(wait)


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except (ConfigError, OSError) as exc:
        sys.exit(f"tidak bisa mulai: {exc}")

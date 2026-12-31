"""Messages of the virtual accounts: distinct accounts, no repeats, retry after a failed send."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.core.resilience.backoff import TransientError
from app.virtual.donchian import open_db
from app.virtual.notify import ACCOUNTS, MINUS, Notifier, telegram_settings

NOW = datetime(2027, 1, 2, 8, 0, tzinfo=UTC)  # 15:00 WIB, outside the summary window


class FakeTelegram:
    def __init__(self) -> None:
        self.sent: list[tuple[str, bool]] = []
        self.fail = False

    async def send_message(self, chat_id: int, text: str, *, disable_notification: bool = False) -> int:
        if self.fail:
            raise TransientError("offline")
        self.sent.append((text, disable_notification))
        return 1


def add_fill(folder: Path, file: str, side: str, cash: str, at: datetime) -> None:
    db = open_db(folder / file)
    ms = int(at.timestamp() * 1000)
    db.execute(
        "INSERT INTO fills VALUES ('BTC', ?, ?, ?, '0.1', '900000000', '1', '1', '0', '1', ?)",
        (ms, ms, side, cash),
    )
    db.execute("INSERT OR REPLACE INTO equity VALUES (?, '495000.00')", (ms,))
    db.close()


@pytest.fixture
def setup(tmp_path: Path) -> Any:
    for account in ACCOUNTS:
        open_db(tmp_path / account.file).close()
    telegram = FakeTelegram()
    notifier = Notifier(telegram, 1, tmp_path)  # type: ignore[arg-type]
    yield tmp_path, telegram, notifier
    notifier.close()


async def test_first_start_sends_one_overview_and_no_old_trades(setup: Any) -> None:
    folder, telegram, notifier = setup
    add_fill(folder, "donchian-realtime.sqlite3", "buy", "100000.00", NOW)
    assert await notifier.step(NOW) == 1
    text = telegram.sent[0][0]
    assert "AKUN 2 · HARIAN" in text
    assert "AKUN 3 · REALTIME" in text
    assert "SIMULASI" in text
    assert await notifier.step(NOW) == 0


async def test_each_trade_names_its_account_and_is_sent_once(setup: Any) -> None:
    folder, telegram, notifier = setup
    await notifier.step(NOW)
    telegram.sent.clear()
    add_fill(folder, "donchian.sqlite3", "buy", "100000.00", NOW)
    add_fill(folder, "donchian-realtime.sqlite3", "buy", "100000.00", NOW)
    add_fill(folder, "donchian-realtime.sqlite3", "sell", "91500.00", NOW + timedelta(minutes=5))
    telegram.fail = True
    with pytest.raises(TransientError):
        await notifier.step(NOW)
    telegram.fail = False
    assert await notifier.step(NOW) == 3
    assert await notifier.step(NOW) == 0
    texts = [t for t, _ in telegram.sent]
    assert [("AKUN 2" in t, "AKUN 3" in t) for t in texts] == [(True, False), (False, True), (False, True)]
    assert "BELI BTC" in texts[0]
    assert "JUAL BTC" in texts[2]
    assert f"Rugi: <b>{MINUS}Rp8.500</b>" in texts[2]
    assert f"Saldo: <b>Rp495.000</b> ({MINUS}1,00%, {MINUS}Rp5.000)" in texts[2]


async def test_daily_summary_once_in_the_morning_and_silent_nights(setup: Any) -> None:
    folder, telegram, notifier = setup
    await notifier.step(NOW)
    telegram.sent.clear()
    morning = datetime(2027, 1, 3, 0, 10, tzinfo=UTC)  # 07:10 WIB
    assert await notifier.step(morning - timedelta(minutes=1)) == 0
    assert await notifier.step(morning) == 1
    assert "Data tidak baru" in telegram.sent[0][0]
    assert await notifier.step(morning + timedelta(minutes=5)) == 0
    night = datetime(2027, 1, 3, 17, 0, tzinfo=UTC)  # 00:00 WIB
    add_fill(folder, "donchian.sqlite3", "buy", "100000.00", night)
    await notifier.step(night)
    assert telegram.sent[-1][1] is True


def test_settings_come_from_the_env_file(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("OTHER=x\nTELEGRAM_BOT_TOKEN='123456789:" + "a" * 35 + "'\nTELEGRAM_CHAT_ID=42\n")
    assert telegram_settings(env).require_chat_id() == 42

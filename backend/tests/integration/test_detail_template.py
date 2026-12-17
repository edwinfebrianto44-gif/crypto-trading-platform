"""Full ``/detail <ASET>`` (M7) through the bot: risk from the runner's stored state, scenarios, technical
context and news, rendered by the portfolio template."""

from __future__ import annotations

from typing import Any

import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import FakeClock
from app.notifier.messages import NotificationKind
from app.notifier.templates import render
from tests.integration.test_portfolio_flow import Bot
from tests.integration.test_risk_flow import T0, FakeLevels, held_btc, runner

pytestmark = pytest.mark.integration


async def test_detail_shows_the_stored_risk_level_and_scenarios(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, markets: Any
) -> None:
    clock = FakeClock(T0)
    bot, _ = await held_btc(sessions, redis_client, clock)
    await runner(sessions, redis_client, clock, FakeLevels()).run_once()
    clock.advance(30)

    reply = await bot.send("/detail BTC")
    assert reply.kind is NotificationKind.REPLY_PORTFOLIO_POSITIONS
    context = reply.data["context"]
    assert context["risk"]["level"] == "NORMAL"
    assert context["risk"]["level_since"] == T0.isoformat()
    assert context["technical"]["trends"] == {"15m": None, "1h": "up", "4h": "up"}
    assert context["technical"]["s1_idr"] == "1520000"  # 95 USDT x 16000, stored by the runner
    assert context["news"] == []

    lines = render(reply, produced_at=clock.now()).splitlines()
    risk = next(line for line in lines if line.startswith("Risiko:"))
    assert risk == (
        "Risiko: NORMAL sejak 16 Des 2026 14:30 WIB · 0 ya · 8 tidak · 2 tidak diketahui (risk_rules v1)"
    )
    scenarios = next(line for line in lines if line.startswith("Skenario:"))
    assert scenarios.startswith("Skenario: Normal Rp")
    assert "← cut-loss" in scenarios
    assert "impas Rp1.609." in scenarios  # 1.6M / (1 x 0.9939051)
    technical = next(line for line in lines if line.startswith("Teknikal:"))
    assert technical.startswith("Teknikal: tren 15m belum diketahui · 1h naik · 4h naik · S1 Rp1.520.000 (")
    assert "Berita terkonfirmasi 24 jam: 0" in lines
    assert lines[-1] == "Informasi, bukan saran. Keputusan dan eksekusi di tangan Anda."
    assert "jual sekarang" not in "\n".join(lines).lower()


async def test_detail_without_a_runner_pass_still_answers(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, markets: Any
) -> None:
    clock = FakeClock(T0)
    bot = Bot(sessions, redis_client, clock)
    await bot.send("/beli ETH 25000")  # no candles, no prices, no quantity
    reply = await bot.send("/detail ETH")
    assert reply.data["context"]["risk"]["level"] == "INSUFFICIENT"
    text = render(reply, produced_at=clock.now())
    assert "Risiko: BELUM CUKUP BUKTI" in text
    assert "jual sekarang" not in text.lower()

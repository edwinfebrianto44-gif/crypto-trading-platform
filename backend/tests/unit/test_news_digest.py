"""News digest: the on/off switch, feed parsing, the Gemini prompt (summary only), and the message built
from code data."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.core.clock import FakeClock
from app.core.config import IntelSettings, NewsSettings, load_settings
from app.core.resilience.watchdog import Watchdog
from app.notifier.messages import NotificationKind, NotificationRequest
from app.notifier.templates import SIGNALS_IN_TEST, render
from app.services import news
from app.services.news import NewsItem, NewsService, clean_summary, parse_feed, summary_prompt

NOW = datetime(2026, 12, 9, 23, 12, tzinfo=UTC)  # 10 Dec 06:12 WIB


async def test_digest_is_off_by_default_and_the_service_idles_until_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("NEWS_DIGEST_ENABLED", raising=False)
    settings = load_settings(NewsSettings)
    assert settings.digest_enabled is False
    clock = FakeClock(NOW)
    # No Redis, database or HTTP client: the idle service must not need them.
    ctx = SimpleNamespace(clock=clock, watchdog=Watchdog(clock), stopping=asyncio.Event())
    task = asyncio.create_task(NewsService(settings).run(ctx))  # type: ignore[arg-type]
    await asyncio.sleep(0.01)
    assert not task.done()
    # No watched loop, so a day without activity never stops the heartbeat.
    clock.advance(24 * 3600)
    assert ctx.watchdog.stalled() == []
    ctx.stopping.set()
    await asyncio.wait_for(task, timeout=1)


async def test_with_intel_disabled_the_service_idles_without_loops() -> None:
    clock = FakeClock(NOW)
    ctx = SimpleNamespace(clock=clock, watchdog=Watchdog(clock), stopping=asyncio.Event())
    service = NewsService(load_settings(NewsSettings), IntelSettings(enabled=False))
    task = asyncio.create_task(service.run(ctx))  # type: ignore[arg-type]
    await asyncio.sleep(0.01)
    assert not task.done()
    assert ctx.watchdog.registered() == []
    ctx.stopping.set()
    await asyncio.wait_for(task, timeout=1)


def test_digest_can_be_turned_back_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEWS_DIGEST_ENABLED", "true")
    assert load_settings(NewsSettings).digest_enabled is True


MARKETS = [
    {
        "asset": "BTC",
        "price": 50366.9,
        "price_at": "2026-12-09T23:00:00+00:00",
        "change_24h_pct": 5.89,
        "rsi_4h": 57.94,
        "trend_4h": "down",
        "indicators_at": "2026-12-09T20:00:00+00:00",
    },
    {
        "asset": "XRP",
        "price": 0.8213,
        "price_at": "2026-12-09T23:00:00+00:00",
        "change_24h_pct": -1.2,
        "rsi_4h": None,
        "trend_4h": None,
        "indicators_at": "2026-12-09T20:00:00+00:00",
    },
]


def digest(**data: object) -> str:
    return render(NotificationRequest(kind=NotificationKind.NEWS_DIGEST, data=data), produced_at=NOW)


def test_digest_states_market_facts_with_their_candle_times_and_no_decision() -> None:
    text = digest(
        count=2,
        markets=MARKETS,
        fear_greed={"value": 5, "classification": "Extreme Fear"},
        summary="• ETF bitcoin mencatat arus masuk (CoinDesk).",
        headlines=[],
    )
    assert "PANTAUAN KRIPTO" in text
    assert "(AJAIB)" not in text
    assert "<b>BTC</b> $50.366,90 · 24 jam +5,89% · RSI 4j 57,9 · tren 4j turun" in text
    assert "<b>XRP</b> $0,821300 · 24 jam −1,20%" in text  # noqa: RUF001 - typographic minus on purpose
    assert "penutupan candle 1 jam pukul 06:00 WIB" in text
    assert "candle 4 jam yang tutup 03:00 WIB" in text
    assert "Fear &amp; Greed: 5/100 (Extreme Fear)" in text
    assert "ringkasan Gemini" in text
    assert SIGNALS_IN_TEST in text
    for word in ("HOLD", "BELI —", "JUAL —"):
        assert word not in text


def test_digest_without_a_summary_lists_the_headlines() -> None:
    text = digest(
        count=1,
        markets=MARKETS[:1],
        fear_greed=None,
        summary=None,
        headlines=[{"source": "Decrypt", "title": "SEC <b>delays</b> ruling"}],
    )
    assert "tanpa ringkasan LLM" in text
    assert "• SEC &lt;b&gt;delays&lt;/b&gt; ruling (Decrypt)" in text
    assert "Fear" not in text


def test_old_digest_payload_still_renders() -> None:
    assert "• BTC menguat." in digest(count=1, summary="• BTC menguat.")


def test_prompt_asks_for_a_summary_only() -> None:
    prompt = summary_prompt([NewsItem("CoinDesk", "Bitcoin ETF inflows", "", "")])
    assert "Bitcoin ETF inflows" in prompt
    assert "Jangan memberi saran beli, jual, atau tahan" in prompt
    assert "BELI" not in prompt
    assert "RSI" not in prompt
    assert "Forum" not in prompt  # Reddit feeds were removed (RSS ended 13 Nov 2026)


def test_reddit_forum_feeds_are_gone() -> None:
    assert not hasattr(news, "FORUM_FEEDS")
    assert all("reddit" not in url for _, url in news.NEWS_FEEDS)


def test_summary_lines_that_read_like_a_decision_are_dropped() -> None:
    raw = "• BTC ($50,366.90): HOLD — tren turun\n• ETF bitcoin mencatat arus masuk (CoinDesk)\n\n"
    assert clean_summary(raw) == "• ETF bitcoin mencatat arus masuk (CoinDesk)"
    assert len(clean_summary("• x\n" * 1000)) <= 1200


def test_rss_and_atom_feeds_are_parsed() -> None:
    rss = """<rss><channel><item><title>Bitcoin &amp; ETFs</title><link>https://example.com/a</link>
        <description><![CDATA[<p>Flows rose.</p>]]></description></item></channel></rss>"""
    (item,) = parse_feed("CoinDesk", rss)
    assert (item.title, item.link, item.summary) == ("Bitcoin & ETFs", "https://example.com/a", "Flows rose.")
    atom = """<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry><title>BTC discussion thread</title><link href="https://reddit.com/r/Bitcoin/1" />
        <content>Market sentiment is calm today.</content></entry>
    </feed>"""
    (entry,) = parse_feed("Reddit/r/Bitcoin", atom)
    assert (entry.title, entry.link) == ("BTC discussion thread", "https://reddit.com/r/Bitcoin/1")


def test_feeds_with_entity_declarations_are_refused() -> None:
    bomb = (
        '<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;">]>'
        "<rss><channel><item><title>&b;</title></item></channel></rss>"
    )
    assert parse_feed("x", bomb) == []
    assert parse_feed("x", "not xml") == []

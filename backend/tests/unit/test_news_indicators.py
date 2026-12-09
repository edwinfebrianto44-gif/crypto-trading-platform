"""Unit tests for deterministic technical indicators and feed parsing in app.services.news."""

from __future__ import annotations

from app.services.news import compute_ema, compute_rsi, parse_feed


def test_compute_rsi_bounds() -> None:
    rising = [float(i) for i in range(1, 30)]
    falling = [float(100 - i) for i in range(1, 30)]
    assert compute_rsi(rising[:10], 14) is None
    assert compute_rsi(rising, 14) == 100.0
    assert compute_rsi(falling, 14) == 0.0


def test_compute_ema_trending() -> None:
    prices = [100.0 + i * 2.0 for i in range(60)]
    ema20 = compute_ema(prices, 20)
    ema50 = compute_ema(prices, 50)
    assert ema20 is not None and ema50 is not None
    assert ema20 > ema50


def test_parse_atom_feed_for_reddit() -> None:
    atom = """<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <title>BTC discussion thread</title>
        <link href="https://reddit.com/r/Bitcoin/1" />
        <content>Market sentiment is calm today.</content>
      </entry>
    </feed>"""
    items = parse_feed("Reddit/r/Bitcoin", atom, limit=5)
    assert len(items) == 1
    assert items[0].title == "BTC discussion thread"
    assert items[0].link == "https://reddit.com/r/Bitcoin/1"

"""Canonical URLs, publication times and titles (app/intel/normalize.py)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.intel.normalize import (
    MAX_TITLE_CHARS,
    canonical_url,
    clean_text,
    clean_title,
    parse_published,
    title_key,
    title_tokens,
)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.coindesk.com/markets/2026/12/16/x/", "https://www.coindesk.com/markets/2026/12/16/x"),
        ("http://Example.COM/Path/A", "https://example.com/Path/A"),
        ("HTTPS://example.com:443/a", "https://example.com/a"),
        ("http://example.com:80/a", "https://example.com/a"),
        ("https://example.com:8443/a", "https://example.com:8443/a"),
        ("https://user:secret@example.com/a", "https://example.com/a"),
        ("https://example.com/a#comments", "https://example.com/a"),
        ("https://example.com/", "https://example.com"),
        ("https://example.com", "https://example.com"),
        ("https://example.com/a//", "https://example.com/a"),
        (
            "https://example.com/a?utm_source=rss&utm_medium=feed&id=7&UTM_Campaign=x",
            "https://example.com/a?id=7",
        ),
        ("https://example.com/a?ref=home&fbclid=1&gclid=2&mc_cid=3&mc_eid=4", "https://example.com/a"),
        # Kept parameters keep their order and encoding; "reference" is not "ref".
        ("https://example.com/a?b=2&a=%20x&reference=1&ref", "https://example.com/a?b=2&a=%20x&reference=1"),
        ("https://example.com/a/?page=2/#top", "https://example.com/a?page=2/"),
        ("  https://example.com/a  ", "https://example.com/a"),
        ("//example.com/a", "https://example.com/a"),
        ("https://example.com./a", "https://example.com/a"),
    ],
)
def test_canonical_url(url: str, expected: str) -> None:
    assert canonical_url(url) == expected


@pytest.mark.parametrize("url", ["", "not a url", "ftp://example.com/a", "javascript:alert(1)", "https:///a"])
def test_canonical_url_rejects(url: str) -> None:
    with pytest.raises(ValueError, match="URL"):
        canonical_url(url)


def test_canonical_url_is_idempotent() -> None:
    once = canonical_url("http://WWW.Example.com/a/?utm_source=x&q=1#f")
    assert canonical_url(once) == once


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # RFC 822 (email.utils)
        ("Wed, 16 Dec 2026 09:30:24 -0500", datetime(2026, 12, 16, 14, 30, 24, tzinfo=UTC)),
        ("Wed, 9 Dec 2026 19:00:00 GMT", datetime(2026, 12, 9, 19, 0, tzinfo=UTC)),
        ("Wed, 16 Dec 2026 21:13:58 +0000", datetime(2026, 12, 16, 21, 13, 58, tzinfo=UTC)),
        ("16 Dec 2026 07:00:00 +0700", datetime(2026, 12, 16, 0, 0, tzinfo=UTC)),
        ("Wed, 16 Dec 2026 10:00:00 EST", datetime(2026, 12, 16, 15, 0, tzinfo=UTC)),
        ("  Wed, 16 Dec 2026 10:00:00 UT ", datetime(2026, 12, 16, 10, 0, tzinfo=UTC)),
        # RFC 3339 (datetime.fromisoformat)
        ("2026-12-16T01:02:03Z", datetime(2026, 12, 16, 1, 2, 3, tzinfo=UTC)),
        ("2026-12-16T07:30:00+07:00", datetime(2026, 12, 16, 0, 30, tzinfo=UTC)),
        ("2026-12-16T09:15:00.250-05:00", datetime(2026, 12, 16, 14, 15, 0, 250_000, tzinfo=UTC)),
        ("2026-12-16 01:02:03+00:00", datetime(2026, 12, 16, 1, 2, 3, tzinfo=UTC)),
        # No time zone: never guessed.
        ("2026-12-16T07:00:00", None),
        ("2026-12-16", None),
        ("Wed, 16 Dec 2026 10:00:00 -0000", None),
        ("Wed, 16 Dec 2026 10:00:00", None),
        ("Wed, 16 Dec 2026 10:00:00 WIB", None),
        # Unreadable
        ("yesterday", None),
        ("Rabu, 16 Desember 2026 10:00 WIB", None),
        ("2026-13-45T00:00:00Z", None),
        ("", None),
        ("   ", None),
        (None, None),
    ],
)
def test_parse_published(raw: str | None, expected: datetime | None) -> None:
    parsed = parse_published(raw)
    assert parsed == expected
    if parsed is not None:
        assert parsed.tzinfo is UTC


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Bitcoin &amp; Ether rally", "Bitcoin & Ether rally"),
        ("<b>SEC</b> sues&nbsp;exchange", "SEC sues exchange"),
        ("&lt;p&gt;Escaped markup&lt;/p&gt;", "Escaped markup"),
        ("BTC < $100k as ETH > $3k", "BTC < $100k as ETH > $3k"),
        ("  OJK\n\tterbitkan   aturan  ", "OJK terbitkan aturan"),
        ("Fed&#8217;s Powell", "Fed\u2019s Powell"),
        ("", ""),
    ],
)
def test_clean_title(text: str, expected: str) -> None:
    assert clean_title(text) == expected


def test_clean_title_is_cut_to_300_characters() -> None:
    assert len(clean_title("x" * 1000)) == MAX_TITLE_CHARS
    assert clean_text("abc def", limit=4) == "abc"


def test_title_tokens() -> None:
    assert title_tokens("Binance's CEO says the U.S. SEC will NOT approve 2 ETFs!") == frozenset(
        {"binance", "ceo", "sec", "not", "approve", "etfs"}
    )
    # Indonesian stop words go; the negation "tidak" and "naik" stay.
    assert title_tokens("Harga Bitcoin tidak naik setelah pengumuman dari Bank Indonesia") == frozenset(
        {"harga", "bitcoin", "tidak", "naik", "pengumuman", "bank", "indonesia"}
    )
    assert title_tokens("BTC up 5%") != title_tokens("BTC down 5%")
    assert title_tokens("a I ... !!") == frozenset()
    assert title_tokens("Tether_USDT—depeg") == frozenset({"tether", "usdt", "depeg"})


def test_title_key() -> None:
    key = title_key("SEC approves spot Bitcoin ETFs")
    assert len(key) == 32
    assert key == title_key("  sec APPROVES the spot bitcoin ETFs!  ")
    assert key == title_key("Spot Bitcoin ETFs: SEC approves")
    assert key != title_key("SEC rejects spot Bitcoin ETFs")
    # Stored in news_items.title_key: the value must not change between releases.
    # sha256("approves bitcoin etfs sec spot")[:32]
    assert key == "cad160e16a2ae78e3759775f28300c5d"
    # Titles without tokens fall back to the lower-cased text.
    assert title_key("!!") != title_key("??")

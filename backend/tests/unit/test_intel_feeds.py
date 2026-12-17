"""Feed parsing and conditional fetching (app/intel/feeds.py)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from app.intel.feeds import MAX_FEED_BYTES, FeedError, FetchResult, RawItem, fetch, parse_feed_xml
from app.intel.normalize import parse_published

DATA = Path(__file__).parent / "data" / "intel"
UA = "crypto-intel/1.0 (personal monitoring; contact via repository)"


def _rss(items: str) -> bytes:
    return (
        f'<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>{items}</channel></rss>'.encode()
    )


@pytest.mark.parametrize(
    ("name", "first_title", "first_url"),
    [
        (
            "fed_press_all.xml",
            "Federal Reserve Board issues enforcement actions with former employee of BancFirst, former "
            "employee of Bank of Hawaii, and former employee of Frost Bank",
            "https://www.federalreserve.gov/newsevents/pressreleases/enforcement20261211a.htm",
        ),
        (
            "sec_press.xml",
            "SEC Charges Investment Adviser RTW with Repeat Beneficial Ownership Reporting Violations During "
            "Contested Director Election",
            "https://www.sec.gov/newsroom/press-releases/2026-134-sec-charges-investment-adviser-rtw-repeat-"
            "beneficial-ownership-reporting-violations-during-contested",
        ),
        (
            "coindesk_fb.xml",
            "Next U.S. House Speaker pushing AI bill of rights that starts with power to switch it off",
            "https://www.coindesk.com/policy/2026/12/16/next-u-s-house-speaker-pushing-ai-bill-of-rights-that-"
            "starts-with-power-to-switch-it-off",
        ),
    ],
)
def test_recorded_rss2_feeds(name: str, first_title: str, first_url: str) -> None:
    items = parse_feed_xml("src", (DATA / name).read_bytes())
    assert len(items) == 10
    assert items[0].title == first_title
    assert items[0].url == first_url
    for item in items:
        assert item.source_code == "src"
        assert item.title
        assert len(item.title) <= 300
        assert len(item.summary) <= 1000
        assert "<" not in item.summary
        assert item.url.startswith("https://")
        assert item.owner_group is None
        published = parse_published(item.published_raw)
        assert published is not None
        assert published.utcoffset() is not None


def test_recorded_feed_dates_and_summary() -> None:
    sec = parse_feed_xml("sec_press", (DATA / "sec_press.xml").read_bytes())
    assert sec[0].published_raw == "Wed, 16 Dec 2026 09:30:24 -0500"
    assert sec[0].summary.startswith("The Securities and Exchange Commission today announced settled charges")
    fed = parse_feed_xml("fed_press_all", (DATA / "fed_press_all.xml").read_bytes())
    assert fed[2].title == "Federal Reserve issues FOMC statement"
    assert fed[2].published_raw == "Wed, 9 Dec 2026 19:00:00 GMT"


def test_max_items() -> None:
    items = parse_feed_xml("fed", (DATA / "fed_press_all.xml").read_bytes(), max_items=3)
    assert len(items) == 3


def test_rss1_rdf() -> None:
    items = parse_feed_xml("ex", (DATA / "rss1_sample.rdf").read_bytes())
    assert items == [
        RawItem(
            source_code="ex",
            title="Bank Indonesia holds BI-Rate at 4.75%",
            url="https://example.org/news/1?utm_source=rss",
            summary="The board kept the policy rate unchanged & said inflation stays on target.",
            published_raw="2026-12-16T07:30:00+07:00",
        ),
        # No <link>: rdf:about; summary from content:encoded; title white space collapsed.
        RawItem(
            source_code="ex",
            title="OJK issues new crypto rules",
            url="https://example.org/news/2",
            summary="Summary taken from content:encoded .",
            published_raw="2026-12-16T01:00:00Z",
        ),
    ]


def test_atom() -> None:
    items = parse_feed_xml("ex", (DATA / "atom_sample.xml").read_bytes())
    assert [item.title for item in items] == [
        "SEC & CFTC sue exchange over withdrawals",
        "Tether mints 1B USDT",
        "Entry whose id is its link",
    ]
    assert [item.url for item in items] == [
        "https://example.org/news/sec-cftc-sue#top",  # rel="alternate", not rel="self"
        "https://example.org/news/tether-mints",  # link without rel
        "https://example.org/news/3",  # no link: the http(s) id
    ]
    assert [item.summary for item in items] == [
        "Both agencies filed charges.",
        "Content used when there is no summary.",
        "",
    ]
    # published, else updated; a naive value is passed on as is and parse_published refuses it.
    assert [item.published_raw for item in items] == [
        "2026-12-16T09:15:00-05:00",
        "2026-12-16T08:00:00Z",
        "2026-12-16T07:00:00",
    ]
    assert parse_published(items[2].published_raw) is None


def test_rss2_link_fallbacks() -> None:
    body = _rss(
        "<item><title>From guid</title><guid>https://example.org/a</guid></item>"
        '<item><title>guid not a permalink</title><guid isPermaLink="false">https://example.org/b</guid></item>'
        "<item><title>No link</title></item>"
        "<item><title>  </title><link>https://example.org/c</link></item>"
        '<item xmlns:feedburner="http://rssnamespace.org/feedburner/ext/1.0"><title>Proxy</title>'
        "<link>https://feedproxy.google.com/~r/x/1</link>"
        "<feedburner:origLink>https://example.org/original</feedburner:origLink></item>"
        '<item xmlns:dc="http://purl.org/dc/elements/1.1/"><title>dc date</title>'
        "<link>https://example.org/d</link><dc:date>2026-12-16T01:02:03Z</dc:date></item>"
    )
    items = parse_feed_xml("ex", body)
    assert [(item.title, item.url, item.published_raw) for item in items] == [
        ("From guid", "https://example.org/a", None),
        ("Proxy", "https://example.org/original", None),
        ("dc date", "https://example.org/d", "2026-12-16T01:02:03Z"),
    ]


def test_long_title_and_summary_are_cut() -> None:
    body = _rss(
        f"<item><title>{'word ' * 100}</title><link>https://e.org/x</link>"
        f"<description>{'x' * 5000}</description></item>"
    )
    (item,) = parse_feed_xml("ex", body)
    assert len(item.title) == 299  # 300 characters, trailing space removed
    assert len(item.summary) == 1000


def test_empty_channel() -> None:
    assert parse_feed_xml("ex", _rss("")) == []


BILLION_LAUGHS = b"""<?xml version="1.0"?>
<!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">]>
<rss version="2.0"><channel><item><title>&lol2;</title><link>https://e.org/x</link></item></channel></rss>"""


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (BILLION_LAUGHS, "declaration"),
        (b'<?xml version="1.0"?><!ENTITY x "y"><rss/>', "declaration"),
        (b'<!DOCTYPE rss PUBLIC "-//Netscape Communications//DTD RSS 0.91//EN" "x"><rss/>', "declaration"),
        (b"<!doctype html><html><body>blocked</body></html>", "declaration"),
        ("<rss/>".encode("utf-16"), "encoding"),
        (b"<rss><channel><item><title>x</title></channel></rss>", "malformed"),
        (b"", "malformed"),
        (b"<html><body><p>Access denied</p></body></html>", "unknown_format"),
    ],
)
def test_refused_bodies(body: bytes, reason: str) -> None:
    with pytest.raises(FeedError) as caught:
        parse_feed_xml("ex", body)
    assert caught.value.reason == reason


def test_oversize_body_refused() -> None:
    item = "<item><title>t</title><link>https://e.org/x</link></item>"
    body = _rss(item * (MAX_FEED_BYTES // len(item) + 1))
    assert len(body) > MAX_FEED_BYTES
    with pytest.raises(FeedError) as caught:
        parse_feed_xml("ex", body)
    assert caught.value.reason == "too_large"
    with pytest.raises(FeedError):
        parse_feed_xml("ex", _rss(item), max_bytes=50)


FEED = _rss("<item><title>Hello</title><link>https://example.org/hello</link></item>")


async def test_fetch_200_with_validators() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200, content=FEED, headers={"ETag": '"v1"', "Last-Modified": "Wed, 16 Dec 2026"}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        result = await fetch(
            http, "https://example.org/feed", etag=None, last_modified=None, max_bytes=10_000, user_agent=UA
        )
    assert result == FetchResult(200, FEED, '"v1"', "Wed, 16 Dec 2026", "https://example.org/feed")
    assert seen[0].headers["User-Agent"] == UA
    assert "If-None-Match" not in seen[0].headers
    assert "If-Modified-Since" not in seen[0].headers


async def test_fetch_304_sends_validators_and_keeps_them() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.headers.get("If-None-Match") == '"v1"':
            return httpx.Response(304)
        return httpx.Response(200, content=FEED)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        result = await fetch(
            http,
            "https://example.org/feed",
            etag='"v1"',
            last_modified="Wed, 16 Dec 2026 10:00:00 GMT",
            max_bytes=10_000,
            user_agent=UA,
        )
    assert result.status == 304
    assert result.body is None
    assert result.etag == '"v1"'
    assert result.last_modified == "Wed, 16 Dec 2026 10:00:00 GMT"
    assert seen[0].headers["If-Modified-Since"] == "Wed, 16 Dec 2026 10:00:00 GMT"


async def test_fetch_oversize_from_content_length() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * 2_001)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(FeedError) as caught:
            await fetch(
                http, "https://e.org/f", etag=None, last_modified=None, max_bytes=2_000, user_agent=UA
            )
    assert caught.value.reason == "too_large"


async def test_fetch_oversize_while_streaming() -> None:
    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(10):
            yield b"x" * 500

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=chunks())  # no Content-Length

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(FeedError) as caught:
            await fetch(
                http, "https://e.org/f", etag=None, last_modified=None, max_bytes=2_000, user_agent=UA
            )
        assert caught.value.reason == "too_large"
        # Exactly at the limit is accepted.
        result = await fetch(
            http, "https://e.org/f", etag=None, last_modified=None, max_bytes=5_000, user_agent=UA
        )
    assert result.body == b"x" * 5_000


async def test_fetch_follows_redirects_and_reports_final_url() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "feeds.feedburner.com":
            return httpx.Response(301, headers={"Location": "https://www.example.org/feed/"})
        return httpx.Response(200, content=FEED, headers={"ETag": 'W/"7"'})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        result = await fetch(
            http,
            "https://feeds.feedburner.com/X",
            etag=None,
            last_modified=None,
            max_bytes=10_000,
            user_agent=UA,
        )
    assert result.status == 200
    assert result.final_url == "https://www.example.org/feed/"
    assert result.etag == 'W/"7"'
    assert parse_feed_xml("x", result.body or b"")[0].title == "Hello"


async def test_fetch_error_status_has_no_body() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, content=b"busy", headers={"ETag": '"e"'})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        result = await fetch(
            http, "https://e.org/f", etag='"old"', last_modified=None, max_bytes=10_000, user_agent=UA
        )
    assert result == FetchResult(503, None, None, None, "https://e.org/f")

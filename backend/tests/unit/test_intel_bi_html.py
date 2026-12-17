"""Bank Indonesia press-release list and the shared list helpers (app/intel/bi_html.py)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from app.intel.bi_html import absolute_url, parse_bi_press_list, parse_list_date
from app.intel.feeds import RawItem

DATA = Path(__file__).parent / "data" / "intel"
BASE = "https://www.bi.go.id/id/publikasi/ruang-media/news-release/default.aspx"
PATH = "/id/publikasi/ruang-media/news-release/Pages/"
PAGES = "https://www.bi.go.id" + PATH


def _fixture() -> str:
    return (DATA / "bi_press_list.html").read_text(encoding="utf-8")


def _item(body: str) -> str:
    return f'<div class="berita-item">{body}</div>'


def test_recorded_list_gives_the_ten_releases_in_page_order() -> None:
    items = parse_bi_press_list(_fixture(), base_url=BASE)
    assert len(items) == 10
    assert items[0] == RawItem(
        source_code="bi_press",
        title="BI-Rate Naik 25 bps menjadi 6,25%: Memperkuat Stabilitas, Mendukung Pertumbuhan Ekonomi",
        url=PAGES + "sp_2827126.aspx",
        summary=items[0].summary,
        published_raw="2026-12-16",
        owner_group=None,
    )
    assert items[0].summary.startswith("No.28/271/DKom Rapat Dewan Gubernur (RDG) Bank Indonesia pada 15-16")
    assert "\u200b" not in items[0].summary
    assert "\xa0" not in items[0].summary
    assert items[-1].title == "Inflasi IHK November 2026 Tetap Terjaga"
    assert items[-1].url == PAGES + "sp_2826226.aspx"
    assert items[-1].published_raw == "2026-12-01"
    # The featured release and the sidebar repeat list entries; each release appears once.
    assert len({item.url for item in items}) == 10
    assert all(item.url.startswith(PAGES) and item.summary and item.published_raw for item in items)
    assert [item.published_raw for item in items][:3] == ["2026-12-16", "2026-12-15", "2026-12-10"]


def test_source_code_and_max_items() -> None:
    items = parse_bi_press_list(_fixture(), base_url=BASE, source_code="bi_press_en", max_items=3)
    assert len(items) == 3
    assert {item.source_code for item in items} == {"bi_press_en"}


def test_missing_parts_are_tolerated() -> None:
    page = "".join(
        [
            # no date, no description
            _item(f'<a class="link-berita-item-sp" href="{PATH}a.aspx">A</a>'),
            # title link with another class: the release link is used; the date is found by its shape
            _item(
                '<a href="/id/publikasi/ruang-media/news-release/Pages/b.aspx"><img alt="x"></a>'
                '<a href="/id/publikasi/ruang-media/news-release/Pages/b.aspx" class="renamed">B &amp; C</a>'
                "<p>Kamis, 3 Des 2026</p>"
            ),
            # no link at all, a javascript link, an empty title: skipped
            _item('<p class="deskripsi-berita-item">only text</p>'),
            _item('<a class="link-berita-item-sp" href="javascript:__doPostBack(1)">Next</a>'),
            _item('<a class="link-berita-item-sp" href="/x/Pages/e.aspx">   </a>'),
            # absolute link elsewhere, an impossible date
            _item(
                '<a class="link-berita-item-sp" href="https://www.bi.go.id/en/x.aspx">D</a>'
                '<p class="deskripsi-berita-item">Desc <b>bold</b></p><p>31 Februari 2026</p>'
            ),
        ]
    )
    items = parse_bi_press_list(page, base_url=BASE)
    assert [(item.title, item.url, item.summary, item.published_raw) for item in items] == [
        ("A", PAGES + "a.aspx", "", None),
        ("B & C", PAGES + "b.aspx", "", "2026-12-03"),
        ("D", "https://www.bi.go.id/en/x.aspx", "Desc bold", None),
    ]


def test_falls_back_to_release_links_when_no_list_item_is_recognised() -> None:
    page = (
        '<div class="new-layout"><a href="/id/publikasi/ruang-media/news-release/Pages/sp_1.aspx">'
        "<h2>First</h2></a><span>16 Desember 2026</span>"
        '<a href="/id/publikasi/ruang-media/news-release/Pages/sp_1.aspx">First again</a>'
        '<a href="/id/tentang-bi/Pages/profil.aspx">Profil</a>'
        '<a href="/id/publikasi/ruang-media/news-release/Pages/sp_2.aspx">Second</a></div>'
    )
    items = parse_bi_press_list(page, base_url=BASE)
    assert [(item.title, item.url, item.published_raw) for item in items] == [
        ("First", PAGES + "sp_1.aspx", None),
        ("Second", PAGES + "sp_2.aspx", None),
    ]


@pytest.mark.parametrize(
    "page",
    [
        "",
        "plain text, no markup",
        "<<<>>></a></div></li>",
        "<![if !supportLists]><![endif]><!",
        "<a href='",
        '<div class="berita-item"><a class="link-berita-item-sp" href="/n/Pages/x.aspx">unclosed',
        "<div>" * 5_000,
        "<script>document.write('<div class=\"berita-item\">')</script>",
        "\x00\x01<p>\ufffd</p>",
        "<a href='http://[::1'>bad host</a>",
    ],
)
def test_unexpected_html_never_raises(page: str) -> None:
    assert isinstance(parse_bi_press_list(page, base_url=BASE), list)


def test_unclosed_title_link_at_the_end_is_kept() -> None:
    page = '<div class="berita-item"><a class="link-berita-item-sp" href="/n/Pages/x.aspx">Unclosed title'
    items = parse_bi_press_list(page, base_url=BASE)
    assert [(item.title, item.url) for item in items] == [
        ("Unclosed title", "https://www.bi.go.id/n/Pages/x.aspx")
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("16 Desember 2026", date(2026, 12, 16)),
        ("  1 Mei 2026\n ", date(2026, 5, 1)),
        ("Kamis, 3 Des 2026", date(2026, 12, 3)),
        ("16 December 2026", date(2026, 12, 16)),
        ("16-Agu-2026", date(2026, 8, 16)),
        ("16 Okt. 2026", date(2026, 10, 16)),
        ("16/12/2026", date(2026, 12, 16)),
        ("31 Februari 2026", None),
        ("Desember 2026", None),
        ("16 Foo 2026", None),
        ("", None),
        ("pada 15-16 Desember 2026 memutuskan", None),
    ],
)
def test_parse_list_date(text: str, expected: date | None) -> None:
    assert parse_list_date(text) == expected


@pytest.mark.parametrize(
    ("href", "expected"),
    [
        ("/id/a.aspx", "https://www.bi.go.id/id/a.aspx"),
        ("b.aspx", "https://www.bi.go.id/id/publikasi/ruang-media/news-release/b.aspx"),
        ("https://other.example/x?a=1&b=2", "https://other.example/x?a=1&b=2"),
        ("//cdn.example/y", "https://cdn.example/y"),
        ("/id/IAKD-2027\u20132031 baru.aspx", "https://www.bi.go.id/id/IAKD-2027%E2%80%932031%20baru.aspx"),
        ("/id/already%20encoded.aspx", "https://www.bi.go.id/id/already%20encoded.aspx"),
        ("javascript:void(0)", None),
        ("mailto:humas@example.test", None),
        ("#top", None),
        ("", None),
        ("http://[::1/x", None),
    ],
)
def test_absolute_url(href: str, expected: str | None) -> None:
    assert absolute_url(BASE, href) == expected

"""OJK press-release list (app/intel/ojk_html.py)."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.intel.ojk_html import parse_ojk_press_list

DATA = Path(__file__).parent / "data" / "intel"
BASE = "https://www.ojk.go.id/id/berita-dan-kegiatan/siaran-pers/Default.aspx"
PAGES = "https://www.ojk.go.id/id/berita-dan-kegiatan/siaran-pers/Pages/"


def _fixture() -> str:
    return (DATA / "ojk_press_list.html").read_text(encoding="utf-8")


def test_recorded_list_gives_the_ten_releases_in_page_order() -> None:
    items = parse_ojk_press_list(_fixture(), base_url=BASE)
    assert len(items) == 10
    first = items[0]
    assert first.source_code == "ojk_press"
    assert first.owner_group is None
    assert first.title.startswith("Perkuat Penegakan Hukum Pasar Modal, OJK Kembali Tetapkan Sanksi")
    assert first.url == (
        PAGES + "Perkuat-Penegakan-Hukum-Pasar-Modal,-OJK-Kembali-Tetapkan-Sanksi-Pelanggaran-Manipulasi-"
        "Saham-LUCY,-RONY-dan-POLL.aspx"
    )
    assert first.summary.startswith("Otoritas Jasa Keuangan (OJK) kembali mengambil langkah tegas")
    assert first.published_raw == "2026-12-16"
    # "Siaran Pers:" is removed from every title.
    assert not any(item.title.lower().startswith("siaran pers") for item in items)
    # The en dash in a link is percent-encoded.
    assert items[1].url == (
        PAGES
        + "OJK-Luncurkan-Peta-Jalan-IAKD-2027%E2%80%932031-Perkuat-Ekosistem-Keuangan-Digital-Indonesia.aspx"
    )
    assert items[-1].published_raw == "2026-12-04"
    assert len({item.url for item in items}) == 10
    assert all(item.url.startswith(PAGES) and item.summary and item.published_raw for item in items)


def test_missing_parts_and_a_bare_prefix() -> None:
    page = (
        '<ul class="list-group announcement-list-group">'
        '<li class="list-group-item"><a href="/id/berita-dan-kegiatan/siaran-pers/Pages/a.aspx" '
        'class="group-item-title"><strong>Siaran Pers:</strong></a></li>'
        '<li class="list-group-item"><div class="date">9 Des 2026</div>'
        '<a href="/id/berita-dan-kegiatan/siaran-pers/Pages/b.aspx" class="group-item-title">'
        "<strong>SIARAN PERS: OJK Cabut Izin Usaha</strong></a></li>"
        '<li class="list-group-item"><div class="caption">no link here</div></li>'
        "</ul>"
    )
    items = parse_ojk_press_list(page, base_url=BASE)
    assert [(item.title, item.url, item.published_raw) for item in items] == [
        ("Siaran Pers:", PAGES + "a.aspx", None),  # nothing after the prefix: kept as is
        ("OJK Cabut Izin Usaha", PAGES + "b.aspx", "2026-12-09"),
    ]


def test_falls_back_to_release_links_when_no_list_entry_is_recognised() -> None:
    page = (
        '<div class="cards"><a href="/id/berita-dan-kegiatan/siaran-pers/Pages/x.aspx">'
        "Siaran Pers: OJK Terbitkan POJK Baru</a>"
        '<a href="/id/berita-dan-kegiatan/pengumuman/Pages/y.aspx">Pengumuman</a></div>'
    )
    items = parse_ojk_press_list(page, base_url=BASE)
    assert [(item.title, item.url) for item in items] == [("OJK Terbitkan POJK Baru", PAGES + "x.aspx")]


@pytest.mark.parametrize(
    "page",
    ["", "<li class='list-group-item'>", "</li></ul><![CDATA[", "<li>" * 5_000, '<a href="\x00">x</a>'],
)
def test_unexpected_html_never_raises(page: str) -> None:
    assert parse_ojk_press_list(page, base_url=BASE) == []

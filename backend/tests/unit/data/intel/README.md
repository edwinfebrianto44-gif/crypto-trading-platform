# Intel feed fixtures

Used by `tests/unit/test_intel_feeds.py`. The real feeds were recorded once on 17 Dec 2026 (02:01 UTC) from the
dev PC with `record_fixtures.py` (User-Agent `crypto-intel/1.0 (personal monitoring; contact via repository)`,
normal TLS checks) and cut to the first 10 items; the items and headers are unchanged.

| File | Source | Recorded | Items | Size |
|---|---|---|---|---|
| `fed_press_all.xml` | https://www.federalreserve.gov/feeds/press_all.xml (RSS 2.0, UTF-8 BOM) | 2026-12-17 | 10 | 7.4 KB |
| `sec_press.xml` | https://www.sec.gov/news/pressreleases.rss (RSS 2.0) | 2026-12-17 | 10 | 7.6 KB |
| `coindesk_fb.xml` | https://feeds.feedburner.com/CoinDesk (RSS 2.0, FeedBurner) | 2026-12-17 | 10 | 12.2 KB |
| `rss1_sample.rdf` | hand-made RSS 1.0 (RDF) | 2026-12-17 | 4 entries (2 valid) | 1.6 KB |
| `atom_sample.xml` | hand-made Atom 1.0 | 2026-12-17 | 3 entries | 1.3 KB |
| `gdelt_artlist.json` | hand-made GDELT DOC 2.0 ArtList JSON (documented shape: `url`, `url_mobile`, `title`, `seendate`, `socialimage`, `domain`, `language`, `sourcecountry`) | 2026-12-17 | 8 entries (5 valid) | 2.1 KB |
| `gdelt_429.txt` | real HTTP 429 body of https://api.gdeltproject.org/api/v2/doc/doc?query=bitcoin&mode=ArtList&format=json&maxrecords=10&timespan=1h&sort=DateDesc | 2026-12-17 02:21 UTC | 0 | 0.4 KB |
| `bi_press_list.html` | https://www.bi.go.id/id/publikasi/ruang-media/news-release/default.aspx (679,576 bytes), cut to the featured release, sidebar, list and pager | 2026-12-17 02:21 UTC | 10 | 38.6 KB |
| `ojk_press_list.html` | https://www.ojk.go.id/id/berita-dan-kegiatan/siaran-pers/Default.aspx (393,541 bytes), cut to the list and pager | 2026-12-17 02:21 UTC | 10 | 18.5 KB |

The GDELT, Bank Indonesia and OJK files (`tests/unit/test_intel_{gdelt,bi_html,ojk_html}.py`) come from one GET
each with the same User-Agent and normal TLS checks (GDELT twice, 7 s apart; both answers were 429, so the ArtList
fixture is hand-made). The two HTML files keep the recorded content of one contiguous cut inside a minimal
`<html><body>` shell whose comment names the byte range.

Before the commit (17 Dec 2026) the recorded files `fed_press_all.xml`, `sec_press.xml`, `gdelt_429.txt`,
`bi_press_list.html` and `ojk_press_list.html` were normalised to what Git stores: LF line endings, no trailing
spaces at line ends, one final newline. Text, links, dates and characters (including the zero-width space in the BI
page) are unchanged; the sizes above are the recorded ones.

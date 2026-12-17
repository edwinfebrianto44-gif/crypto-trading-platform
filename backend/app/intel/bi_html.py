"""Bank Indonesia press-release list (SPEC §B.1 source ``bi_press``: kind html, ``parser: bi_html``).

The page (about 680 KB, ASP.NET) shows a featured release, a "Berita Terbaru" sidebar and the list itself;
only the list is read. Each ``div.berita-item`` holds the title link, a short description and a date such as
"16 Desember 2026". The page is untrusted: the parser never raises on unexpected HTML and returns what it
found. When no list item is recognised (a redesign), it falls back to every link to a release page.

The layout-driven list parser here is shared with ``app/intel/ojk_html.py``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from html.parser import HTMLParser
from urllib.parse import quote, urljoin, urlsplit

import structlog

from app.intel.feeds import RawItem
from app.intel.normalize import MAX_SUMMARY_CHARS, clean_text, clean_title

log = structlog.get_logger(__name__)

MAX_LIST_ITEMS = 50
_MAX_FIELD_CHARS = 4_000  # raw text kept per field before cleaning
_MAX_DRAFTS = 500
_MAX_LINKS = 1_000
_MAX_DATE_CHARS = 40

# fmt: off
MONTHS: dict[str, int] = {
    # Indonesian
    "januari": 1, "februari": 2, "maret": 3, "april": 4, "mei": 5, "juni": 6, "juli": 7, "agustus": 8,
    "september": 9, "oktober": 10, "november": 11, "desember": 12,
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7, "agu": 8, "agt": 8, "agus": 8, "sep": 9,
    "sept": 9, "okt": 10, "nov": 11, "des": 12,
    # English
    "january": 1, "february": 2, "march": 3, "may": 5, "june": 6, "july": 7, "august": 8, "october": 10,
    "december": 12, "aug": 8, "oct": 10, "dec": 12,
}
# fmt: on
# "16 Desember 2026", "Kamis, 16 Des 2026", "16-Dec-2026"; a weekday may precede the date.
_DATE_RE = re.compile(r"(?:[^\W\d_]+,?\s+)?(\d{1,2})[\s-]+([^\W\d_]+)\.?[\s-]+(\d{4})")
_NUMERIC_DATE_RE = re.compile(r"(\d{1,2})[/.](\d{1,2})[/.](\d{4})")  # 16/12/2026 (day first)
# Control characters (NUL included, which PostgreSQL text refuses) and zero-width characters.
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200d\u2060\ufeff]")
_URL_SAFE = ":/?#[]@!$&'()*+,;=%~"


def parse_list_date(text: str) -> date | None:
    """A date written alone, such as "16 Desember 2026", "Kamis, 16 Des 2026", "16 December 2026" or
    "16/12/2026" (day first). Anything else gives None."""
    value = " ".join(text.split())
    if len(value) > _MAX_DATE_CHARS:
        return None
    named = _DATE_RE.fullmatch(value)
    try:
        if named is not None:
            month = MONTHS.get(named.group(2).lower())
            return date(int(named.group(3)), month, int(named.group(1))) if month else None
        numeric = _NUMERIC_DATE_RE.fullmatch(value)
        if numeric is not None:
            return date(int(numeric.group(3)), int(numeric.group(2)), int(numeric.group(1)))
    except ValueError:  # day or month out of range
        return None
    return None


def absolute_url(base_url: str, href: str) -> str | None:
    """``href`` resolved against ``base_url``; None unless the result is http(s) with a host. Characters that
    are not allowed in a URI (spaces, non-ASCII) are percent-encoded."""
    value = href.strip()
    if not value or value.startswith("#") or _CONTROL_RE.search(value):
        return None
    try:
        url = urljoin(base_url, value)
        parts = urlsplit(url)
        if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
            return None
    except ValueError:
        return None
    return quote(url, safe=_URL_SAFE)


@dataclass(frozen=True, slots=True)
class ListLayout:
    """Where a press-release list keeps its parts. ``item_class``: class of each item container (tag
    ``item_tag``); ``title_class``: class of the title link; ``summary_class``: class of the description;
    ``link_pattern``: hrefs of release pages (fallback when the title link has another class, and when no item
    container is found at all); ``title_prefixes``: removed from the start of titles."""

    item_tag: str
    item_class: str
    title_class: str
    summary_class: str
    link_pattern: re.Pattern[str]
    title_prefixes: tuple[str, ...] = ()


@dataclass(slots=True)
class _Link:
    href: str
    text: list[str] = field(default_factory=list)
    is_title: bool = False


@dataclass(slots=True)
class _Draft:
    depth: int = 1
    title: _Link | None = None
    links: list[_Link] = field(default_factory=list)
    summary: list[str] = field(default_factory=list)
    day: date | None = None


class _ListParser(HTMLParser):
    def __init__(self, layout: ListLayout) -> None:
        super().__init__(convert_charrefs=True)
        self.layout = layout
        self.drafts: list[_Draft] = []
        self.links: list[_Link] = []  # release-page links anywhere on the page
        self._draft: _Draft | None = None
        self._link: _Link | None = None
        self._summary: tuple[str, int] | None = None  # (tag, nesting depth) while reading the description
        self._skip = 0  # inside <script> / <style>

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self._skip += 1
            return
        classes = set((dict(attrs).get("class") or "").split())
        layout = self.layout
        if tag == layout.item_tag:
            if layout.item_class in classes and len(self.drafts) < _MAX_DRAFTS:
                self._end_link()
                self._summary = None
                self._draft = _Draft()
                self.drafts.append(self._draft)
                return
            if self._draft is not None:
                self._draft.depth += 1
        if self._summary is not None and tag == self._summary[0]:
            self._summary = (tag, self._summary[1] + 1)
        if tag == "a":
            self._end_link()
            href = dict(attrs).get("href") or ""
            self._link = _Link(href=href, is_title=layout.title_class in classes)
        elif self._draft is not None and self._summary is None and layout.summary_class in classes:
            self._summary = (tag, 1)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"}:
            self._skip = max(0, self._skip - 1)
            return
        if tag == "a":
            self._end_link()
        if self._summary is not None and tag == self._summary[0]:
            depth = self._summary[1] - 1
            self._summary = (tag, depth) if depth > 0 else None
        if self._draft is not None and tag == self.layout.item_tag:
            self._draft.depth -= 1
            if self._draft.depth <= 0:
                self._end_link()
                self._summary = None
                self._draft = None

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        if self._link is not None:
            _append(self._link.text, data)
            return
        draft = self._draft
        if draft is None:
            return
        if self._summary is not None:
            _append(draft.summary, data)
        elif draft.day is None and len(data) <= 10 * _MAX_DATE_CHARS:  # indentation around the date
            draft.day = parse_list_date(data)

    def finish(self) -> None:
        self.close()
        self._end_link()

    def _end_link(self) -> None:
        link, self._link = self._link, None
        if link is None or not _join(link.text):
            return
        if self.layout.link_pattern.search(link.href) and len(self.links) < _MAX_LINKS:
            self.links.append(link)
        draft = self._draft
        if draft is None:
            return
        if link.is_title and draft.title is None:
            draft.title = link
        elif self.layout.link_pattern.search(link.href) and len(draft.links) < 20:
            draft.links.append(link)


def _append(parts: list[str], data: str) -> None:
    if sum(len(part) for part in parts) < _MAX_FIELD_CHARS:
        parts.append(data)


def _join(parts: list[str]) -> str:
    text = _ZERO_WIDTH_RE.sub("", _CONTROL_RE.sub(" ", " ".join(parts)))
    return " ".join(text.split())


def _title(text: str, prefixes: tuple[str, ...]) -> str:
    title = clean_title(text)
    for prefix in prefixes:
        if title.lower().startswith(prefix.lower()):
            rest = title[len(prefix) :].strip()
            return rest or title
    return title


def parse_press_list(
    html_text: str, *, base_url: str, layout: ListLayout, source_code: str, max_items: int = MAX_LIST_ITEMS
) -> list[RawItem]:
    """Items of a press-release list page in page order, unique by URL, at most ``max_items``. ``base_url``
    is the page's final URL (after redirects). ``published_raw`` is the item's date as ``YYYY-MM-DD`` (the
    lists show no time, so ``parse_published`` gives None and the runner uses ``first_seen_at``), or None."""
    parser = _ListParser(layout)
    try:
        parser.feed(html_text)
        parser.finish()
    except Exception as exc:  # html.parser on hostile input: keep what was found
        log.warning("press_list_parse_error", source=source_code, error=type(exc).__name__)
    candidates: list[tuple[_Link, list[str], date | None]] = []
    for draft in parser.drafts:
        link = draft.title or (draft.links[0] if draft.links else None)
        if link is not None:
            candidates.append((link, draft.summary, draft.day))
    if not candidates:
        candidates = [(link, [], None) for link in parser.links]
    items: list[RawItem] = []
    seen: set[str] = set()
    for link, summary, day in candidates:
        if len(items) >= max_items:
            break
        url = absolute_url(base_url, link.href)
        title = _title(_join(link.text), layout.title_prefixes)
        if url is None or not title or url in seen:
            continue
        seen.add(url)
        items.append(
            RawItem(
                source_code=source_code,
                title=title,
                url=url,
                summary=clean_text(_join(summary), limit=MAX_SUMMARY_CHARS),
                published_raw=day.isoformat() if day is not None else None,
            )
        )
    return items


BI_LAYOUT = ListLayout(
    item_tag="div",
    item_class="berita-item",
    title_class="link-berita-item-sp",
    summary_class="deskripsi-berita-item",
    link_pattern=re.compile(r"/news-release/Pages/[^/?#]+\.aspx", re.IGNORECASE),
)


def parse_bi_press_list(
    html_text: str, *, base_url: str, source_code: str = "bi_press", max_items: int = MAX_LIST_ITEMS
) -> list[RawItem]:
    """Bank Indonesia "Siaran Pers" list: title, absolute URL, description and date of each release."""
    return parse_press_list(
        html_text, base_url=base_url, layout=BI_LAYOUT, source_code=source_code, max_items=max_items
    )

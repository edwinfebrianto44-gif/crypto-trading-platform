"""GDELT DOC 2.0 article lists (SPEC §B.1 source ``gdelt_crypto``, §B.8 extra queries).

GDELT answers 429 with a plain-text notice to callers faster than one request per 5 seconds, and ``{}`` when a
query has no results. Neither is an error for the parser: both give no items. Every caller shares one
``GdeltPacer`` so that requests start at least ``INTEL_GDELT_MIN_GAP_S`` apart.
"""

from __future__ import annotations

import asyncio
import json
import re
from urllib.parse import quote, urlencode, urlsplit

import structlog

from app.core.clock import Clock
from app.intel.feeds import RawItem
from app.intel.normalize import clean_title
from app.schemas.feeds import GdeltQuery

log = structlog.get_logger(__name__)

GDELT_DOC_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
MAX_GDELT_ITEMS = 250  # the API's own maxrecords limit
# Control characters (NUL included, which PostgreSQL text refuses) become spaces.
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def gdelt_url(base: str, q: GdeltQuery) -> str:
    """ArtList JSON URL for ``q``, newest first. Spaces are sent as ``%20``; ``base`` may already carry a
    query string."""
    params = {
        "query": q.query,
        "mode": "ArtList",
        "format": "json",
        "maxrecords": str(q.max_records),
        "timespan": q.timespan,
        "sort": "DateDesc",
    }
    separator = "&" if "?" in base else "?"
    return f"{base}{separator}{urlencode(params, quote_via=quote)}"


def parse_gdelt(body: bytes, *, source_code: str, max_items: int = MAX_GDELT_ITEMS) -> list[RawItem]:
    """Articles of an ArtList JSON body in response order. ``owner_group`` is the article's domain (lower
    case, without ``www.``), ``published_raw`` the ``seendate`` as sent (``20261217T013000Z``), ``summary``
    empty (ArtList has none). Articles without a title or an absolute http(s) URL are skipped. A body that is
    not an ArtList object (``{}``, a rate-limit notice, HTML) gives ``[]``."""
    text = body.decode("utf-8-sig", errors="replace").strip()
    try:
        # strict=False: GDELT titles occasionally carry raw control characters.
        document = json.loads(text, strict=False) if text.startswith("{") else None
    except (ValueError, RecursionError):
        document = None
    if not isinstance(document, dict):
        if text:
            log.warning("gdelt_body_not_json", source=source_code, size=len(body), start=text[:80])
        return []
    articles = document.get("articles")
    if not isinstance(articles, list):
        return []
    items: list[RawItem] = []
    for article in articles:
        if len(items) >= max_items:
            break
        item = _article(source_code, article)
        if item is not None:
            items.append(item)
    return items


def _article(source_code: str, article: object) -> RawItem | None:
    if not isinstance(article, dict):
        return None
    url = _string(article.get("url"))
    title = clean_title(_CONTROL_RE.sub(" ", _string(article.get("title"))))
    if not title or not url.lower().startswith(("https://", "http://")) or _CONTROL_RE.search(url):
        return None
    domain = _domain(_string(article.get("domain"))) or _domain(urlsplit(url).hostname or "")
    if not domain:
        return None
    seen = _string(article.get("seendate"))
    return RawItem(
        source_code=source_code,
        title=title,
        url=url,
        summary="",
        published_raw=seen or None,
        owner_group=domain,
    )


def _string(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _domain(value: str) -> str:
    host = value.strip().lower().rstrip(".")
    host = host.removeprefix("www.")
    return host if "." in host and " " not in host and "/" not in host else ""


class GdeltPacer:
    """Spaces GDELT requests: each ``wait()`` returns at least ``min_gap_s`` (monotonic clock) after the
    previous one returned. Concurrent callers are served one after the other."""

    def __init__(self, *, min_gap_s: float, clock: Clock) -> None:
        if min_gap_s < 0:
            raise ValueError("min_gap_s must be >= 0")
        self._min_gap_s = min_gap_s
        self._clock = clock
        self._last: float | None = None
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self._lock:
            if self._last is not None:
                delay = self._last + self._min_gap_s - self._clock.monotonic()
                if delay > 0:
                    await self._clock.sleep(delay)
            self._last = self._clock.monotonic()

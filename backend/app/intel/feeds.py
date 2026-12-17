"""Fetching and parsing of news feeds (SPEC §B.1 pipeline step 1): RSS 2.0, Atom 1.0 and RSS 1.0 (RDF).

Feed bodies are untrusted. ElementTree never loads external entities; bodies with an ``<!ENTITY`` or
``<!DOCTYPE`` declaration are refused outright, which also rules out entity-expansion attacks, and so are
bodies larger than the limit and encodings that are not ASCII-compatible (the declaration check works on
bytes).
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass

import httpx

from app.intel.normalize import MAX_SUMMARY_CHARS, clean_text, clean_title

MAX_FEED_BYTES = 2_000_000  # default of INTEL_MAX_FEED_BYTES
ACCEPT = (
    "application/rss+xml, application/atom+xml, application/rdf+xml, application/xml;q=0.9, text/xml;q=0.9"
)

ATOM_NS = "http://www.w3.org/2005/Atom"
RSS1_NS = "http://purl.org/rss/1.0/"
RDF_NS = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
DC_NS = "http://purl.org/dc/elements/1.1/"
CONTENT_NS = "http://purl.org/rss/1.0/modules/content/"
FEEDBURNER_NS = "http://rssnamespace.org/feedburner/ext/1.0"

_DECLARATION_RE = re.compile(rb"<!\s*(?:ENTITY|DOCTYPE)", re.IGNORECASE)
# UTF-16 / UTF-32 byte-order marks (UTF-32 LE starts with the UTF-16 LE mark).
_WIDE_BOMS = (b"\xff\xfe", b"\xfe\xff", b"\x00\x00\xfe\xff")
# Bound on the raw summary text before cleaning (content:encoded can be a whole article).
_RAW_SUMMARY_CHARS = 20_000


class FeedError(ValueError):
    """A feed body was refused. ``reason``: ``too_large``, ``declaration``, ``encoding``, ``malformed`` or
    ``unknown_format``."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class RawItem:
    """One feed entry. ``title`` and ``summary`` are plain text (HTML unescaped, tags stripped, white space
    collapsed; at most 300 and 1,000 characters). ``url`` is the absolute http(s) link as published (not yet
    canonical). ``owner_group`` is None for RSS/Atom items: the source's owner group applies."""

    source_code: str
    title: str
    url: str
    summary: str
    published_raw: str | None
    owner_group: str | None = None


@dataclass(frozen=True, slots=True)
class FetchResult:
    """``status``: the final HTTP status. ``body`` is set for 2xx only (304 and errors: None). ``etag`` and
    ``last_modified``: the validators to send next time (on 304 the previous ones when the server repeats
    none). ``final_url``: the URL after redirects."""

    status: int
    body: bytes | None
    etag: str | None
    last_modified: str | None
    final_url: str


def check_body(body: bytes, *, max_bytes: int = MAX_FEED_BYTES) -> None:
    """Raise ``FeedError`` unless the body may be given to the XML parser."""
    if len(body) > max_bytes:
        raise FeedError("too_large", f"{len(body)} bytes > {max_bytes}")
    # XML 1.0 never contains NUL, so a NUL byte means a UTF-16/UTF-32 body (markup is ASCII).
    if body.startswith(_WIDE_BOMS) or b"\x00" in body:
        raise FeedError("encoding", "UTF-16/UTF-32 bodies are not accepted")
    if _DECLARATION_RE.search(body):
        raise FeedError("declaration", "entity or DOCTYPE declaration")


def parse_feed_xml(
    source_code: str, body: bytes, *, max_items: int = 50, max_bytes: int = MAX_FEED_BYTES
) -> list[RawItem]:
    """Items of an RSS 2.0, Atom or RSS 1.0 document in feed order, at most ``max_items``. Entries without a
    title or an absolute http(s) link are skipped. Raises ``FeedError`` for a refused or unreadable body."""
    check_body(body, max_bytes=max_bytes)
    try:
        root = ET.fromstring(body)  # noqa: S314 - no DTD or entity declarations, checked above
    except ET.ParseError as exc:
        raise FeedError("malformed", str(exc)) from exc
    if root.tag == "rss":
        entries = root.findall("./channel/item")
        parse = _rss2_item
    elif root.tag == f"{{{ATOM_NS}}}feed":
        entries = root.findall(f"./{{{ATOM_NS}}}entry")
        parse = _atom_entry
    elif root.tag == f"{{{RDF_NS}}}RDF":
        entries = root.findall(f"./{{{RSS1_NS}}}item")
        parse = _rss1_item
    else:
        raise FeedError("unknown_format", f"root element {root.tag[:80]}")
    items: list[RawItem] = []
    for entry in entries:
        if len(items) >= max_items:
            break
        item = parse(source_code, entry)
        if item is not None:
            items.append(item)
    return items


def _text(element: ET.Element | None) -> str:
    return "".join(element.itertext()).strip() if element is not None else ""


def _http_url(value: str | None) -> str | None:
    url = (value or "").strip()
    return url if url.lower().startswith(("https://", "http://")) else None


def _item(source_code: str, title: str, url: str | None, summary: str, published: str) -> RawItem | None:
    clean = clean_title(title)
    if not clean or url is None:
        return None
    return RawItem(
        source_code=source_code,
        title=clean,
        url=url,
        summary=clean_text(summary[:_RAW_SUMMARY_CHARS], limit=MAX_SUMMARY_CHARS),
        published_raw=published or None,
    )


def _rss2_item(source_code: str, entry: ET.Element) -> RawItem | None:
    # FeedBurner keeps the publisher's own link in feedburner:origLink.
    url = _http_url(entry.findtext(f"{{{FEEDBURNER_NS}}}origLink")) or _http_url(entry.findtext("link"))
    guid = entry.find("guid")
    if url is None and guid is not None and guid.get("isPermaLink", "true").lower() != "false":
        url = _http_url(guid.text)
    summary = _text(entry.find("description")) or _text(entry.find(f"{{{CONTENT_NS}}}encoded"))
    published = _text(entry.find("pubDate")) or _text(entry.find(f"{{{DC_NS}}}date"))
    return _item(source_code, _text(entry.find("title")), url, summary, published)


def _atom_entry(source_code: str, entry: ET.Element) -> RawItem | None:
    url: str | None = None
    for link in entry.findall(f"{{{ATOM_NS}}}link"):
        if link.get("rel", "alternate") == "alternate":
            url = _http_url(link.get("href"))
            if url is not None:
                break
    if url is None:
        url = _http_url(entry.findtext(f"{{{ATOM_NS}}}id"))
    summary = _text(entry.find(f"{{{ATOM_NS}}}summary")) or _text(entry.find(f"{{{ATOM_NS}}}content"))
    published = _text(entry.find(f"{{{ATOM_NS}}}published")) or _text(entry.find(f"{{{ATOM_NS}}}updated"))
    return _item(source_code, _text(entry.find(f"{{{ATOM_NS}}}title")), url, summary, published)


def _rss1_item(source_code: str, entry: ET.Element) -> RawItem | None:
    url = _http_url(entry.findtext(f"{{{RSS1_NS}}}link")) or _http_url(entry.get(f"{{{RDF_NS}}}about"))
    summary = _text(entry.find(f"{{{RSS1_NS}}}description")) or _text(entry.find(f"{{{CONTENT_NS}}}encoded"))
    published = _text(entry.find(f"{{{DC_NS}}}date"))
    return _item(source_code, _text(entry.find(f"{{{RSS1_NS}}}title")), url, summary, published)


async def fetch(
    http: httpx.AsyncClient,
    url: str,
    *,
    etag: str | None,
    last_modified: str | None,
    max_bytes: int,
    user_agent: str,
) -> FetchResult:
    """Conditional GET following redirects. The body is streamed and refused (``FeedError("too_large")``) as
    soon as it exceeds ``max_bytes`` decoded bytes, or up front from Content-Length. Transport errors
    (timeouts, connection failures, too many redirects) propagate as ``httpx`` exceptions."""
    headers = {"User-Agent": user_agent, "Accept": ACCEPT}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    async with http.stream("GET", url, headers=headers, follow_redirects=True) as response:
        final_url = str(response.url)
        status = response.status_code
        new_etag = response.headers.get("ETag")
        new_modified = response.headers.get("Last-Modified")
        if status == httpx.codes.NOT_MODIFIED:
            return FetchResult(status, None, new_etag or etag, new_modified or last_modified, final_url)
        if not httpx.codes.is_success(status):
            return FetchResult(status, None, None, None, final_url)
        declared = response.headers.get("Content-Length", "")
        identity = response.headers.get("Content-Encoding", "identity").strip().lower() in {"", "identity"}
        if identity and declared.isdigit() and int(declared) > max_bytes:
            raise FeedError("too_large", f"Content-Length {declared} > {max_bytes}")
        chunks: list[bytes] = []
        total = 0
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total > max_bytes:
                raise FeedError("too_large", f"more than {max_bytes} bytes")
            chunks.append(chunk)
    return FetchResult(status, b"".join(chunks), new_etag, new_modified, final_url)

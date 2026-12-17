"""Bluesky Jetstream frames (S6, M10): created feed posts and resume cursors, v1 and v2 wire formats.

v1 (``/subscribe``, hosts ``jetstream1.us-west`` and ``jetstream2.us-east``): one object per frame,
``{"did", "time_us", "kind": "commit" | "identity" | "account", "commit": {"operation", "collection",
"rkey", "record", ...}}``. Hosts that run Jetstream v2 add ``cursor`` (the v2 sequence number); unused here.

v2 (``/xrpc/network.bsky.jetstream.subscribeEvents``): ``{"$type": "message", "payload": {"$type":
"network.bsky.jetstream.subscribeEvents#commit", "seq", "did", "time", "witnessedAt", "operation",
"collection", "rkey", "record"}}``. ``#identity``, ``#account`` and ``#sync`` payloads carry the same
``seq`` and ``time``; ``#info`` frames carry neither; an ``error`` frame is terminal (the server closes the
connection after it).

The cursor is the event time in unix microseconds: v1 ``time_us``, v2 ``witnessedAt`` (else ``time``), the
value v2 resolves timestamp cursors against. Both endpoints accept it as ``?cursor=`` (v2 reads values
>= 1e15 as times) and replay from it inclusively and at least once, so counting must be idempotent per post
URI (``app.intel.mentions.BucketCounter``). Recorded frames: ``tests/unit/data/community/jetstream_v*.jsonl``.

Frames are untrusted input: ``parse_event`` never raises. A malformed frame is skipped (None, or its cursor
when its time is valid) and logged.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import structlog

log = structlog.get_logger(__name__)

POST_COLLECTION = "app.bsky.feed.post"
# v2 reads a cursor below 1e15 as a sequence number, not as a time (2001-09-09 in microseconds).
MIN_CURSOR_US = 10**15
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

_V2_EVENT = "network.bsky.jetstream.subscribeEvents#"
_V2_KINDS = frozenset({"commit", "identity", "account", "sync"})
_LINK_FACET = "app.bsky.richtext.facet#link"
_STRIPPED_FACETS = frozenset({_LINK_FACET, "app.bsky.richtext.facet#tag", "app.bsky.richtext.facet#mention"})
_MAX_FACETS = 100
_DID_RE = re.compile(r"did:[a-z]+:[A-Za-z0-9._:%-]{1,2048}")
_RKEY_RE = re.compile(r"[A-Za-z0-9._:~-]{1,512}")
# Links typed without a facet: scheme or www. URLs, and host/path as clients display shortened links.
_URL_RE = re.compile(r"(?:https?://|www\.)\S+|\b(?:[a-z0-9-]+\.)+[a-z]{2,}[a-z0-9-]*/\S*", re.IGNORECASE)
_TAG_RE = re.compile(r"(?<!\w)[#$@]\S+")  # hashtags, cashtags, @handles


@dataclass(frozen=True, slots=True)
class Post:
    """A created ``app.bsky.feed.post``. ``time_us`` is Jetstream's event time (unix µs), also the cursor."""

    did: str
    uri: str
    text: str
    time_us: int
    link_only: bool


def parse_event(raw: str | bytes) -> Post | int | None:
    """A created feed post (v1 or v2 frame) as ``Post``; any other event with a valid time as its cursor
    (``time_us``); None for a frame without a valid event time (v2 ``#info``, a v2 ``error`` frame, a frame
    that is not a JSON object). Never raises: a created post with an invalid DID, record key or record is
    skipped (its cursor is returned) and logged, like a v2 ``error`` frame (e.g. ``ConsumerTooSlow``; the
    server closes the connection after it).
    """
    try:
        message = json.loads(raw)
    except (ValueError, RecursionError):  # JSONDecodeError, UnicodeDecodeError, absurd nesting
        log.warning("jetstream.bad_frame", reason="not JSON", frame=repr(raw[:120]))
        return None
    if not isinstance(message, dict):
        log.warning("jetstream.bad_frame", reason="not an object", frame=repr(raw[:120]))
        return None
    if "$type" in message:
        return _parse_v2(message)
    return _parse_v1(message)


def stream_url(base: str, *, cursor_us: int | None) -> str:
    """``base`` with ``cursor=<cursor_us>`` replacing any cursor in it (none when ``cursor_us`` is None).

    The rest of the query (``wantedCollections``, ``collections``, ``kinds``, ...) stays byte for byte. Raises
    ValueError for a URL that is not ws/wss or a cursor below ``MIN_CURSOR_US`` (not a unix-µs time).
    """
    parts = urlsplit(base)
    if parts.scheme not in ("ws", "wss") or not parts.netloc:
        raise ValueError(f"jetstream URL must be ws:// or wss://, not {base[:120]!r}")
    query = [item for item in parts.query.split("&") if item and item.split("=", 1)[0] != "cursor"]
    if cursor_us is not None:
        if isinstance(cursor_us, bool) or not isinstance(cursor_us, int) or cursor_us < MIN_CURSOR_US:
            raise ValueError(
                f"cursor must be a unix time in microseconds (>= {MIN_CURSOR_US}), not {cursor_us!r}"
            )
        query.append(f"cursor={cursor_us}")
    return urlunsplit(parts._replace(query="&".join(query)))


def is_link_only(text: str, facets: object = None) -> bool:
    """True when the post text holds at least one link and no letters besides links, hashtags, cashtags and
    @handles. Links and tags come from ``record.facets`` (link/tag/mention ranges in UTF-8 byte offsets) and
    from URLs typed without a facet."""
    data = text.encode("utf-8")
    spans: list[tuple[int, int]] = []
    has_link = False
    for span, kinds in _facet_spans(facets, len(data)):
        has_link = has_link or _LINK_FACET in kinds
        if kinds & _STRIPPED_FACETS:
            spans.append(span)
    rest = _without_spans(data, spans).decode("utf-8", errors="ignore")
    rest, typed_links = _URL_RE.subn(" ", rest)
    if not (has_link or typed_links):
        return False
    return not any(char.isalpha() for char in _TAG_RE.sub(" ", rest))


def _bad(reason: str, message: object) -> None:
    log.warning("jetstream.bad_frame", reason=reason, frame=str(message)[:120])


def _parse_v1(message: dict[str, Any]) -> Post | int | None:
    time_us = message.get("time_us")
    if type(time_us) is not int or time_us <= 0:
        _bad("v1 event without a valid time_us", message)
        return None
    if message.get("kind") != "commit":
        return time_us  # identity, account
    commit = message.get("commit")
    if not isinstance(commit, dict):
        _bad("v1 commit without a commit body", message)
        return time_us
    post = _created_post(message.get("did"), time_us, commit)
    return time_us if post is None else post


def _parse_v2(message: dict[str, Any]) -> Post | int | None:
    frame = message.get("$type")
    if frame == "error":
        log.warning(
            "jetstream.error_frame",
            error=str(message.get("error"))[:80],
            detail=str(message.get("message"))[:200],
        )
        return None
    payload = message.get("payload")
    if frame != "message" or not isinstance(payload, dict) or not isinstance(payload.get("$type"), str):
        _bad("v2 frame without a message payload", message)
        return None
    kind = payload["$type"].removeprefix(_V2_EVENT)
    time_us = _iso_us(payload.get("witnessedAt"))
    if time_us is None:
        time_us = _iso_us(payload.get("time"))
    if time_us is None:
        if kind in _V2_KINDS:
            _bad(f"v2 {kind} event without a valid time", payload)
        return None  # #info and unknown advisories carry no time
    if kind != "commit":
        return time_us
    post = _created_post(payload.get("did"), time_us, payload)
    return time_us if post is None else post


def _created_post(did: object, time_us: int, body: dict[str, Any]) -> Post | None:
    """The post of a created ``app.bsky.feed.post`` commit; None for other commits and invalid posts."""
    if body.get("operation") != "create" or body.get("collection") != POST_COLLECTION:
        return None
    rkey = body.get("rkey")
    record = body.get("record")
    if not isinstance(did, str) or not _DID_RE.fullmatch(did):
        _bad("created post with an invalid DID", body)
        return None
    if not isinstance(rkey, str) or not _RKEY_RE.fullmatch(rkey) or rkey in (".", ".."):
        _bad("created post with an invalid record key", body)
        return None
    if not isinstance(record, dict):
        _bad("created post without a record", body)
        return None
    text = record.get("text")
    text = text if isinstance(text, str) else ""
    return Post(
        did=did,
        uri=f"at://{did}/{POST_COLLECTION}/{rkey}",
        text=text,
        time_us=time_us,
        link_only=is_link_only(text, record.get("facets")),
    )


def _iso_us(value: object) -> int | None:
    """RFC 3339 time with zone (v2: six fractional digits, ``Z``) as unix microseconds; None when invalid."""
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    time_us = (moment - EPOCH) // timedelta(microseconds=1)
    return time_us if time_us > 0 else None


def _facet_spans(facets: object, size: int) -> list[tuple[tuple[int, int], frozenset[str]]]:
    if not isinstance(facets, list):
        return []
    spans: list[tuple[tuple[int, int], frozenset[str]]] = []
    for facet in facets[:_MAX_FACETS]:
        if not isinstance(facet, dict):
            continue
        index, features = facet.get("index"), facet.get("features")
        if not isinstance(index, dict) or not isinstance(features, list):
            continue
        start, end = index.get("byteStart"), index.get("byteEnd")
        if type(start) is not int or type(end) is not int or not 0 <= start < end <= size:
            continue  # bool offsets are rejected too (type() is exact)
        kinds = frozenset(
            str(f["$type"]) for f in features if isinstance(f, dict) and isinstance(f.get("$type"), str)
        )
        spans.append(((start, end), kinds))
    return spans


def _without_spans(data: bytes, spans: list[tuple[int, int]]) -> bytes:
    kept: list[bytes] = []
    position = 0
    for start, end in sorted(spans):
        if start > position:
            kept.append(data[position:start])
        position = max(position, end)
    kept.append(data[position:])
    return b" ".join(kept)

"""Jetstream frames (S6): recorded v1 and v2 envelopes, cursors, link-only posts and stream URLs."""

from __future__ import annotations

import calendar
import json
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from app.intel.jetstream import MIN_CURSOR_US, Post, is_link_only, parse_event, stream_url

DATA = Path(__file__).parent / "data" / "community"


def _frames(name: str) -> list[dict[str, Any]]:
    lines = (DATA / name).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def _iso_us(value: str) -> int:
    moment = datetime.fromisoformat(value)
    return calendar.timegm(moment.utctimetuple()) * 1_000_000 + moment.microsecond


def _v1_post(**record: Any) -> dict[str, Any]:
    frame = next(f for f in _frames("jetstream_v1.jsonl") if f["kind"] == "commit")
    frame = json.loads(json.dumps(frame))
    frame["commit"]["operation"] = "create"
    frame["commit"]["collection"] = "app.bsky.feed.post"
    frame["commit"]["record"] = {"$type": "app.bsky.feed.post", "text": "", **record}
    return frame


def test_v1_fixture_posts_and_cursors() -> None:
    frames = _frames("jetstream_v1.jsonl")
    kinds: Counter[str] = Counter()
    for frame in frames:
        result = parse_event(json.dumps(frame))
        commit = frame.get("commit") or {}
        if frame["kind"] == "commit" and commit["operation"] == "create":
            assert isinstance(result, Post)
            assert result.did == frame["did"]
            assert result.uri == f"at://{frame['did']}/app.bsky.feed.post/{commit['rkey']}"
            assert result.time_us == frame["time_us"]
            assert result.text == ""
            assert result.link_only is False
            kinds["post"] += 1
        else:
            assert result == frame["time_us"]  # deletes, identity and account events: the cursor only
            kinds[frame["kind"] if frame["kind"] != "commit" else commit["operation"]] += 1
    assert kinds == {"post": 100, "delete": 15, "identity": 15, "account": 3}


def test_v2_fixture_posts_and_cursors() -> None:
    frames = _frames("jetstream_v2.jsonl")
    posts = cursors = 0
    for frame in frames:
        payload = frame["payload"]
        result = parse_event(json.dumps(frame).encode("utf-8"))  # bytes frames are accepted too
        expected_us = _iso_us(payload["witnessedAt"])
        if payload["$type"].endswith("#commit") and payload["operation"] == "create":
            assert isinstance(result, Post)
            assert result.uri == f"at://{payload['did']}/app.bsky.feed.post/{payload['rkey']}"
            assert result.time_us == expected_us
            posts += 1
        else:
            assert result == expected_us
            cursors += 1
    assert (posts, cursors) == (25, 12)


def test_v2_cursor_falls_back_to_time() -> None:
    frame = next(f for f in _frames("jetstream_v2.jsonl") if f["payload"]["$type"].endswith("#identity"))
    del frame["payload"]["witnessedAt"]
    frame["payload"]["time"] = "2026-12-15T01:18:35.000001Z"
    assert parse_event(json.dumps(frame)) == _iso_us("2026-12-15T01:18:35.000001+00:00")


@pytest.mark.parametrize(
    ("operation", "collection"),
    [("update", "app.bsky.feed.post"), ("delete", "app.bsky.feed.post"), ("create", "app.bsky.feed.like")],
)
def test_other_commits_return_the_cursor(operation: str, collection: str) -> None:
    v1 = _v1_post(text="BTC to the moon")
    v1["commit"].update(operation=operation, collection=collection)
    assert parse_event(json.dumps(v1)) == v1["time_us"]

    v2 = next(f for f in _frames("jetstream_v2.jsonl") if f["payload"].get("operation") == "create")
    v2["payload"].update(operation=operation, collection=collection)
    assert parse_event(json.dumps(v2)) == _iso_us(v2["payload"]["witnessedAt"])


def _link_facet(start: int, end: int) -> dict[str, Any]:
    return {
        "index": {"byteStart": start, "byteEnd": end},
        "features": [{"$type": "app.bsky.richtext.facet#link", "uri": "https://www.coindesk.com/markets/x"}],
    }


def test_post_text_and_link_facet() -> None:
    link = "Read more"  # the link text shown by the client, not a URL
    text = f"Bitcoin ETF flows {link}"
    start = len(text.encode()) - len(link.encode())
    post = parse_event(json.dumps(_v1_post(text=text, facets=[_link_facet(start, len(text.encode()))])))
    assert isinstance(post, Post)
    assert post.text == text
    assert post.link_only is False  # words besides the link

    only_link = parse_event(json.dumps(_v1_post(text=link, facets=[_link_facet(0, len(link.encode()))])))
    assert isinstance(only_link, Post)
    assert only_link.link_only is True


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("https://example.com/a", True),
        ("www.example.com", True),
        ("coindesk.com/markets/btc-etf", True),
        ("$BTC #crypto @someone.bsky.social https://t.co/x \U0001f680 100%", True),
        ("Bitcoin breaks out https://example.com/a", False),
        ("Bitcoin breaks out", False),
        ("", False),
        ("#bitcoin $BTC", False),  # no link at all
    ],
)
def test_link_only_without_facets(text: str, expected: bool) -> None:
    assert is_link_only(text) is expected


def test_link_only_uses_utf8_byte_offsets() -> None:
    text = "\U0001f680\U0001f680 read this"  # each rocket is 4 bytes in UTF-8
    start = len("\U0001f680\U0001f680 ".encode())
    facets = [
        {
            "index": {"byteStart": start, "byteEnd": len(text.encode())},
            "features": [{"$type": "app.bsky.richtext.facet#link", "uri": "https://example.com"}],
        }
    ]
    assert is_link_only(text, facets) is True  # the link text "read this" is the link
    assert is_link_only(text, [{"index": {"byteStart": True, "byteEnd": 99}, "features": []}]) is False
    assert is_link_only(text, "not a list") is False


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        b"\xff\xfe",
        "[1, 2]",
        pytest.param("[" * 100_000, id="deep-nesting"),
        json.dumps({"kind": "commit", "did": "did:plc:abc"}),  # v1 without time_us
        json.dumps({"time_us": True, "kind": "identity"}),
        json.dumps({"$type": "error", "error": "ConsumerTooSlow", "message": "slow"}),
        json.dumps({"$type": "message", "payload": {"$type": "network.bsky.jetstream.subscribeEvents#info"}}),
        json.dumps(
            {"$type": "message", "payload": {"$type": "network.bsky.jetstream.subscribeEvents#commit"}}
        ),
        json.dumps({"$type": "other"}),
    ],
)
def test_unusable_frames_return_none(raw: str | bytes) -> None:
    assert parse_event(raw) is None


@pytest.mark.parametrize(
    ("field", "value"),
    [("did", "not-a-did"), ("rkey", "../x"), ("record", None)],
)
def test_invalid_created_post_is_skipped_with_its_cursor(field: str, value: object) -> None:
    frame = _v1_post(text="$BTC")
    if field == "did":
        frame["did"] = value
    else:
        frame["commit"][field] = value
    assert parse_event(json.dumps(frame)) == frame["time_us"]


def test_stream_url() -> None:
    base = "wss://jetstream2.us-east.bsky.network/subscribe?wantedCollections=app.bsky.feed.post"
    cursor = 1_797_297_486_784_790
    assert stream_url(base, cursor_us=None) == base
    with_cursor = stream_url(base, cursor_us=cursor)
    assert with_cursor == f"{base}&cursor={cursor}"
    assert stream_url(with_cursor, cursor_us=cursor + 1) == f"{base}&cursor={cursor + 1}"
    assert stream_url(with_cursor, cursor_us=None) == base
    assert stream_url("ws://localhost:8765/subscribe", cursor_us=cursor) == (
        f"ws://localhost:8765/subscribe?cursor={cursor}"
    )
    with pytest.raises(ValueError, match="ws:// or wss://"):
        stream_url("https://jetstream2.us-east.bsky.network/subscribe", cursor_us=None)
    with pytest.raises(ValueError, match="cursor must be a unix time"):
        stream_url(base, cursor_us=MIN_CURSOR_US - 1)  # a v2 sequence number, not a time

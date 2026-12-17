"""Record the community fixtures once from the public endpoints (network; never run by the tests).

Run from ``backend/``: ``.venv\\Scripts\\python.exe tests\\unit\\data\\community\\record_fixtures.py``

- ``jetstream_v1.jsonl``: Jetstream v1 ``/subscribe`` (20 s at most), ``jetstream_v2.jsonl``: Jetstream v2
  ``subscribeEvents`` (9 s at most). A balanced sample per event category, at most 202 messages in total.
  Post records keep only ``$type``, ``createdAt`` and ``langs``; ``text`` is emptied and facets, embeds,
  replies and labels are removed. Other strings are cut to 200 characters. DIDs and handles (public) stay.
- ``fng_limit10.json``: ``https://api.alternative.me/fng/?limit=10``, unchanged.

Recorded 15 Dec 2026 ~01:18 UTC (file times; the frames carry their own event times).

Normal TLS certificate checks; read-only, unauthenticated requests.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
from websockets.asyncio.client import connect

OUT = Path(__file__).parent
V1_URL = "wss://jetstream2.us-east.bsky.network/subscribe?wantedCollections=app.bsky.feed.post"
V2_URL = (
    "wss://jetstream.us-east.bsky.network/xrpc/network.bsky.jetstream.subscribeEvents"
    "?collections=app.bsky.feed.post"
)
FNG_URL = "https://api.alternative.me/fng/?limit=10"
USER_AGENT = "crypto-intel/1.0 (personal monitoring; contact via repository)"
V1_CAPS = {"post": 100, "delete": 15, "update": 5, "commit_other": 5, "identity": 15, "account": 10}
V2_CAPS = {
    "post": 25,
    "delete": 5,
    "update": 2,
    "commit_other": 2,
    "identity": 6,
    "account": 4,
    "sync": 3,
    "info": 2,
    "error": 1,
    "other": 2,
}
POST_KEYS = ("$type", "createdAt", "langs")
MAX_STRING = 200


def _commit_category(commit: dict[str, Any]) -> str:
    operation = commit.get("operation")
    if commit.get("collection") != "app.bsky.feed.post":
        return "commit_other"
    return {"create": "post", "delete": "delete", "update": "update"}.get(str(operation), "commit_other")


def _category(message: dict[str, Any]) -> str:
    if "$type" in message:  # v2 frame
        if message["$type"] == "error":
            return "error"
        payload = message.get("payload") or {}
        kind = str(payload.get("$type", "")).rpartition("#")[2]
        if kind == "commit":
            return _commit_category(payload)
        return kind if kind in ("identity", "account", "sync", "info") else "other"
    kind = message.get("kind")
    if kind == "commit":
        return _commit_category(message.get("commit") or {})
    return str(kind) if kind in ("identity", "account") else "other"


def _post_record(record: dict[str, Any]) -> dict[str, Any]:
    kept = {key: record[key] for key in POST_KEYS if key in record}
    kept["text"] = ""
    return kept


def _cut(value: Any) -> Any:
    if isinstance(value, str):
        return value[:MAX_STRING]
    if isinstance(value, list):
        return [_cut(item) for item in value]
    if isinstance(value, dict):
        return {key: _cut(item) for key, item in value.items()}
    return value


def sanitize(message: dict[str, Any]) -> dict[str, Any]:
    body = message.get("payload") if "$type" in message else message.get("commit")
    if isinstance(body, dict) and isinstance(body.get("record"), dict):
        collection = body.get("collection")
        if collection == "app.bsky.feed.post":
            body["record"] = _post_record(body["record"])
        else:
            body["record"] = {"$type": body["record"].get("$type")}
    return dict(_cut(message))


async def record(url: str, seconds: float, caps: dict[str, int]) -> tuple[list[str], dict[str, Any]]:
    kept: list[str] = []
    counts: Counter[str] = Counter()
    stored: Counter[str] = Counter()
    received_bytes = 0
    started = time.monotonic()
    async with connect(url, open_timeout=15, max_size=2**22) as ws:
        extensions = ws.response.headers.get("Sec-WebSocket-Extensions") if ws.response else None
        while (remaining := seconds - (time.monotonic() - started)) > 0:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
            except TimeoutError:
                break
            received_bytes += len(raw)
            message = json.loads(raw)
            category = _category(message)
            counts[category] += 1
            if stored[category] < caps.get(category, 0):
                stored[category] += 1
                kept.append(json.dumps(sanitize(message), ensure_ascii=False, separators=(",", ":")))
            if all(stored[name] >= cap for name, cap in caps.items()):
                break
    elapsed = time.monotonic() - started
    summary = {
        "url": url,
        "seconds": round(elapsed, 1),
        "messages": sum(counts.values()),
        "decoded_bytes": received_bytes,
        "negotiated_extensions": extensions,
        "received": dict(counts),
        "stored": dict(stored),
    }
    return kept, summary


async def record_jetstream(recorded_at: str) -> None:
    for name, url, seconds, caps in (
        ("jetstream_v1.jsonl", V1_URL, 20.0, V1_CAPS),
        ("jetstream_v2.jsonl", V2_URL, 9.0, V2_CAPS),
    ):
        try:
            lines, summary = await record(url, seconds, caps)
        except Exception as exc:  # report and continue with the next source
            print(json.dumps({"url": url, "error": f"{type(exc).__name__}: {exc}"[:300]}), flush=True)
            continue
        if lines:
            (OUT / name).write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(json.dumps({"file": name, "recorded_at": recorded_at, **summary}), flush=True)


def record_fng(recorded_at: str) -> None:
    response = httpx.get(FNG_URL, timeout=20.0, headers={"User-Agent": USER_AGENT})
    response.raise_for_status()
    json.loads(response.content)
    (OUT / "fng_limit10.json").write_bytes(response.content)
    print(
        json.dumps({"file": "fng_limit10.json", "recorded_at": recorded_at, "bytes": len(response.content)})
    )


def main(targets: list[str]) -> None:
    """Targets: ``jetstream``, ``fng`` (default: both)."""
    recorded_at = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    if "jetstream" in targets:
        asyncio.run(record_jetstream(recorded_at))
    if "fng" in targets:
        record_fng(recorded_at)


if __name__ == "__main__":
    main(sys.argv[1:] or ["jetstream", "fng"])

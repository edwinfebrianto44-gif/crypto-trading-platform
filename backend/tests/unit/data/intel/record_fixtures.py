"""Record the real feed fixtures once (network; never run by the tests).

Run from ``backend/``: ``.venv\\Scripts\\python.exe tests\\unit\\data\\intel\\record_fixtures.py``.
Each feed is fetched once with the default INTEL_USER_AGENT and normal TLS checks, then cut at the byte level
(header, the first items, the closing tags; the items themselves are unchanged) to at most 10 items and 50 KB.
"""

from __future__ import annotations

import re
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx

OUT = Path(__file__).parent
USER_AGENT = "crypto-intel/1.0 (personal monitoring; contact via repository)"
FEEDS = {
    "fed_press_all.xml": "https://www.federalreserve.gov/feeds/press_all.xml",
    "sec_press.xml": "https://www.sec.gov/news/pressreleases.rss",
    "coindesk_fb.xml": "https://feeds.feedburner.com/CoinDesk",
}
MAX_ITEMS = 10
MAX_BYTES = 50_000


def trim(body: bytes) -> tuple[bytes, int]:
    tag = b"item" if re.search(rb"<item[\s>]", body) else b"entry"
    starts = [m.start() for m in re.finditer(rb"<" + tag + rb"[\s>]", body)]
    ends = [m.end() for m in re.finditer(rb"</" + tag + rb">", body)]
    if not starts or len(starts) != len(ends):
        raise SystemExit(f"cannot cut: {len(starts)} starts, {len(ends)} ends")
    head, tail = body[: starts[0]], body[ends[-1] :]
    for count in range(min(MAX_ITEMS, len(starts)), 0, -1):
        cut = head + body[starts[0] : ends[count - 1]] + tail
        if len(cut) <= MAX_BYTES:
            return cut, count
    raise SystemExit("a single item is larger than the limit")


def main() -> None:
    with httpx.Client(timeout=30.0, headers={"User-Agent": USER_AGENT}, follow_redirects=True) as http:
        for name, url in FEEDS.items():
            response = http.get(url)
            response.raise_for_status()
            body, count = trim(response.content)
            (OUT / name).write_bytes(body)
            print(
                name, response.status_code, str(response.url), len(response.content), "->", len(body), count
            )
    print("recorded", datetime.now(UTC).isoformat(timespec="seconds"), file=sys.stderr)


if __name__ == "__main__":
    main()

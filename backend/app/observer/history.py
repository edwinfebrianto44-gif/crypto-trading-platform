"""Reads the news the main stack already stored, with the observer's own prompt, into ``history.sqlite3``.

Input: JSON lines exported read-only from ``news_items`` (url, title, summary, published, seen, source, tier)
plus lines ``{"up": "<hour>"}`` for the hours in which the server was running. The times are those of the real
collection. A reading counts from ten minutes after the news was first seen, longer than a live reading
usually takes. The first reading of an item is final here too.

The model was already answering under the same id on 17 December 2026, so its training cannot contain the
prices after that day. History still only trains and explores: its result never decides a verdict.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Iterable
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Final

import httpx
from pydantic import SecretStr

from app.intel.feeds import RawItem
from app.llm.gemini import GeminiClient
from app.observer import analysis
from app.observer.features import HOUR_MS
from app.observer.service import ALIASES, ENV_FILE, FEEDS, Observer, _secrets
from app.observer.store import STATE_DIR, open_db
from app.schemas.feeds import load_aliases

DELAY_MS: Final = 10 * 60_000
BATCH: Final = 10


def _stamp(text: str) -> int:
    return int(datetime.fromisoformat(text).timestamp() * 1000)


class History(Observer):
    """The live code path with the clock of the original collection."""

    seen_ms = 0

    def load(self, lines: Iterable[str]) -> int:
        rows = [json.loads(line) for line in lines]
        self._now = lambda: self.seen_ms / 1000
        count = 0
        for row in sorted((r for r in rows if "url" in r), key=lambda r: _stamp(r["seen"])):
            self.seen_ms = _stamp(row["seen"])
            source = row["source"]
            FEEDS.setdefault(source, (row["tier"], ""))
            count += self._store(
                RawItem(source, row["title"], row["url"], row["summary"], row["published"], None)
            )
        self._db.executemany(
            "INSERT OR IGNORE INTO ticks VALUES (?, 1, 1, 0)",
            [(_stamp(r["up"]) // HOUR_MS * HOUR_MS,) for r in rows if "up" in r],
        )
        self._now = time.time
        return count

    async def fundamentals(self, since_ms: int) -> None:
        """Past Fear & Greed and settled funding, each at the time it became known."""
        day = await self._json("https://api.alternative.me/fng/?limit=60")
        rows = [(int(d["timestamp"]) * 1000, "fear_greed", float(d["value"])) for d in day["data"]]
        for asset in analysis.ASSETS:
            data = await self._json(
                f"https://www.okx.com/api/v5/public/funding-rate-history?instId={asset}-USDT-SWAP&limit=100"
            )
            rows += [
                (int(d["fundingTime"]), f"funding:{asset}", float(d["realizedRate"])) for d in data["data"]
            ]
        self._db.executemany(
            "INSERT OR IGNORE INTO snapshots VALUES (?, ?, ?)", [r for r in rows if r[0] >= since_ms]
        )

    def _ready(self, item_id: int) -> int:
        seen: int = self._db.execute("SELECT seen_ms FROM items WHERE id = ?", (item_id,)).fetchone()[0]
        return seen + DELAY_MS

    async def read_all(self, budget: int) -> int:
        """Read what is left, at most ``budget`` requests; run it again to continue."""
        if self._gemini is None:
            return 0
        done = 0
        for _ in range(budget):
            waiting = self._db.execute(
                "SELECT i.id, i.title, i.summary, "
                "(SELECT count(*) FROM attempts a WHERE a.item_id = i.id) n FROM items i "
                "LEFT JOIN readings r ON r.item_id = i.id WHERE r.item_id IS NULL AND i.stale = 0 AND n < 3 "
                "ORDER BY n, i.id"
            ).fetchall()
            if not waiting:
                break
            batch = waiting[:1] if waiting[0][3] else [w for w in waiting if not w[3]][:BATCH]
            count = await self._ask(self._gemini, batch)
            done += count or 0
            print(f"dibaca {done}, sisa {len(waiting) - (count or 0)}", flush=True)
            await asyncio.sleep(self._gap if count is not None else 30)
        return done


async def _run(folder: Path, source: Path | None, budget: int) -> None:
    async with httpx.AsyncClient(timeout=25) as http:
        gemini = GeminiClient(
            http,
            api_key=SecretStr(_secrets(ENV_FILE)["GEMINI_API_KEY"]),
            model=analysis.MODEL,
            timeout_s=60,
            max_output_tokens=8192,
        )
        with closing(open_db(folder / "history.sqlite3")) as db:
            history = History(db, http, gemini, load_aliases(ALIASES))
            if source is not None:
                with source.open(encoding="utf-8") as lines:
                    print(f"berita masuk: {history.load(lines)}")
                first = db.execute("SELECT min(seen_ms) FROM items").fetchone()[0]
                await history.fundamentals(first - 48 * HOUR_MS)
            await history.read_all(budget)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.observer.history", description=__doc__)
    parser.add_argument("--import", dest="source", type=Path)
    parser.add_argument("--calls", type=int, default=0, help="most Gemini requests to send now")
    parser.add_argument("--folder", type=Path, default=STATE_DIR)
    args = parser.parse_args(argv)
    os.umask(0o077)
    asyncio.run(_run(args.folder, args.source, args.calls))
    return 0


if __name__ == "__main__":
    sys.exit(main())

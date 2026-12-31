"""The observer service: collect public news and fundamentals, let the model read the news, store the result.

It never trades, never sees a price, position or account, and nothing reads its output to decide a trade. The
only secrets it takes from the project's ``.env`` are the Gemini key and the two Telegram values. Numbers on
the dashboard are provisional until a planned look; the protocol lock keeps them from being used for tuning.
"""

from __future__ import annotations

import argparse
import asyncio
import gzip
import json
import os
import sqlite3
import sys
import time
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import httpx
from pydantic import SecretStr

from app.core.config import ConfigError, TelegramSettings, load_settings
from app.core.resilience.backoff import TransientError
from app.core.timefmt import WIB
from app.intel.classify import assess
from app.intel.dedupe import ClusterCandidate, find_cluster
from app.intel.feeds import FeedError, RawItem, fetch, parse_feed_xml
from app.intel.normalize import canonical_url, parse_published, title_tokens
from app.llm.gemini import GeminiClient, GeminiError
from app.notifier.telegram import TelegramClient, TelegramPermanentError
from app.observer import analysis
from app.observer.dashboard import render
from app.observer.features import HOUR_MS, protocol_hash
from app.observer.store import DAY_MS, DB_NAME, STATE_DIR, open_db, read_only, valid_days, valid_hours
from app.schemas.feeds import AliasesFile, load_aliases

ROOT: Final = Path(__file__).resolve().parents[3]
ENV_FILE: Final = ROOT / ".env"
ALIASES: Final = ROOT / "config/asset_aliases.yaml"
USER_AGENT: Final = "crypto-news-observer/1.0 (personal research; RSS reader)"
FEEDS: Final = {
    "fed": ("official", "https://www.federalreserve.gov/feeds/press_all.xml"),
    "sec": ("official", "https://www.sec.gov/news/pressreleases.rss"),
    "ecb": ("official", "https://www.ecb.europa.eu/rss/press.html"),
    "cnbc_economy": ("major", "https://www.cnbc.com/id/20910258/device/rss/rss.html"),
    # Its own address already limits the main stack (HTTP 429); FeedBurner carries the same stories.
    "coindesk": ("crypto_media", "https://feeds.feedburner.com/CoinDesk"),
    "cointelegraph": ("crypto_media", "https://cointelegraph.com/rss"),
    "decrypt": ("crypto_media", "https://decrypt.co/feed"),
    "dlnews": ("crypto_media", "https://www.dlnews.com/arc/outboundfeeds/rss/"),
    "protos": ("crypto_media", "https://protos.com/feed/"),
    "cryptonews": ("crypto_media", "https://crypto.news/feed/"),
    "cryptopotato": ("crypto_media", "https://cryptopotato.com/feed/"),
    "newsbtc": ("crypto_media", "https://www.newsbtc.com/feed/"),
    "bitcoinmagazine": ("crypto_media", "https://bitcoinmagazine.com/feed"),
    "theblock": ("crypto_media", "https://www.theblock.co/rss.xml"),
    "rekt": ("crypto_media", "https://rekt.news/rss/feed.xml"),
}
CYCLE_S: Final = 300
STALE_MS: Final = 24 * HOUR_MS  # older news is stored but not read: its effect is already past
WAITING_MS: Final = HOUR_MS  # an unread item older than this makes the hour incomplete
BATCH: Final = 10
BATCHES_PER_CYCLE: Final = 5
CALLS_PER_DAY: Final = 150  # the news service of the main stack keeps its own, separate allowance
CALL_GAP_S: Final = 7.0
SMALL_BATCH_EVERY_MS: Final = 9 * 60_000
MAX_ATTEMPTS: Final = 3
EVALUATE_EVERY_MS: Final = 6 * HOUR_MS
TITLE: Final = "🔎 <b>PENGAMAT LLM</b> · hanya mengamati, tidak bertransaksi"

Now = Callable[[], float]


def _ms(now: Now) -> int:
    return int(now() * 1000)


class ProtocolError(RuntimeError):
    pass


class Observer:
    def __init__(
        self,
        db: sqlite3.Connection,
        http: httpx.AsyncClient,
        gemini: GeminiClient | None,
        aliases: AliasesFile,
        *,
        now: Now = time.time,
        call_gap_s: float = CALL_GAP_S,
    ) -> None:
        self._db, self._http, self._gemini, self._aliases, self._now = db, http, gemini, aliases, now
        self._gap = call_gap_s
        self._validators: dict[str, tuple[str | None, str | None]] = {}
        lock(db, _ms(now))

    # --- collecting

    async def _feed(self, source: str, url: str) -> list[RawItem] | None:
        etag, modified = self._validators.get(source, (None, None))
        try:
            result = await fetch(
                self._http,
                url,
                etag=etag,
                last_modified=modified,
                max_bytes=2_000_000,
                user_agent=USER_AGENT,
            )
            if result.status == 304:
                return []
            if result.body is None:
                raise FeedError("malformed", f"HTTP {result.status}")
            items = parse_feed_xml(source, result.body)
        except (httpx.HTTPError, FeedError) as exc:
            print(f"{source}: {type(exc).__name__} {exc}"[:200], file=sys.stderr, flush=True)
            return None
        self._validators[source] = (result.etag, result.last_modified)
        return items

    async def collect(self) -> int:
        """Fetch every feed once, store the new items and one tick."""
        results = await asyncio.gather(*(self._feed(s, url) for s, (_, url) in FEEDS.items()))
        new = sum(self._store(item) for items in results for item in reversed(items or []))
        now = _ms(self._now)
        self._db.execute(
            "INSERT OR IGNORE INTO ticks VALUES (?, ?, ?, ?)",
            (now, sum(r is not None for r in results), len(FEEDS), len(self._pending(now - WAITING_MS))),
        )
        return new

    def _store(self, raw: RawItem) -> bool:
        db, seen = self._db, _ms(self._now)
        try:
            url = canonical_url(raw.url)
        except ValueError:
            return False
        if db.execute("SELECT 1 FROM items WHERE url = ?", (url,)).fetchone():
            return False
        title, summary = raw.title, analysis.clean(raw.summary)
        published = parse_published(raw.published_raw)
        published_ms = int(published.timestamp() * 1000) if published else None
        stale = published_ms is None or seen - published_ms > STALE_MS
        near = [
            ClusterCandidate(cluster, title_tokens(text), datetime.fromtimestamp(at / 1000, UTC))
            for cluster, text, at in db.execute(
                "SELECT cluster, title, seen_ms FROM items WHERE seen_ms > ?", (seen - 2 * DAY_MS,)
            )
        ]
        at = datetime.fromtimestamp(seen / 1000, UTC)
        same = find_cluster(title_tokens(title), at, near, window=timedelta(days=2))
        rules = assess(
            title,
            summary,
            lang=None,
            aliases=self._aliases,
            focus_assets=frozenset(analysis.ASSETS),
            verification="unverified",
            tier=FEEDS[raw.source_code][0],
        )
        item_id = db.execute("SELECT coalesce(max(id), 0) + 1 FROM items").fetchone()[0]
        db.execute(
            "INSERT INTO items VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                item_id,
                url,
                raw.source_code,
                FEEDS[raw.source_code][0],
                title,
                summary,
                published_ms,
                seen,
                same or item_id,
                stale,
                rules.sentiment if rules.relevant else "neutral",
                ",".join(a for a in rules.assets if a in analysis.ASSETS),
            ),
        )
        return True

    # --- reading

    def _ready(self, item_id: int) -> int:
        """When the reading of an item becomes usable: now, because it is about to be stored."""
        return _ms(self._now)

    def _pending(self, seen_before: int) -> list[tuple[int, str, str, int]]:
        """Unread items still worth reading, with the number of answers that failed for them."""
        return self._db.execute(
            "SELECT i.id, i.title, i.summary, (SELECT count(*) FROM attempts a WHERE a.item_id = i.id) n "
            "FROM items i LEFT JOIN readings r ON r.item_id = i.id "
            "WHERE r.item_id IS NULL AND i.stale = 0 AND i.seen_ms <= ? AND i.seen_ms > ? AND n < ? "
            "ORDER BY i.id",
            (seen_before, _ms(self._now) - STALE_MS, MAX_ATTEMPTS),
        ).fetchall()

    async def read(self) -> int:
        """Let the model read what is waiting. A failure is stored; the items stay waiting."""
        if self._gemini is None:
            return 0
        done = 0
        for number in range(BATCHES_PER_CYCLE):
            now = _ms(self._now)
            waiting = self._pending(now)
            used, last = self._db.execute(
                "SELECT count(*) FILTER (WHERE at_ms >= ?), coalesce(max(at_ms), 0) FROM calls",
                (now // DAY_MS * DAY_MS,),
            ).fetchone()
            small = len(waiting) < BATCH and now - last < SMALL_BATCH_EVERY_MS
            if not waiting or used >= CALLS_PER_DAY or small:
                break
            if number:
                await asyncio.sleep(self._gap)
            # An item that already failed is asked alone, so it cannot spoil the answer for the others.
            failed = [w for w in waiting if w[3]]
            batch = failed[:1] or waiting[:BATCH]
            count = await self._ask(self._gemini, batch)
            if count is None:
                break
            done += count
        return done

    async def _ask(self, gemini: GeminiClient, batch: list[tuple[int, str, str, int]]) -> int | None:
        """Number of stored readings, or None when Gemini itself failed."""
        texts = {i: f"{title}\n{summary}" for i, title, summary, _ in batch}
        body = analysis.prompt([{"id": i, "title": t, "summary": s} for i, t, s, _ in batch])
        at = _ms(self._now)
        try:
            result = await gemini.generate_json(body, analysis.SCHEMA, system=analysis.SYSTEM)
        except GeminiError as exc:
            # A blocked or cut-off answer belongs to the items; an outage or a quota does not.
            own_fault = exc.http_status is None and exc.status in ("permanent_error", "invalid_output")
            self._call(at, exc.status, gemini.model, batch, None, None, str(exc)[:200], own_fault)
            return 0 if own_fault else None
        tokens = result.prompt_tokens, result.output_tokens
        model = result.model_version or gemini.model
        try:
            answers = analysis.parse(result.text, frozenset(texts))
        except ValueError as exc:
            self._call(at, "invalid_output", model, batch, *tokens, type(exc).__name__, True)
            return 0
        db = self._db
        db.execute("BEGIN IMMEDIATE")
        try:
            missing = [b for b in batch if b[0] not in answers]
            call_id = self._call(at, "ok", model, batch, *tokens, None, False)
            db.executemany("INSERT INTO attempts VALUES (?, ?)", [(b[0], call_id) for b in missing])
            for item_id, r in answers.items():
                db.execute(
                    "INSERT INTO readings VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        item_id,
                        self._ready(item_id),
                        call_id,
                        r.relevant,
                        r.event_type,
                        r.novelty,
                        r.market_direction,
                        r.market_strength,
                        r.confidence,
                        r.reason[:200],
                    ),
                )
                db.executemany(
                    "INSERT INTO links VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [
                        (item_id, k.asset, k.link, k.direction, k.strength, k.duration, k.origin)
                        for k in analysis.links(r, texts[item_id])
                    ],
                )
        except BaseException:
            db.execute("ROLLBACK")
            raise
        db.execute("COMMIT")
        return len(answers)

    def _call(
        self,
        at: int,
        status: str,
        model: str,
        batch: list[tuple[int, str, str, int]],
        prompt_tokens: int | None,
        output_tokens: int | None,
        error: str | None,
        count_attempt: bool,
    ) -> int:
        cursor = self._db.execute(
            "INSERT INTO calls (at_ms, status, model, items, prompt_tokens, output_tokens, error) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (at, status, model, len(batch), prompt_tokens, output_tokens, error),
        )
        call_id = int(cursor.lastrowid or 0)
        if count_attempt:
            self._db.executemany("INSERT INTO attempts VALUES (?, ?)", [(b[0], call_id) for b in batch])
        return call_id

    # --- fundamentals

    async def _json(self, url: str) -> Any:
        response = await self._http.get(url, headers={"User-Agent": USER_AGENT})
        response.raise_for_status()
        return response.json()

    async def snapshot(self) -> int:
        """Numbers that need no language model: sentiment index, funding, market size, chain value."""

        async def fear_greed() -> dict[str, float]:
            data = await self._json("https://api.alternative.me/fng/?limit=1")
            return {"fear_greed": float(data["data"][0]["value"])}

        async def funding(asset: str) -> dict[str, float]:
            data = await self._json(
                f"https://www.okx.com/api/v5/public/funding-rate?instId={asset}-USDT-SWAP"
            )
            return {f"funding:{asset}": float(data["data"][0]["fundingRate"])}

        async def market() -> dict[str, float]:
            data = (await self._json("https://api.coingecko.com/api/v3/global"))["data"]
            return {
                "market_cap_usd": float(data["total_market_cap"]["usd"]),
                "btc_dominance": float(data["market_cap_percentage"]["btc"]),
            }

        async def chains() -> dict[str, float]:
            names = {"Ethereum": "ETH", "BSC": "BNB", "Solana": "SOL"}
            data = await self._json("https://api.llama.fi/v2/chains")
            return {f"tvl_usd:{names[c['name']]}": float(c["tvl"]) for c in data if c["name"] in names}

        hour = _ms(self._now) // HOUR_MS * HOUR_MS
        if self._db.execute("SELECT 1 FROM snapshots WHERE ts_ms >= ? LIMIT 1", (hour,)).fetchone():
            return 0
        jobs = [fear_greed(), market(), chains(), *(funding(a) for a in analysis.ASSETS)]
        found: dict[str, float] = {}
        for result in await asyncio.gather(*jobs, return_exceptions=True):
            if isinstance(result, dict):
                found |= result
            elif isinstance(result, (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError)):
                print(f"fundamental: {type(result).__name__}", file=sys.stderr, flush=True)
            else:
                raise result
        # The time they were really known, not the start of the hour.
        ready = _ms(self._now)
        self._db.executemany(
            "INSERT OR IGNORE INTO snapshots VALUES (?, ?, ?)", [(ready, k, v) for k, v in found.items()]
        )
        return len(found)


def lock(db: sqlite3.Connection, now_ms: int) -> None:
    """Store the protocol hash at the first start; refuse to continue with another protocol."""
    db.execute("INSERT OR IGNORE INTO meta VALUES ('protocol', ?)", (protocol_hash(),))
    db.execute("INSERT OR IGNORE INTO meta VALUES ('started_ms', ?)", (str(now_ms),))
    locked = db.execute("SELECT value FROM meta WHERE key = 'protocol'").fetchone()[0]
    if locked != protocol_hash():
        raise ProtocolError(
            "prompt, fitur, atau kode laporan berubah setelah pengamatan dimulai; "
            "kembalikan versi terkunci, atau mulai periode baru dengan --db lain"
        )


def health(db: sqlite3.Connection, now_ms: int) -> list[str]:
    """Collection only. It says nothing about returns on purpose."""
    day = now_ms - DAY_MS

    def one(sql: str, *args: int) -> Any:
        return db.execute(sql, args).fetchone()

    hours = valid_hours(db)
    items, stale = one("SELECT count(*), coalesce(sum(stale), 0) FROM items")
    read, relevant = one("SELECT count(*), coalesce(sum(relevant), 0) FROM readings")
    calls, failed = one(
        "SELECT count(*), count(*) FILTER (WHERE status != 'ok') FROM calls WHERE at_ms > ?", day
    )
    ok, feeds = one("SELECT feeds_ok, feeds FROM ticks ORDER BY ts_ms DESC LIMIT 1") or (0, len(FEEDS))
    per_asset = dict(
        db.execute(
            "SELECT asset, count(*) FROM links WHERE link IN ('direct', 'ecosystem') GROUP BY asset"
        ).fetchall()
    )
    indirect = one("SELECT count(DISTINCT item_id) FROM links WHERE link IN ('via_btc', 'via_market')")[0]
    return [
        f"Hari dengan data lengkap: {valid_days(hours)} (minimal 20 jam per hari)",
        f"Jam lengkap dalam 24 jam terakhir: {sum(h > day for h in hours)}",
        f"Berita: {items}, dibaca {read}, relevan {relevant}, terlalu lama untuk dibaca {stale}",
        "Dampak langsung: " + ", ".join(f"{a} {per_asset.get(a, 0)}" for a in analysis.ASSETS),
        f"Berita berdampak lewat BTC atau pasar: {indirect}",
        f"Sumber aktif: {ok} dari {feeds} · panggilan LLM 24 jam: {calls}, gagal {failed}",
    ]


def _secrets(env_file: Path) -> dict[str, str]:
    wanted = {"GEMINI_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"}
    found = {}
    for line in env_file.read_text(encoding="utf-8").splitlines():
        name, separator, value = line.partition("=")
        if separator and name.strip() in wanted:
            found[name.strip()] = value.strip().strip("\"'")
    return found


class Messages:
    """Own Telegram messages: a start, a weekly state, a warning a day at most, and each planned verdict."""

    def __init__(self, db: sqlite3.Connection, client: TelegramClient, chat_id: int, now: Now) -> None:
        self._db, self._client, self._chat, self._now = db, client, chat_id, now

    def due(self, folder: Path) -> dict[str, str]:
        now = _ms(self._now)
        local = datetime.fromtimestamp(now / 1000, WIB)
        found = {}
        state = "\n".join(health(self._db, now))
        started = int(self._db.execute("SELECT value FROM meta WHERE key = 'started_ms'").fetchone()[0])
        last = self._db.execute("SELECT coalesce(max(ready_ms), 0) FROM readings").fetchone()[0]
        if last:
            found["started"] = f"{TITLE}\nPengamatan dimulai.\n{state}"
        year, week, weekday = local.isocalendar()
        if weekday == 1 and 8 <= local.hour < 20 and now - started > 3 * DAY_MS:
            found[f"week:{year}-{week}"] = f"{TITLE}\nKeadaan mingguan\n{state}"
        if now - max(last, started) > 12 * HOUR_MS and 8 <= local.hour < 22:
            found[f"warning:{local.date()}"] = f"{TITLE}\n⚠️ Belum ada berita terbaca selama 12 jam.\n{state}"
        for path in sorted(folder.glob("putusan-*.json")):
            look = json.loads(path.read_text(encoding="utf-8"))
            word = {"lulus": "LULUS (hanya untuk uji virtual)", "gagal": "TIDAK LULUS"}.get(
                look["verdict"], "BELUM CUKUP BUKTI, data terus dikumpulkan"
            )
            number = path.stem.removeprefix("putusan-")
            found[f"look:{number}"] = (
                f"{TITLE}\nEvaluasi terjadwal, {number} blok independen: <b>{word}</b>\n"
                f"Laporan: {folder / f'laporan-{number}-blok.md'}"
            )
        return found

    async def send(self, folder: Path) -> None:
        for key, text in self.due(folder).items():
            if self._db.execute("SELECT 1 FROM sent WHERE key = ?", (key,)).fetchone():
                continue
            await self._client.send_message(self._chat, text)
            self._db.execute("INSERT OR IGNORE INTO sent VALUES (?, ?)", (key, _ms(self._now)))


def backup(db: sqlite3.Connection, folder: Path, now: Now) -> None:
    """One compressed copy a day, the last seven kept."""
    target = folder / "backup" / f"observer-{datetime.fromtimestamp(now(), WIB).date()}.sqlite3.gz"
    if target.exists():
        return
    target.parent.mkdir(exist_ok=True)
    plain = target.with_suffix(".tmp")
    with closing(sqlite3.connect(plain)) as copy:
        db.backup(copy)
    packed = target.with_suffix(".part")
    packed.write_bytes(gzip.compress(plain.read_bytes()))
    packed.replace(target)
    plain.unlink()
    for old in sorted(target.parent.glob("observer-*.sqlite3.gz"))[:-7]:
        old.unlink()


async def _evaluate(folder: Path) -> None:
    """The evaluation runs as its own low-priority process: a mistake in it cannot stop the collection."""
    process = await asyncio.create_subprocess_exec(
        *("nice", "-n", "15", sys.executable, "-m", "app.observer.evaluate", "--folder", str(folder))
    )
    if code := await process.wait():
        print(f"evaluasi gagal ({code}), dicoba lagi nanti", file=sys.stderr, flush=True)


def write_dashboard(folder: Path, db: sqlite3.Connection, now_ms: int) -> None:
    """``web/index.html``, replaced in one step so a reader never sees half a page."""
    results = folder / "results.json"
    data = json.loads(results.read_text(encoding="utf-8")) if results.exists() else None
    history = folder / "history.sqlite3"
    web = folder / "web"
    web.mkdir(exist_ok=True)
    if history.exists():
        with closing(read_only(history)) as old:
            page = render(db, old, data, health(db, now_ms), now_ms)
    else:
        page = render(db, None, data, health(db, now_ms), now_ms)
    part = web / "index.part"
    part.write_text(page, encoding="utf-8")
    part.replace(web / "index.html")


async def run(db_path: Path) -> None:
    secrets = _secrets(ENV_FILE)
    if not secrets.get("GEMINI_API_KEY"):
        raise ConfigError("GEMINI_API_KEY kosong di .env")
    telegram = load_settings(
        TelegramSettings,
        bot_token=secrets.get("TELEGRAM_BOT_TOKEN", ""),
        chat_id=secrets.get("TELEGRAM_CHAT_ID", ""),
    )
    timeout = httpx.Timeout(25)
    async with httpx.AsyncClient(timeout=timeout) as http:
        gemini = GeminiClient(
            http,
            api_key=SecretStr(secrets["GEMINI_API_KEY"]),
            model=analysis.MODEL,
            timeout_s=60,
            max_output_tokens=8192,
        )
        client = TelegramClient(http, telegram.bot_token.get_secret_value(), api_base=telegram.api_base)
        with closing(open_db(db_path)) as db:
            observer = Observer(db, http, gemini, load_aliases(ALIASES))
            messages = Messages(db, client, telegram.require_chat_id(), time.time)
            evaluation: asyncio.Task[None] | None = None
            evaluated = 0
            while True:
                new = await observer.collect()
                read = await observer.read()
                await observer.snapshot()
                print(f"berita baru {new}, dibaca {read}", flush=True)
                backup(db, db_path.parent, time.time)
                now = _ms(time.time)
                if now - evaluated >= EVALUATE_EVERY_MS and (evaluation is None or evaluation.done()):
                    evaluated = now
                    evaluation = asyncio.create_task(_evaluate(db_path.parent))
                write_dashboard(db_path.parent, db, now)
                try:
                    await messages.send(db_path.parent)
                except (TransientError, TelegramPermanentError) as exc:
                    print(f"Telegram: {exc}", file=sys.stderr, flush=True)
                await asyncio.sleep(CYCLE_S - time.time() % CYCLE_S)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.observer.service", description=__doc__)
    parser.add_argument("command", choices=("run", "status", "amend"))
    parser.add_argument("--db", type=Path, default=STATE_DIR / DB_NAME)
    parser.add_argument("--note", help="amend: what changed in the collection, for the report")
    args = parser.parse_args(argv)
    os.umask(0o077)
    if args.command == "run":
        try:
            asyncio.run(run(args.db))
        except (ConfigError, ProtocolError, OSError) as exc:
            print(f"tidak bisa mulai: {exc}", file=sys.stderr)
            return 1
    elif args.command == "status":
        with closing(read_only(args.db)) as db:
            print("\n".join(["Pengamat LLM (tanpa transaksi)", *health(db, _ms(time.time))]))
            for source, count in db.execute("SELECT source, count(*) FROM items GROUP BY 1 ORDER BY 2 DESC"):
                print(f"  {source}: {count}")
            print(json.dumps(dict(db.execute("SELECT status, count(*) FROM calls GROUP BY 1").fetchall())))
    else:
        if not args.note:
            parser.error("--note is required")
        with closing(open_db(args.db)) as db:
            db.execute("INSERT INTO amendments VALUES (?, ?)", (_ms(time.time), args.note))
    return 0


if __name__ == "__main__":
    sys.exit(main())

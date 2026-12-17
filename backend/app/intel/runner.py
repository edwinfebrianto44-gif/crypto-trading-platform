"""Intel runtime (S6, M9): polls the news sources of ``feeds.yaml``, stores classified, clustered, verified
items, the daily Fear & Greed value, price reactions, and deletes items past the retention.

Loops, by priority: ``intel_feeds`` (RSS, HTML list and GDELT sources due by ``poll_interval_s``; GDELT
requests share one ``GdeltPacer``), ``intel_llm`` (M9, only with ``INTEL_LLM_ENABLED`` and a Gemini key),
``intel_fng`` (daily after 00:10 UTC, hourly retries), ``intel_reactions`` (every 10 minutes),
``intel_cleanup`` (daily) and, only with ``INTEL_JETSTREAM_ENABLED``, ``intel_jetstream`` (imported when
first needed). Items whose known publication date is more than ``MAX_ITEM_AGE`` before first sight are not
stored, so a first poll does not file the weeks-old releases a feed or list still shows.

M9 routing (``app.intel.publish``): with a ``publisher``, every cluster that got a member, a new
verification or LLM labels is routed after its transaction; P0 ``news_critical`` and P2 ``news_important``
are requested from the orchestrator (shadow unless ``NOTIFY_PUSH_KINDS`` lists them), at most once per
cluster and rank. ``news_items.notification_id`` is linked once the notifier has stored the request.
Without a publisher (CLI) nothing is published. LLM labels (``intel_llm``): relevant items the rules left
NEUTRAL (``needs_llm``) go to ``classify_batch`` within the budget; every call is a ``llm_calls`` row and a
verdict is merged with ``merge_labels`` (``assessed_by='rules+llm'``). Without the LLM, or when it fails,
items keep their rule labels.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import itertools
import re
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any, Protocol

import httpx
import structlog
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.core.resilience.rate_limiter import InMemoryBucketStore, RedisBucketStore
from app.intel import feeds as feedlib
from app.intel import publish
from app.intel.bi_html import parse_bi_press_list
from app.intel.classify import RULES_VERSION, Assessment, assess
from app.intel.fear_greed import parse_fng
from app.intel.gdelt import MAX_GDELT_ITEMS, GdeltPacer, parse_gdelt
from app.intel.normalize import (
    canonical_url,
    clean_text,
    clean_title,
    parse_published,
    title_key,
    title_tokens,
)
from app.intel.ojk_html import parse_ojk_press_list
from app.intel.reaction import price_reaction, reaction_assets, reaction_t0
from app.intel.route import LEVEL_RANK
from app.llm.budget import budget_from_settings
from app.llm.gemini import client_from_settings
from app.llm.news_batch import classify_batch, merge_labels, needs_llm
from app.notifier.health import SOURCE_HEARTBEAT_PREFIX
from app.notifier.messages import Priority, request_notification
from app.paper import store as paper_store
from app.repositories import intel as repo
from app.repositories import llm as llm_repo
from app.repositories.market import active_markets, dt_to_ms

if TYPE_CHECKING:
    from decimal import Decimal
    from types import ModuleType

    from redis.asyncio import Redis
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.bus import StreamPublisher
    from app.core.clock import Clock
    from app.core.config import IntelSettings, LlmSettings
    from app.intel.config import IntelConfig
    from app.intel.feeds import RawItem
    from app.llm.budget import LlmBudget
    from app.llm.gemini import GeminiClient
    from app.llm.schemas import LlmCallRecord

log = structlog.get_logger(__name__)

FEEDS_LOOP = "intel_feeds"
LLM_LOOP = "intel_llm"
FNG_LOOP = "intel_fng"
REACTIONS_LOOP = "intel_reactions"
CLEANUP_LOOP = "intel_cleanup"
JETSTREAM_LOOP = "intel_jetstream"
FEEDS_SOURCE_KEY = f"{SOURCE_HEARTBEAT_PREFIX}news.feeds"

FEEDS_TICK_S = 30.0  # how often due sources are looked for
BEAT_STEP_S = 30.0  # waits beat the watchdog this often
REACTIONS_INTERVAL_S = 600.0
CLEANUP_INTERVAL_S = 86_400.0
FNG_AFTER = time(0, 10)  # UTC; the value of day D is stamped D 00:00 UTC
FNG_RETRY_S = 3600.0
RESTART_DELAY_S = 60.0  # after a loop failed
FETCH_CONCURRENCY = 4
MAX_ITEMS_PER_FETCH = 50  # RSS and HTML lists; a GDELT query's own maxrecords bounds its answer
MAX_ITEM_AGE = timedelta(days=2)  # by the known publication date, at first sight
SUMMARY_STORE_CHARS = 500  # summaries are stored for relevant items only
REACTION_EXCHANGE = "binance"
REACTION_QUOTE = "USDT"
REACTION_LAST_CHANCE = timedelta(hours=5, minutes=45)  # store partial data before the item leaves the window
LLM_INTERVAL_S = 120.0
LLM_LOOKBACK = timedelta(hours=6)  # items first seen earlier are not sent any more
LLM_MAX_BATCHES = 4  # per pass; the budget allows 10 requests per minute
# Statuses after which the rest of a pass would fail the same way (as in news_batch.classify_items).
LLM_STOP_STATUSES = frozenset(
    {"budget_exhausted", "rate_limited", "server_error", "timeout", "permanent_error"}
)
LINK_LOOKBACK = timedelta(hours=24)  # items whose notification_id is still linked
LOOP_SILENCE_S: dict[str, float] = {
    FEEDS_LOOP: 900.0,
    LLM_LOOP: 900.0,
    FNG_LOOP: 900.0,
    REACTIONS_LOOP: 1800.0,
    CLEANUP_LOOP: 1800.0,
    JETSTREAM_LOOP: 900.0,
}

STREAM_MODULE = "app.intel.stream"  # run_jetstream(...)
_LIST_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")  # published_raw of the BI/OJK lists: a date without time


class HtmlParser(Protocol):
    def __call__(
        self, html_text: str, *, base_url: str, source_code: str, max_items: int
    ) -> list[RawItem]: ...


# news_sources.parser -> list page parser (schemas.feeds.HTML_PARSERS names the same parsers).
HTML_PARSERS: dict[str, HtmlParser] = {"bi_html": parse_bi_press_list, "ojk_html": parse_ojk_press_list}

FocusProvider = Callable[["AsyncSession"], Awaitable[frozenset[str]]]
PositionsProvider = Callable[["AsyncSession"], Awaitable[Mapping[str, "Decimal | None"]]]
Beat = Callable[[str], None]


@dataclass(frozen=True, slots=True)
class _View:
    """What the user holds, read once per round: ``focus`` for the classifier (paper run and open positions),
    ``held`` (open positions of ``utama`` -> cost basis) for touching the user."""

    focus: frozenset[str] = frozenset()
    held: Mapping[str, Decimal | None] = field(default_factory=dict)

    @property
    def open_assets(self) -> Collection[str]:
        return self.held.keys()


def known_publication(raw: RawItem) -> datetime | None:
    """The item's publication time as far as it is known: the parsed date-time, or for a date-only value (BI
    and OJK lists, dated in WIB) the end of that day in UTC, which is never before the real time."""
    published = parse_published(raw.published_raw)
    if published is not None or raw.published_raw is None:
        return published
    text = raw.published_raw.strip()
    if not _LIST_DATE_RE.fullmatch(text):
        return None
    try:
        day = date.fromisoformat(text)
    except ValueError:
        return None
    return datetime.combine(day, time(0), tzinfo=UTC) + timedelta(days=1)


def too_old(raw: RawItem, first_seen_at: datetime) -> bool:
    """True when the known publication date is more than ``MAX_ITEM_AGE`` before first sight."""
    published = known_publication(raw)
    return published is not None and first_seen_at - published > MAX_ITEM_AGE


async def paper_run_assets(session: AsyncSession) -> frozenset[str]:
    """Focus assets in S6: the assets of the active paper run (M9 adds open positions of portfolio utama)."""
    run = await paper_store.active_run(session)
    return frozenset(run.assets or ()) if run is not None else frozenset()


class _UnavailableError(Exception):
    """The module behind a source kind or parser is not installed; the source is skipped."""


@dataclass(frozen=True, slots=True)
class _Outcome:
    source: repo.SourceRow
    at: datetime
    ok: bool
    status: str
    items: tuple[RawItem, ...] = ()
    etag: str | None = None
    last_modified: str | None = None
    skipped: bool = False


@dataclass(frozen=True, slots=True)
class PollSummary:
    polled: int
    succeeded: int
    failed: int
    skipped: int
    inserted: int


class IntelRunner:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        redis: Redis | None,
        clock: Clock,
        settings: IntelSettings,
        *,
        config: IntelConfig,
        http: httpx.AsyncClient,
        beat: Beat | None = None,
        focus_assets: FocusProvider = paper_run_assets,
        positions: PositionsProvider = repo.open_positions,
        publisher: StreamPublisher | None = None,
        llm_settings: LlmSettings | None = None,
        llm: GeminiClient | None = None,
        budget: LlmBudget | None = None,
    ) -> None:
        """``publisher``: None stores only (CLI). ``llm_settings``: the Gemini client (unless ``llm`` is
        given) and the budget (unless ``budget`` is given; per-minute bucket in Redis, shared with the bot)
        are built from it; the LLM runs only with ``INTEL_LLM_ENABLED`` and a key."""
        self._sessions = sessions
        self._redis = redis
        self._clock = clock
        self._settings = settings
        self._config = config
        self._http = http
        self._beat_fn = beat
        self._focus_assets = focus_assets
        self._positions = positions
        self._publisher = publisher
        self._modules: dict[str, ModuleType] = {}
        self._missing: set[str] = set()
        # One pacer for every GDELT query: GDELT answers 429 to requests closer than ~5 s.
        self._gdelt_pacer = GdeltPacer(min_gap_s=settings.gdelt_min_gap_s, clock=clock)
        self._llm_settings = llm_settings
        self._llm: GeminiClient | None = None
        self._budget: LlmBudget | None = None
        if settings.llm_enabled and llm_settings is not None:
            self._llm = llm if llm is not None else client_from_settings(http, llm_settings, clock=clock)
            if self._llm is not None:
                store = RedisBucketStore(redis) if redis is not None else InMemoryBucketStore()
                self._budget = budget or budget_from_settings(
                    llm_settings, store=store, count_today=self._llm_count_today, clock=clock
                )
        self._known_assets = frozenset(config.aliases.assets)
        self._last_call: tuple[int, str] | None = None  # (llm_calls.id, status) of the last recorded call
        self._published: dict[int, int] = {}  # cluster -> highest level_rank published by this process
        self._dirty: set[int] = set()  # clusters to route (again: a publish failed)

    @property
    def llm_active(self) -> bool:
        return self._llm is not None and self._budget is not None and self._llm_settings is not None

    # ----------------------------------------------------------------- loops

    def loops(self) -> dict[str, float]:
        """Loop name -> watchdog max silence (s), for the loops ``run`` starts."""
        names = [FEEDS_LOOP]
        if self.llm_active:
            names.append(LLM_LOOP)
        if self._settings.fng_enabled:
            names.append(FNG_LOOP)
        names += [REACTIONS_LOOP, CLEANUP_LOOP]
        if self._jetstream_entry() is not None:
            names.append(JETSTREAM_LOOP)
        return {name: LOOP_SILENCE_S[name] for name in names}

    async def sync_sources(self) -> int:
        async with self._sessions() as session, session.begin():
            return await repo.sync_sources(
                session,
                self._config.feeds,
                gdelt_enabled=self._settings.gdelt_enabled,
                gdelt_interval_s=self._settings.gdelt_interval_s,
            )

    async def run(self, stop: asyncio.Event) -> None:
        enabled = await self.sync_sources()
        bodies: dict[str, Callable[[asyncio.Event], Awaitable[None]]] = {
            FEEDS_LOOP: self._feeds_loop,
            LLM_LOOP: self._llm_loop,
            FNG_LOOP: self._fng_loop,
            REACTIONS_LOOP: self._reactions_loop,
            CLEANUP_LOOP: self._cleanup_loop,
            JETSTREAM_LOOP: self._jetstream_loop,
        }
        names = list(self.loops())
        log.info("intel runner started", enabled_sources=enabled, loops=names)
        tasks = [asyncio.create_task(self._supervise(name, bodies[name], stop), name=name) for name in names]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _supervise(
        self, name: str, body: Callable[[asyncio.Event], Awaitable[None]], stop: asyncio.Event
    ) -> None:
        """Run one loop until ``stop``; a failure is logged and the loop restarts after a delay."""
        while not stop.is_set():
            try:
                await body(stop)
            except Exception:
                log.exception("intel loop failed; restarting", loop=name, delay_s=RESTART_DELAY_S)
            else:
                if stop.is_set():
                    return
                log.warning("intel loop ended; restarting", loop=name, delay_s=RESTART_DELAY_S)
            await self._wait(name, stop, RESTART_DELAY_S)

    def _beat(self, name: str) -> None:
        if self._beat_fn is not None:
            self._beat_fn(name)

    async def _wait(self, name: str, stop: asyncio.Event, seconds: float) -> None:
        remaining = seconds
        while remaining > 0 and not stop.is_set():
            step = min(remaining, BEAT_STEP_S)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=step)
            self._beat(name)
            remaining -= step

    async def _feeds_loop(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            self._beat(FEEDS_LOOP)
            await self.poll_once()
            self._beat(FEEDS_LOOP)
            await self._wait(FEEDS_LOOP, stop, FEEDS_TICK_S)

    async def _llm_loop(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            self._beat(LLM_LOOP)
            await self.llm_once()
            await self._wait(LLM_LOOP, stop, LLM_INTERVAL_S)

    async def _fng_loop(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            self._beat(FNG_LOOP)
            done = await self.fng_once()
            await self._wait(FNG_LOOP, stop, self._fng_delay(done))

    async def _reactions_loop(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            self._beat(REACTIONS_LOOP)
            await self.reactions_once()
            await self._wait(REACTIONS_LOOP, stop, REACTIONS_INTERVAL_S)

    async def _cleanup_loop(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            self._beat(CLEANUP_LOOP)
            await self.cleanup_once()
            await self._wait(CLEANUP_LOOP, stop, CLEANUP_INTERVAL_S)

    async def _jetstream_loop(self, stop: asyncio.Event) -> None:
        entry = self._jetstream_entry()
        if entry is None or self._redis is None:
            raise RuntimeError("Jetstream is not available")
        await entry(
            sessions=self._sessions,
            redis=self._redis,
            clock=self._clock,
            settings=self._settings,
            assets=tuple(sorted(self._config.aliases.assets)),
            aliases=self._config.aliases,
            beat=lambda: self._beat(JETSTREAM_LOOP),
            stop=stop,
        )

    def _jetstream_entry(self) -> Callable[..., Awaitable[None]] | None:
        if not self._settings.jetstream_enabled:
            return None
        module = self._optional(STREAM_MODULE)
        entry: Callable[..., Awaitable[None]] | None = (
            getattr(module, "run_jetstream", None) if module else None
        )
        return entry

    def _optional(self, name: str) -> ModuleType | None:
        """Import a module of another package once; None (logged once) while it is missing."""
        if name in self._modules:
            return self._modules[name]
        if name in self._missing:
            return None
        try:
            module = importlib.import_module(name)
        except ImportError as exc:
            self._missing.add(name)
            log.warning("intel module not available; its sources are skipped", module=name, error=str(exc))
            return None
        self._modules[name] = module
        return module

    # ----------------------------------------------------------------- feeds

    async def poll_once(self, *, code: str | None = None, force: bool = False) -> PollSummary:
        """Fetch the enabled sources that are due (``force``: all, or only ``code``) and store new items. The
        source heartbeat ``src:news.feeds`` is written after a round with at least one success."""
        now = self._clock.now()
        async with self._sessions() as session:
            sources = await repo.enabled_sources(session, code=code)
        due = [source for source in sources if force or source.due(now)]
        if not due:
            await self.route_pending()
            return PollSummary(0, 0, 0, 0, 0)
        view = await self._view()
        semaphore = asyncio.Semaphore(FETCH_CONCURRENCY)

        async def guarded(source: repo.SourceRow) -> _Outcome:
            async with semaphore:
                return await self._fetch(source)

        outcomes = await asyncio.gather(*(guarded(source) for source in due))
        succeeded = failed = skipped = inserted = 0
        for outcome in outcomes:
            if outcome.skipped:
                skipped += 1
                continue
            self._beat(FEEDS_LOOP)
            stored = await self._store(outcome, view)
            if outcome.ok and stored is not None:
                succeeded += 1
                inserted += stored
            else:
                failed += 1
        if succeeded:
            await self._source_heartbeat()
        await self.route_pending(view)
        summary = PollSummary(len(due), succeeded, failed, skipped, inserted)
        log.info("news poll round", **asdict(summary))
        return summary

    async def _view(self) -> _View:
        try:
            async with self._sessions() as session:
                focus = await self._focus_assets(session)
                held = dict(await self._positions(session))
        except SQLAlchemyError as exc:
            log.warning("focus assets unavailable; classifying without them", error=str(exc))
            return _View()
        return _View(focus=focus | frozenset(held), held=held)

    async def _source_heartbeat(self) -> None:
        if self._redis is None:
            return
        with contextlib.suppress(RedisError, OSError):
            await self._redis.hset(FEEDS_SOURCE_KEY, mapping={"ts": f"{self._clock.time():.3f}"})

    async def _fetch(self, source: repo.SourceRow) -> _Outcome:
        if source.kind == "gdelt":
            await self._gdelt_pacer.wait()
        at = self._clock.now()
        try:
            if source.kind == "rss":
                return await self._fetch_rss(source, at)
            if source.kind == "html":
                return await self._fetch_html(source, at)
            if source.kind == "gdelt":
                return await self._fetch_gdelt(source, at)
            return _Outcome(source, at, ok=False, status=f"unknown_kind:{source.kind}")
        except _UnavailableError:
            return _Outcome(source, at, ok=False, status="skipped", skipped=True)
        except feedlib.FeedError as exc:
            return _Outcome(source, at, ok=False, status=f"rejected:{exc.reason}")
        except httpx.HTTPError as exc:
            return _Outcome(source, at, ok=False, status=f"error:{type(exc).__name__}")
        except Exception as exc:  # a parser of another package failed on this body
            log.warning("news source parse failed", source=source.code, error=f"{type(exc).__name__}: {exc}")
            return _Outcome(source, at, ok=False, status=f"error:{type(exc).__name__}")

    async def _get(
        self, source: repo.SourceRow, at: datetime, url: str
    ) -> tuple[_Outcome | None, feedlib.FetchResult]:
        """Conditional GET; an outcome for 304 and HTTP errors, else None and the 2xx result."""
        result = await feedlib.fetch(
            self._http,
            url,
            etag=source.etag,
            last_modified=source.last_modified,
            max_bytes=self._settings.max_feed_bytes,
            user_agent=self._settings.user_agent,
        )
        if result.status == httpx.codes.NOT_MODIFIED:
            outcome = _Outcome(
                source, at, ok=True, status="304", etag=result.etag, last_modified=result.last_modified
            )
            return outcome, result
        if result.body is None:
            return _Outcome(source, at, ok=False, status=f"http:{result.status}"), result
        return None, result

    def _ok(
        self, source: repo.SourceRow, at: datetime, result: feedlib.FetchResult, items: list[Any]
    ) -> _Outcome:
        return _Outcome(
            source,
            at,
            ok=True,
            status=str(result.status),
            items=tuple(items),
            etag=result.etag,
            last_modified=result.last_modified,
        )

    async def _fetch_rss(self, source: repo.SourceRow, at: datetime) -> _Outcome:
        early, result = await self._get(source, at, source.url)
        if early is not None or result.body is None:
            return early or _Outcome(source, at, ok=False, status=f"http:{result.status}")
        items = feedlib.parse_feed_xml(
            source.code, result.body, max_items=MAX_ITEMS_PER_FETCH, max_bytes=self._settings.max_feed_bytes
        )
        return self._ok(source, at, result, list(items))

    async def _fetch_html(self, source: repo.SourceRow, at: datetime) -> _Outcome:
        name = source.parser or ""
        parse = HTML_PARSERS.get(name)
        if parse is None:
            if f"parser:{name}" not in self._missing:
                self._missing.add(f"parser:{name}")
                log.warning("html parser not available; its sources are skipped", parser=name)
            raise _UnavailableError(name)
        early, result = await self._get(source, at, source.url)
        if early is not None or result.body is None:
            return early or _Outcome(source, at, ok=False, status=f"http:{result.status}")
        # Both list pages are UTF-8; base_url after redirects resolves the relative links.
        items = parse(
            result.body.decode("utf-8", errors="replace"),
            base_url=result.final_url,
            source_code=source.code,
            max_items=MAX_ITEMS_PER_FETCH,
        )
        return self._ok(source, at, result, items)

    async def _fetch_gdelt(self, source: repo.SourceRow, at: datetime) -> _Outcome:
        """One ArtList query (paced in ``_fetch``). A 200 body that is not an ArtList (``{}`` when nothing
        matched) gives no items and counts as a success."""
        early, result = await self._get(source, at, source.url)
        if early is not None or result.body is None:
            return early or _Outcome(source, at, ok=False, status=f"http:{result.status}")
        items = parse_gdelt(result.body, source_code=source.code, max_items=MAX_GDELT_ITEMS)
        return self._ok(source, at, result, items)

    async def _store(self, outcome: _Outcome, view: _View) -> int | None:
        """Store the fetch state and new items in one transaction; None when fetching or storing failed. The
        clusters it changed are routed after the round."""
        source = outcome.source
        if outcome.ok:
            try:
                clusters: set[int] = set()
                async with self._sessions() as session, session.begin():
                    inserted = await self._ingest(session, outcome, view, clusters)
                    await repo.record_success(
                        session,
                        source.id,
                        at=outcome.at,
                        status=outcome.status,
                        etag=outcome.etag,
                        last_modified=outcome.last_modified,
                    )
                self._dirty |= clusters
                return inserted
            except SQLAlchemyError as exc:
                log.exception("news items not stored", source=source.code)
                status = f"error:store:{type(exc).__name__}"
        else:
            status = outcome.status
        async with self._sessions() as session, session.begin():
            failures = await repo.record_failure(session, source.id, at=outcome.at, status=status)
        log.warning("news source failed", source=source.code, status=status, consecutive_failures=failures)
        return None

    async def _ingest(self, session: AsyncSession, outcome: _Outcome, view: _View, clusters: set[int]) -> int:
        fresh: dict[str, RawItem] = {}
        old = 0
        for raw in outcome.items:
            if too_old(raw, outcome.at):
                old += 1
                continue
            try:
                fresh.setdefault(canonical_url(raw.url), raw)
            except ValueError:
                continue
        if old:
            log.debug("old news items not stored", source=outcome.source.code, items=old)
        known = await repo.known_urls(session, list(fresh))
        inserted = 0
        for canonical, raw in fresh.items():
            if canonical not in known and await self._insert(
                session, outcome, raw, canonical, view, clusters
            ):
                inserted += 1
        return inserted

    async def _insert(
        self,
        session: AsyncSession,
        outcome: _Outcome,
        raw: RawItem,
        canonical: str,
        view: _View,
        clusters: set[int],
    ) -> bool:
        source = outcome.source
        title = clean_title(raw.title)
        if not title:
            return False
        official = source.tier == "official"
        first = "official" if official else "unverified"
        assessment = self._assess(title, raw.summary, source.lang, source.tier, first, view.focus)
        summary = clean_text(raw.summary, limit=SUMMARY_STORE_CHARS) if assessment.relevant else ""
        item_id = await repo.insert_item(
            session,
            repo.NewItem(
                source_id=source.id,
                url=raw.url,
                url_canonical=canonical,
                title=title,
                summary=summary or None,
                published_at=parse_published(raw.published_raw),
                first_seen_at=outcome.at,
                lang=source.lang,
                categories=assessment.categories,
                assets=assessment.assets,
                exchanges=assessment.exchanges,
                sentiment=assessment.sentiment,
                impact=assessment.impact,
                relevant=assessment.relevant,
                confidence=assessment.confidence,
                verification=first,
                title_key=title_key(title),
                official=official,
                priority=self._priority(
                    assessment.impact,
                    first,
                    assessment.relevant,
                    assessment.assets,
                    assessment.exchanges,
                    (),
                    view,
                ),
                rules_version=RULES_VERSION,
            ),
        )
        if item_id is None:
            return False
        cluster_id = await repo.assign_cluster(
            session, item_id, tokens=title_tokens(title), first_seen_at=outcome.at
        )
        # clock.now(), not the fetch time: members fetched later in this round are already stored.
        state = await repo.refresh_cluster(session, cluster_id, now=self._clock.now())
        for member in state.members:
            if member.relevant and member.verification != state.verification:
                await self._reassess(session, member, state.verification, view)
        if assessment.relevant or any(member.relevant for member in state.members):
            clusters.add(cluster_id)
        return True

    async def _reassess(
        self, session: AsyncSession, member: repo.MemberRow, verification: str, view: _View
    ) -> None:
        """New rule labels after the cluster's verification changed. Gemini's labels of an item the rules
        still leave NEUTRAL stay; when the rules find a class of their own, their labels win."""
        again = self._assess(
            member.title, member.summary or "", member.lang, member.tier, verification, view.focus
        )
        impact, sentiment, assessed_by = again.impact, again.sentiment, None
        if member.assessed_by != "rules":
            if again.impact == "NEUTRAL":
                impact, sentiment = member.impact, member.sentiment
            else:
                assessed_by = "rules"
        assets = tuple(dict.fromkeys((*again.assets, *member.assets)))
        # Assets Gemini added stay excluded for a VERY_* impact (route_item), so they never make it P0.
        priority = self._priority(
            impact, verification, True, assets, member.exchanges, member.llm_assets, view
        )
        await repo.update_assessment(
            session,
            member.id,
            sentiment=sentiment,
            impact=impact,
            confidence=again.confidence,
            priority=priority,
            assessed_by=assessed_by,
        )

    def _assess(
        self, title: str, summary: str, lang: str, tier: str, verification: str, focus: frozenset[str]
    ) -> Assessment:
        return assess(
            title,
            summary,
            lang=lang,
            aliases=self._config.aliases,
            focus_assets=focus,
            verification=verification,
            tier=tier,
        )

    def _priority(
        self,
        impact: str,
        verification: str,
        relevant: bool,
        assets: Collection[str],
        exchanges: Collection[str],
        llm_assets: Collection[str],
        view: _View,
    ) -> str | None:
        """The item's route (``publish.route_item``); irrelevant items get none."""
        if not relevant:
            return None
        route = publish.route_item(
            impact=impact,
            verification=verification,
            relevant=True,
            assets=assets,
            exchanges=exchanges,
            llm_assets=llm_assets,
            open_assets=view.open_assets,
            user_exchanges=self._settings.user_exchange_set,
        )
        return route.priority.value

    # -------------------------------------------------------------- routing (M9)

    async def route_pending(self, view: _View | None = None) -> int:
        """Route the clusters changed since the last call and link stored notifications; returns requests
        published. Without a publisher the changed clusters are only forgotten."""
        clusters, self._dirty = self._dirty, set()
        if self._publisher is None:
            return 0
        if clusters and view is None:
            view = await self._view()
        published = 0
        for cluster_id in sorted(clusters):
            try:
                published += await self._route_cluster(self._publisher, cluster_id, view or _View())
            except (RedisError, OSError, SQLAlchemyError) as exc:
                self._dirty.add(cluster_id)  # retried with the next round
                log.warning("news cluster not routed", cluster_id=cluster_id, error=type(exc).__name__)
        with contextlib.suppress(SQLAlchemyError):
            await self.link_notifications()
        return published

    async def _route_cluster(self, publisher: StreamPublisher, cluster_id: int, view: _View) -> int:
        async with self._sessions() as session:
            members = await repo.cluster_members(session, cluster_id)
            stored = await repo.notifications_by_event(
                session, [publish.event_id(cluster_id, p) for p in (Priority.P0, Priority.P2)]
            )
        ranks = [
            LEVEL_RANK[p] for p in (Priority.P0, Priority.P2) if publish.event_id(cluster_id, p) in stored
        ]
        done = max([self._published.get(cluster_id, 0), *ranks])
        plan = publish.plan(
            members,
            now=self._clock.now(),
            positions=view.held,
            user_exchanges=self._settings.user_exchange_set,
            published_rank=done,
        )
        if plan is None:
            return 0
        await request_notification(
            publisher,
            self._clock,
            producer=publish.PRODUCER,
            request=plan.request,
            event_id=plan.event_id,
        )
        self._published[cluster_id] = plan.route.level_rank
        log.info(
            "news routed",
            cluster_id=cluster_id,
            item_id=plan.item_id,
            kind=plan.request.kind.value,
            priority=plan.route.priority.value,
        )
        return 1

    async def link_notifications(self) -> int:
        """Store ``notification_id`` on P0/P2 items once the notifier has stored their cluster's request."""
        since = self._clock.now() - LINK_LOOKBACK
        async with self._sessions() as session, session.begin():
            rows = await repo.routed_items(session, since=since)
            wanted = {row[0]: publish.event_id(row[1], Priority(row[2])) for row in rows}
            stored = await repo.notifications_by_event(session, set(wanted.values()))
            linked = 0
            for item_id, cluster_id, priority, current in rows:
                notification = stored.get(publish.event_id(cluster_id, Priority(priority)))
                if notification is not None and notification != current:
                    await repo.set_notification(session, item_id, notification)
                    linked += 1
        return linked

    # ------------------------------------------------------------ LLM labels (M9)

    async def _llm_count_today(self) -> int:
        async with self._sessions() as session:
            return await llm_repo.count_today(session, now=self._clock.now())

    async def _record_llm(self, record: LlmCallRecord) -> None:
        async with self._sessions() as session, session.begin():
            call_id = await llm_repo.insert_call(session, record)
        self._last_call = (call_id, record.status)

    async def llm_once(self) -> int:
        """Label relevant items without an LLM verdict (``needs_llm``, first seen within ``LLM_LOOKBACK``) in
        batches of ``GEMINI_BATCH_SIZE``, at most ``LLM_MAX_BATCHES`` per pass; returns items updated. A pass
        stops at a budget, quota, server, timeout or permanent error."""
        client, budget, llm_settings = self._llm, self._budget, self._llm_settings
        if client is None or budget is None or llm_settings is None:
            return 0
        size = llm_settings.batch_size
        async with self._sessions() as session:
            found = await repo.llm_candidates(
                session, since=self._clock.now() - LLM_LOOKBACK, limit=size * LLM_MAX_BATCHES
            )
        todo = [
            c
            for c in found
            if needs_llm(relevant=True, impact=c.impact, confidence=c.confidence, sentiment=c.sentiment)
        ]
        if not todo:
            return 0
        view = await self._view()
        updated = 0
        for batch in itertools.batched(todo, size):
            self._beat(LLM_LOOP)
            self._last_call = None
            verdicts = await classify_batch(
                client,
                budget,
                [c.as_mapping() for c in batch],
                record=self._record_llm,
                known_assets=self._known_assets,
            )
            call = self._last_call
            if verdicts and call is not None:
                updated += await self._apply_verdicts(batch, verdicts, call[0], view)
            if call is not None and call[1] in LLM_STOP_STATUSES:
                break
        await self.route_pending(view)
        return updated

    async def _apply_verdicts(
        self,
        batch: tuple[repo.LlmCandidate, ...],
        verdicts: Mapping[int, Any],
        call_id: int,
        view: _View,
    ) -> int:
        updated = 0
        async with self._sessions() as session, session.begin():
            for item in batch:
                verdict = verdicts.get(item.id)
                if verdict is None:
                    continue
                merged = merge_labels(
                    sentiment=item.sentiment,
                    impact=item.impact,
                    assets=item.assets,
                    categories=item.categories,
                    verdict=verdict,
                )
                await repo.apply_llm(
                    session,
                    item.id,
                    sentiment=merged.sentiment,
                    impact=merged.impact,
                    assets=merged.assets,
                    categories=merged.categories,
                    llm_sentiment=verdict.sentiment,
                    llm_assets=verdict.assets_added,
                    llm_call_id=call_id,
                    priority=self._priority(
                        merged.impact,
                        item.verification,
                        True,
                        merged.assets,
                        item.exchanges,
                        verdict.assets_added,
                        view,
                    ),
                )
                if item.cluster_id is not None:
                    self._dirty.add(item.cluster_id)
                updated += 1
        return updated

    # ----------------------------------------------------------- fear & greed

    async def fng_once(self) -> bool:
        """Fetch and store the latest values unless today's (UTC) is stored; True once it is stored."""
        now = self._clock.now().astimezone(UTC)
        async with self._sessions() as session:
            if await repo.has_fear_greed(session, now.date()):
                return True
        if now.time() < FNG_AFTER:
            return False
        return now.date() in await self.fetch_fng(limit=2)

    async def fetch_fng(self, *, limit: int) -> set[date]:
        """Fetch ``limit`` days (0: the whole history) and store them; the days stored, empty on failure."""
        url = str(
            httpx.URL(self._settings.fng_url).copy_merge_params({"limit": str(limit), "format": "json"})
        )
        try:
            result = await feedlib.fetch(
                self._http,
                url,
                etag=None,
                last_modified=None,
                max_bytes=self._settings.max_feed_bytes,
                user_agent=self._settings.user_agent,
            )
            if result.body is None:
                raise ValueError(f"HTTP {result.status}")
            rows = parse_fng(result.body)
        except (httpx.HTTPError, ValueError) as exc:  # FeedError is a ValueError
            log.warning("fear & greed fetch failed", error=f"{type(exc).__name__}: {exc}")
            return set()
        async with self._sessions() as session, session.begin():
            await repo.upsert_fear_greed(session, rows, fetched_at=self._clock.now())
        return {row.day for row in rows}

    def _fng_delay(self, done: bool) -> float:
        now = self._clock.now().astimezone(UTC)
        today_run = datetime.combine(now.date(), FNG_AFTER, tzinfo=UTC)
        if done:
            target = today_run + timedelta(days=1) if now >= today_run else today_run
        elif now < today_run:
            target = today_run
        else:
            return FNG_RETRY_S
        return max(1.0, (target - now).total_seconds())

    # --------------------------------------------------------- price reaction

    async def reactions_once(self) -> int:
        """Price reactions of relevant non-NEUTRAL items first seen 4-6 h ago; returns items stored."""
        now = self._clock.now()
        stored = 0
        async with self._sessions() as session, session.begin():
            candidates = await repo.reaction_candidates(session, now=now)
            if not candidates:
                return 0
            markets = {
                m.asset: m.market_id
                for m in await active_markets(session, REACTION_EXCHANGE)
                if m.exchange_symbol.endswith(REACTION_QUOTE)
            }
            for candidate in candidates:
                self._beat(REACTIONS_LOOP)
                per_asset = await self._reaction(session, candidate, markets)
                complete = bool(per_asset) and all(v["r_p4h"] is not None for v in per_asset.values())
                if complete or now - candidate.first_seen_at >= REACTION_LAST_CHANCE:
                    t0 = reaction_t0(candidate.published_at, candidate.first_seen_at)
                    data = {"t0": t0.isoformat(), "assets": per_asset, "computed_at": now.isoformat()}
                    await repo.store_reaction(session, candidate.id, data)
                    stored += 1
        return stored

    async def _reaction(
        self, session: AsyncSession, candidate: repo.ReactionCandidate, markets: dict[str, int]
    ) -> dict[str, dict[str, Any]]:
        t0 = reaction_t0(candidate.published_at, candidate.first_seen_at)
        result: dict[str, dict[str, Any]] = {}
        for asset in reaction_assets(candidate.assets, markets.keys()):
            market_id = markets.get(asset)
            if market_id is None:  # the BTC fallback without a watched market
                continue
            minutes = await repo.minute_candles(
                session,
                market_id,
                start=t0 - timedelta(hours=24, minutes=20),
                end=t0 + timedelta(hours=4, minutes=1),
            )
            reaction = asdict(price_reaction(asset, minutes, dt_to_ms(t0)))
            reaction.pop("asset")
            result[asset] = reaction
        return result

    # ---------------------------------------------------------------- cleanup

    async def cleanup_once(self) -> int:
        before = self._clock.now() - timedelta(days=self._settings.retention_days)
        async with self._sessions() as session, session.begin():
            deleted = await repo.delete_old_items(session, before=before)
        if deleted:
            log.info("old news items deleted", deleted=deleted, before=before.isoformat())
        return deleted

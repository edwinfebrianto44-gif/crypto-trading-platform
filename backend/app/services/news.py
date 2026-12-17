"""News digest for Telegram: market facts from stored candles, headlines summarised by Gemini.

Gemini only summarises headlines. It no longer picks BELI/JUAL/HOLD: that decision belongs to the signal
rule (app.ta.rules), which is in paper trading and sends nothing yet (docs/SIGNALS.md). Price, 24-hour
change, RSI and trend are computed here from closed candles, and the message states each candle's time.
Without a Gemini key the digest lists the headlines instead of a summary.

The digest is off by default (NEWS_DIGEST_ENABLED): during the paper trading run news belongs in the daily
report (docs/paper-trading/BLUEPRINT.md §11). With INTEL_ENABLED the service also runs the intel runner
(app.intel.runner: news items, Fear & Greed, price reactions). It stores data and requests
``news_critical`` / ``news_important`` through the orchestrator (M9; shadow unless NOTIFY_PUSH_KINDS lists
them); with INTEL_LLM_ENABLED and a GEMINI_API_KEY it also labels items with Gemini. With
INTEL_JETSTREAM_ENABLED the loop ``intel_community`` (M10) labels closed mention buckets and requests
``community_spike`` (P3, never pushed). A failure in that loop is logged and never stops the service.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx
import structlog

from app.core.bus import StreamPublisher
from app.core.lifecycle import Service
from app.market.timeframes import HOUR_MS, Timeframe, last_closed_open_time
from app.notifier.messages import NotificationKind, NotificationRequest, Severity, request_notification
from app.repositories.market import active_markets, ms_to_dt
from app.repositories.signals import recent_bars
from app.ta import indicators

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.config import IntelSettings, LlmSettings, NewsSettings
    from app.core.lifecycle import ServiceContext

log = structlog.get_logger(__name__)

_LOOP = "news_loop"
_SEEN_TTL_S = 7 * 24 * 3600
_SENT_KEY = "news:signal_v4_sent"  # unchanged, so a deploy does not send an extra digest
_TAG_RE = re.compile(r"<[^>]+>")
# Lines in the old one-word-decision format; a summary must not carry them.
_DECISION_RE = re.compile(r"\b(BELI|JUAL|HOLD)\b")
MAX_FEED_BYTES = 2_000_000
MAX_SUMMARY_CHARS = 1_200
EXCHANGE = "binance"
HISTORY_4H = 500

NEWS_FEEDS: tuple[tuple[str, str], ...] = (
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("Cointelegraph", "https://cointelegraph.com/rss"),
    ("Decrypt", "https://decrypt.co/feed"),
)

FNG_URL = "https://api.alternative.me/fng/?limit=1"


@dataclass(frozen=True)
class NewsItem:
    source: str
    title: str
    link: str
    summary: str

    @property
    def dedupe_key(self) -> str:
        raw = (self.link or self.title).strip()
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
        return f"news:seen:{digest}"


def _clean_text(text_val: str, *, limit: int = 300) -> str:
    stripped = _TAG_RE.sub(" ", html.unescape(text_val or ""))
    collapsed = " ".join(stripped.split())
    return collapsed[:limit]


def parse_feed(source: str, xml_text: str, *, limit: int = 5) -> list[NewsItem]:
    """Parse RSS 2.0 or Atom XML into normalized NewsItem entries."""
    # Feeds are untrusted. ElementTree never loads external entities; refusing every entity declaration
    # also rules out entity-expansion attacks.
    if "<!ENTITY" in xml_text:
        log.warning("feed declares XML entities; ignored", source=source)
        return []
    try:
        root = ET.fromstring(xml_text)  # noqa: S314 - no entity declarations, checked above
    except ET.ParseError:
        return []

    items: list[NewsItem] = []
    for el in root.findall(".//item")[:limit]:
        title = _clean_text(el.findtext("title") or "", limit=180)
        link = (el.findtext("link") or "").strip()
        desc = _clean_text(el.findtext("description") or "", limit=280)
        if title:
            items.append(NewsItem(source=source, title=title, link=link, summary=desc))

    if items:
        return items

    ns = {"atom": "http://www.w3.org/2005/Atom"}
    for el in root.findall(".//atom:entry", ns)[:limit]:
        title = _clean_text(el.findtext("atom:title", default="", namespaces=ns), limit=180)
        link_el = el.find("atom:link", ns)
        link = (link_el.attrib.get("href", "") if link_el is not None else "").strip()
        desc = _clean_text(
            el.findtext("atom:summary", default="", namespaces=ns)
            or el.findtext("atom:content", default="", namespaces=ns),
            limit=280,
        )
        if title:
            items.append(NewsItem(source=source, title=title, link=link, summary=desc))
    return items


async def _fetch_feed(http: httpx.AsyncClient, source: str, url: str) -> list[NewsItem]:
    try:
        resp = await http.get(url, follow_redirects=True)
        resp.raise_for_status()
        if len(resp.content) > MAX_FEED_BYTES:
            log.warning("feed too large; ignored", source=source, bytes=len(resp.content))
            return []
        return parse_feed(source, resp.text, limit=5)
    except Exception as exc:
        log.warning("feed fetch failed", source=source, error=str(exc))
        return []


async def _fetch_fear_and_greed(http: httpx.AsyncClient) -> dict[str, Any] | None:
    try:
        resp = await http.get(FNG_URL, follow_redirects=True)
        resp.raise_for_status()
        data = (resp.json().get("data") or [])[0]
        return {"value": int(data["value"]), "classification": str(data.get("value_classification") or "")}
    except Exception as exc:
        log.warning("fear & greed fetch failed", error=str(exc))
        return None


async def market_snapshot(sessions: async_sessionmaker[AsyncSession], now_ms: int) -> list[dict[str, Any]]:
    """Per watched Binance market: last closed 1h close, change over 24 hours, RSI14 and trend on 4h."""
    last_1h = last_closed_open_time(now_ms, Timeframe.H1)
    last_4h = last_closed_open_time(now_ms, Timeframe.H4)
    lines: list[dict[str, Any]] = []
    async with sessions() as session:
        for market in await active_markets(session, EXCHANGE):
            hourly = await recent_bars(session, market.market_id, Timeframe.H1, until_ms=last_1h, limit=25)
            if not hourly:
                continue
            last = hourly[-1]
            day_before = hourly[0] if hourly[0].open_time == last.open_time - 24 * HOUR_MS else None
            four_hour = await recent_bars(
                session, market.market_id, Timeframe.H4, until_ms=last_4h, limit=HISTORY_4H
            )
            closes = [bar.close for bar in four_hour]
            rsi = indicators.rsi(closes)[-1] if closes else None
            fast = indicators.ema(closes, 20)[-1] if closes else None
            slow = indicators.ema(closes, 50)[-1] if closes else None
            lines.append(
                {
                    "asset": market.asset,
                    "price": last.close,
                    "price_at": ms_to_dt(last.open_time + HOUR_MS).isoformat(),
                    "change_24h_pct": (last.close / day_before.close - 1) * 100 if day_before else None,
                    "rsi_4h": rsi,
                    "trend_4h": None if fast is None or slow is None else ("up" if fast > slow else "down"),
                    "indicators_at": (
                        ms_to_dt(four_hour[-1].open_time + Timeframe.H4.duration_ms).isoformat()
                        if four_hour
                        else None
                    ),
                }
            )
    return lines


def summary_prompt(news_items: list[NewsItem]) -> str:
    news_block = "\n".join(f"- [{i.source}] {i.title}" for i in news_items[:8]) or "(tidak ada berita baru)"
    return (
        "Ringkas judul berita kripto di bawah dalam Bahasa Indonesia.\n"
        "- Maksimal 3 poin. Setiap poin satu kalimat pendek (maksimal 20 kata), diawali '• ', dan diakhiri "
        "nama sumbernya dalam kurung, misalnya (CoinDesk).\n"
        "- Tulis isi berita saja. Jangan memberi saran beli, jual, atau tahan, jangan memprediksi harga, "
        "dan jangan menambahkan fakta yang tidak ada di judul.\n\n"
        f"Berita:\n{news_block}"
    )


def clean_summary(text_out: str) -> str:
    """Drop lines that read like a buy/sell decision and cap the length."""
    lines = [line.strip() for line in text_out.splitlines() if line.strip()]
    kept = [line for line in lines if not _DECISION_RE.search(line)]
    return "\n".join(kept)[:MAX_SUMMARY_CHARS]


async def _summarize_with_gemini(
    http: httpx.AsyncClient,
    *,
    api_key: str,
    model: str,
    news_items: list[NewsItem],
) -> str:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    resp = await http.post(
        url,
        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
        json={
            "contents": [{"parts": [{"text": summary_prompt(news_items)}]}],
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": 500},
        },
    )
    resp.raise_for_status()
    payload = resp.json()
    candidates = payload.get("candidates") or []
    parts = (candidates[0].get("content") or {}).get("parts") or [] if candidates else []
    text_out = clean_summary("\n".join(str(p.get("text") or "") for p in parts))
    if not text_out:
        raise RuntimeError("Gemini returned an empty summary")
    return text_out


class NewsService(Service):
    name = "news"

    def __init__(
        self, settings: NewsSettings, intel: IntelSettings | None = None, llm: LlmSettings | None = None
    ) -> None:
        """``llm``: Gemini settings for the intel runner's labels (used only with INTEL_LLM_ENABLED and a
        key); None: no LLM labels."""
        self._settings = settings
        self._intel = intel
        self._llm = llm

    async def run(self, ctx: ServiceContext) -> None:
        intel = self._intel if self._intel is not None and self._intel.enabled else None
        if not self._settings.digest_enabled:
            log.info("news digest is off (NEWS_DIGEST_ENABLED=false); no digest is fetched or sent")
        if intel is None:
            log.info("intel runner is off (INTEL_ENABLED=false)")
        jobs = [self._run_intel(ctx, intel)] if intel is not None else []
        if intel is not None and intel.jetstream_enabled:
            jobs.append(self._run_community(ctx, intel))
        if self._settings.digest_enabled:
            jobs.append(self._run_digest(ctx))
        if not jobs:
            # No loop is registered, so the heartbeat keeps the container healthy while it idles.
            await ctx.stopping.wait()
            return
        await asyncio.gather(*jobs)

    async def _run_intel(self, ctx: ServiceContext, intel: IntelSettings) -> None:
        """The intel runner's loops, each registered with the watchdog; it stores data and sends nothing."""
        from app.intel.config import load_intel_config
        from app.intel.runner import IntelRunner

        config = load_intel_config(intel)
        timeout = httpx.Timeout(intel.request_timeout_s, connect=10.0)
        async with httpx.AsyncClient(timeout=timeout) as http:
            runner = IntelRunner(
                ctx.session_factory,
                ctx.redis,
                ctx.clock,
                intel,
                config=config,
                http=http,
                beat=ctx.watchdog.beat,
                publisher=ctx.publisher,
                llm_settings=self._llm,
            )
            loops = runner.loops()
            for loop, max_silence_s in loops.items():
                ctx.watchdog.register(loop, max_silence_s)
            try:
                await runner.run(ctx.stopping)
            finally:
                for loop in loops:
                    ctx.watchdog.unregister(loop)

    async def _run_community(self, ctx: ServiceContext, intel: IntelSettings) -> None:
        """M10: divergence labels and ``community_spike`` requests (P3, never pushed) for closed buckets."""
        from app.intel.community import COMMUNITY_LOOP, LOOP_SILENCE_S, run_community

        ctx.watchdog.register(COMMUNITY_LOOP, LOOP_SILENCE_S)
        try:
            await run_community(
                ctx.session_factory,
                ctx.publisher,
                ctx.clock,
                intel,
                beat=lambda: ctx.watchdog.beat(COMMUNITY_LOOP),
                stop=ctx.stopping,
                producer=self.name,
            )
        except Exception as exc:
            # run_community retries failed steps itself; anything else ends only this loop.
            log.error("community loop stopped", error=f"{type(exc).__name__}: {exc}"[:300])
        finally:
            ctx.watchdog.unregister(COMMUNITY_LOOP)

    async def _run_digest(self, ctx: ServiceContext) -> None:
        runtime = ctx.settings.runtime
        ctx.watchdog.register(
            _LOOP, max(runtime.watchdog_max_silence_s, self._settings.poll_interval_s + 120)
        )
        publisher = StreamPublisher(ctx.redis)
        timeout = httpx.Timeout(self._settings.request_timeout_s, connect=10.0)
        if self._settings.gemini_api_key is None:
            log.warning("GEMINI_API_KEY is not set: the digest lists headlines without a summary")

        try:
            async with httpx.AsyncClient(
                timeout=timeout,
                headers={"User-Agent": "crypto-intel-bot/1.0 (+https://cnyopanda.my.id)"},
            ) as http:
                while not ctx.stopping.is_set():
                    ctx.watchdog.beat(_LOOP)
                    await self._run_cycle(ctx, http, publisher)
                    ctx.watchdog.beat(_LOOP)
                    await self._sleep_with_heartbeat(
                        ctx, self._settings.poll_interval_s, runtime.heartbeat_interval_s
                    )
        finally:
            ctx.watchdog.unregister(_LOOP)

    async def _sleep_with_heartbeat(self, ctx: ServiceContext, total_s: float, beat_s: float) -> None:
        remaining = total_s
        while remaining > 0 and not ctx.stopping.is_set():
            step = min(remaining, max(5.0, beat_s))
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(ctx.stopping.wait(), timeout=step)
            ctx.watchdog.beat(_LOOP)
            remaining -= step

    async def _run_cycle(
        self, ctx: ServiceContext, http: httpx.AsyncClient, publisher: StreamPublisher
    ) -> None:
        news_batches, fear_greed = await asyncio.gather(
            asyncio.gather(*(_fetch_feed(http, src, url) for src, url in NEWS_FEEDS)),
            _fetch_fear_and_greed(http),
        )
        all_news = [item for batch in news_batches for item in batch]

        new_items: list[NewsItem] = []
        for item in all_news:
            if len(new_items) >= self._settings.max_items:
                break
            already = await ctx.redis.get(item.dedupe_key)
            if not already:
                new_items.append(item)

        if not new_items:
            if await ctx.redis.get(_SENT_KEY):
                log.info("no new crypto news since last poll")
                return
            new_items = all_news[: self._settings.max_items]

        try:
            markets = await market_snapshot(ctx.session_factory, int(ctx.clock.time() * 1000))
        except Exception as exc:
            log.warning("market snapshot failed; digest without market data", error=str(exc))
            markets = []

        summary: str | None = None
        key = self._settings.gemini_api_key
        if key is not None:
            try:
                summary = await _summarize_with_gemini(
                    http,
                    api_key=key.get_secret_value(),
                    model=self._settings.gemini_model,
                    news_items=new_items,
                )
            except Exception as exc:
                log.warning("gemini summarization failed; will retry next cycle", error=str(exc))
                return

        await ctx.redis.setex(_SENT_KEY, 3600, "1")
        for item in new_items:
            await ctx.redis.setex(item.dedupe_key, _SEEN_TTL_S, "1")

        await request_notification(
            publisher,
            ctx.clock,
            producer=self.name,
            request=NotificationRequest(
                kind=NotificationKind.NEWS_DIGEST,
                severity=Severity.INFO,
                data={
                    "count": len(new_items),
                    "markets": markets,
                    "fear_greed": fear_greed,
                    "summary": summary,
                    "headlines": (
                        [] if summary else [{"source": i.source, "title": i.title} for i in new_items[:5]]
                    ),
                },
            ),
        )
        log.info("news digest published", count=len(new_items), summarized=summary is not None)

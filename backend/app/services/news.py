"""LLM-powered crypto market & news signal service: technical indicators + RSS + forum sentiment -> Gemini -> Telegram."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx
import structlog
from sqlalchemy import text

from app.core.bus import StreamPublisher
from app.core.lifecycle import Service
from app.notifier.messages import NotificationKind, NotificationRequest, Severity, request_notification

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from app.core.config import NewsSettings
    from app.core.lifecycle import ServiceContext

log = structlog.get_logger(__name__)

_LOOP = "news_loop"
_SEEN_TTL_S = 7 * 24 * 3600
_TAG_RE = re.compile(r"<[^>]+>")

NEWS_FEEDS: tuple[tuple[str, str], ...] = (
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("Cointelegraph", "https://cointelegraph.com/rss"),
    ("Decrypt", "https://decrypt.co/feed"),
)

FORUM_FEEDS: tuple[tuple[str, str], ...] = (
    ("Reddit/r/CryptoCurrency", "https://www.reddit.com/r/CryptoCurrency/hot/.rss?limit=5"),
    ("Reddit/r/Bitcoin", "https://www.reddit.com/r/Bitcoin/hot/.rss?limit=5"),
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


def compute_ema(values: list[float], period: int) -> float | None:
    """Compute the latest Exponential Moving Average for a chronological series."""
    if len(values) < period or period <= 0:
        return None
    k = 2.0 / (period + 1)
    ema = sum(values[:period]) / period
    for v in values[period:]:
        ema = v * k + ema * (1.0 - k)
    return ema


def compute_rsi(closes: list[float], period: int = 14) -> float | None:
    """Compute Wilder's RSI-14 for a chronological series of closing prices."""
    if len(closes) <= period or period <= 0:
        return None
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(d, 0.0) for d in deltas[:period]]
    losses = [max(-d, 0.0) for d in deltas[:period]]
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    for d in deltas[period:]:
        avg_gain = (avg_gain * (period - 1) + max(d, 0.0)) / period
        avg_loss = (avg_loss * (period - 1) + max(-d, 0.0)) / period
    if avg_loss == 0.0:
        return 100.0 if avg_gain > 0.0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def _clean_text(text_val: str, *, limit: int = 300) -> str:
    stripped = _TAG_RE.sub(" ", html.unescape(text_val or ""))
    collapsed = " ".join(stripped.split())
    return collapsed[:limit]


def parse_feed(source: str, xml_text: str, *, limit: int = 5) -> list[NewsItem]:
    """Parse RSS 2.0 or Atom XML into normalized NewsItem entries."""
    try:
        root = ET.fromstring(xml_text)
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
        return parse_feed(source, resp.text, limit=5)
    except Exception as exc:
        log.warning("feed fetch failed", source=source, error=str(exc))
        return []


async def _fetch_fear_and_greed(http: httpx.AsyncClient) -> str:
    try:
        resp = await http.get(FNG_URL, follow_redirects=True)
        resp.raise_for_status()
        data = (resp.json().get("data") or [])[0]
        return f"Fear & Greed Index: {data.get('value')}/100 ({data.get('value_classification')})"
    except Exception as exc:
        log.warning("fear & greed fetch failed", error=str(exc))
        return "Fear & Greed Index: n/a"


async def _fetch_market_snapshot(engine: AsyncEngine) -> list[str]:
    """Query 1h, 1d, and 4h candles from TimescaleDB and compute RSI-14, EMA-20/50, 7d S/R, and volume ratio."""
    sql_latest = text(
        """
        WITH latest_1h AS (
            SELECT DISTINCT ON (m.base)
                m.base,
                c.close,
                ((c.close - c.open) / NULLIF(c.open, 0)) * 100.0 AS chg_1h
            FROM markets m
            JOIN candles c ON c.market_id = m.id AND c.timeframe = '1h'
            WHERE m.is_primary = true AND m.is_active = true
            ORDER BY m.base, c.open_time DESC
        ),
        latest_1d AS (
            SELECT DISTINCT ON (m.base)
                m.base,
                ((c.close - c.open) / NULLIF(c.open, 0)) * 100.0 AS chg_24h
            FROM markets m
            JOIN candles c ON c.market_id = m.id AND c.timeframe = '1d'
            WHERE m.is_primary = true AND m.is_active = true
            ORDER BY m.base, c.open_time DESC
        )
        SELECT h.base, h.close, h.chg_1h, d.chg_24h
        FROM latest_1h h
        LEFT JOIN latest_1d d ON d.base = h.base
        ORDER BY h.base
        """
    )
    sql_4h = text(
        """
        SELECT base, high, low, close, volume
        FROM (
            SELECT
                m.base,
                c.open_time,
                c.high,
                c.low,
                c.close,
                c.volume,
                ROW_NUMBER() OVER (PARTITION BY m.base ORDER BY c.open_time DESC) AS rn
            FROM markets m
            JOIN candles c ON c.market_id = m.id AND c.timeframe = '4h'
            WHERE m.is_primary = true AND m.is_active = true
        ) ranked
        WHERE rn <= 60
        ORDER BY base, open_time ASC
        """
    )
    try:
        async with engine.connect() as conn:
            latest_rows = (await conn.execute(sql_latest)).fetchall()
            candle_rows = (await conn.execute(sql_4h)).fetchall()

        series: dict[str, list[tuple[float, float, float, float]]] = {}
        for base, high, low, close, volume in candle_rows:
            series.setdefault(base, []).append((float(high), float(low), float(close), float(volume)))

        lines: list[str] = []
        for base, close, chg_1h, chg_24h in latest_rows:
            c1 = f"{chg_1h:+.2f}%" if chg_1h is not None else "n/a"
            c24 = f"{chg_24h:+.2f}%" if chg_24h is not None else "n/a"
            bars = series.get(base, [])
            closes = [b[2] for b in bars]
            rsi = compute_rsi(closes, 14)
            ema20 = compute_ema(closes, 20)
            ema50 = compute_ema(closes, 50)
            trend = "UP" if (ema20 and ema50 and ema20 > ema50) else ("DOWN" if (ema20 and ema50) else "n/a")
            rsi_txt = f"{rsi:.1f}" if rsi is not None else "n/a"

            sr_txt = ""
            if len(bars) >= 6:
                window_7d = bars[-42:]
                sup = min(b[1] for b in window_7d)
                res = max(b[0] for b in window_7d)
                d_sup = ((close - sup) / sup) * 100.0 if sup else 0.0
                d_res = ((res - close) / res) * 100.0 if res else 0.0
                sr_txt = f"Sup7d=${sup:,.2f}(+{d_sup:.1f}%) Res7d=${res:,.2f}(-{d_res:.1f}%)"

            vol_txt = ""
            if len(bars) >= 10:
                vols = [b[3] for b in bars[-21:-1]]
                avg_v = sum(vols) / len(vols) if vols else 0.0
                vol_ratio = (bars[-1][3] / avg_v) if avg_v > 0 else 1.0
                vol_txt = f"Vol={vol_ratio:.2f}x"

            lines.append(
                f"- {base}/USDT: ${close:,.2f} | 1j:{c1} 24j:{c24} | 4h: RSI={rsi_txt} Trend={trend} {vol_txt} {sr_txt}".strip()
            )
        return lines
    except Exception as exc:
        log.warning("failed to fetch market snapshot", error=str(exc))
        return []


async def _summarize_with_gemini(
    http: httpx.AsyncClient,
    *,
    api_key: str,
    model: str,
    news_items: list[NewsItem],
    forum_items: list[NewsItem],
    fng_text: str,
    market_lines: list[str],
) -> str:
    news_block = "\n".join(f"- [{i.source}] {i.title}" for i in news_items[:6]) or "(tidak ada berita baru)"
    forum_block = "\n".join(f"- [{i.source}] {i.title}" for i in forum_items[:5]) or "(tidak ada data forum)"
    market_block = "\n".join(market_lines) if market_lines else "(data pasar belum tersedia)"
    prompt = (
        "Kamu adalah analis trading kripto yang tenang dan disiplin untuk trader manual di aplikasi Ajaib "
        "(anti-FOMO, anti-panic buy, anti-panic sell).\n"
        "ATURAN KEPUTUSAN WAJIB:\n"
        "- Pilih BELI hanya jika tren mendukung (Trend=UP atau dekat Sup7d) DAN RSI < 65. DILARANG BELI jika RSI >= 70 (overbought).\n"
        "- Pilih JUAL hanya jika mendekati Res7d / RSI >= 68 atau breakdown jelas. DILARANG JUAL panik jika RSI <= 32 (oversold).\n"
        "- Selain kondisi di atas, pilih HOLD.\n\n"
        "FORMAT OUTPUT SUPER RINGKAS (Bahasa Indonesia):\n"
        "- Tulis tepat 1 baris per aset untuk BTC, ETH, SOL, BNB, XRP:\n"
        "  • ASET ($harga | 24j): [BELI / JUAL / HOLD] — alasan singkat (sebut RSI/tren/support/sentimen, max 10 kata).\n"
        "- Akhiri dengan 1 baris singkat ringkasan sentimen berita, forum, dan Fear & Greed (max 18 kata).\n"
        "JANGAN menulis paragraf panjang.\n\n"
        f"Data Teknikal Pasar (TimescaleDB 4h & 24h):\n{market_block}\n\n"
        f"Sentimen Komunitas:\n- {fng_text}\n{forum_block}\n\n"
        f"Berita Media:\n{news_block}"
    )
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    resp = await http.post(
        url,
        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
        json={
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": 500},
        },
    )
    resp.raise_for_status()
    payload = resp.json()
    candidates = payload.get("candidates") or []
    parts = (candidates[0].get("content") or {}).get("parts") or [] if candidates else []
    text_out = "\n".join(str(p.get("text") or "") for p in parts).strip()
    if not text_out:
        raise RuntimeError("Gemini returned an empty summary")
    return text_out


class NewsService(Service):
    name = "news"

    def __init__(self, settings: NewsSettings) -> None:
        self._settings = settings

    async def run(self, ctx: ServiceContext) -> None:
        runtime = ctx.settings.runtime
        ctx.watchdog.register(_LOOP, max(runtime.watchdog_max_silence_s, self._settings.poll_interval_s + 120))
        publisher = StreamPublisher(ctx.redis)
        timeout = httpx.Timeout(self._settings.request_timeout_s, connect=10.0)

        try:
            async with httpx.AsyncClient(
                timeout=timeout,
                headers={"User-Agent": "crypto-intel-bot/1.0 (+https://cnyopanda.my.id)"},
            ) as http:
                while not ctx.stopping.is_set():
                    ctx.watchdog.beat(_LOOP)
                    await self._run_cycle(ctx, http, publisher)
                    ctx.watchdog.beat(_LOOP)
                    await self._sleep_with_heartbeat(ctx, self._settings.poll_interval_s, runtime.heartbeat_interval_s)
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

    async def _run_cycle(self, ctx: ServiceContext, http: httpx.AsyncClient, publisher: StreamPublisher) -> None:
        news_batches, forum_batches, fng_text, market_lines = await asyncio.gather(
            asyncio.gather(*(_fetch_feed(http, src, url) for src, url in NEWS_FEEDS)),
            asyncio.gather(*(_fetch_feed(http, src, url) for src, url in FORUM_FEEDS)),
            _fetch_fear_and_greed(http),
            _fetch_market_snapshot(ctx.engine),
        )
        all_news = [item for batch in news_batches for item in batch]
        forum_items = [item for batch in forum_batches for item in batch]

        new_items: list[NewsItem] = []
        for item in all_news:
            if len(new_items) >= self._settings.max_items:
                break
            already = await ctx.redis.get(item.dedupe_key)
            if not already:
                new_items.append(item)

        if not new_items:
            signal_sent = await ctx.redis.get("news:signal_v4_sent")
            if signal_sent:
                log.info("no new crypto news since last poll")
                return
            new_items = all_news[: self._settings.max_items]

        try:
            summary = await _summarize_with_gemini(
                http,
                api_key=self._settings.gemini_api_key.get_secret_value(),
                model=self._settings.gemini_model,
                news_items=new_items,
                forum_items=forum_items,
                fng_text=fng_text,
                market_lines=market_lines,
            )
        except Exception as exc:
            log.warning("gemini summarization failed; will retry next cycle", error=str(exc))
            return

        await ctx.redis.setex("news:signal_v4_sent", 3600, "1")
        for item in new_items:
            await ctx.redis.setex(item.dedupe_key, _SEEN_TTL_S, "1")

        await request_notification(
            publisher,
            ctx.clock,
            producer=self.name,
            request=NotificationRequest(
                kind=NotificationKind.NEWS_DIGEST,
                severity=Severity.INFO,
                data={"count": len(new_items), "summary": summary},
            ),
        )
        log.info("published llm news+technical signal to alerts.outbox", count=len(new_items), model=self._settings.gemini_model)

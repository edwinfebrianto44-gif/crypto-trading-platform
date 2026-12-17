"""Community agent runtime (M10, SPEC §B.9): divergence labels and ``community_spike`` requests.

Each step looks at the closed Bluesky buckets of the last ``LOOKBACK`` (2 h) that have a z-score and no label
yet (``app.intel.stream`` stores them with their same-hour baseline). For each it reads the asset's Binance
``<asset>USDT`` candles stored up to the bucket end:

- the 1h return: the close of the 1m candle closing at the bucket end against the one closing an hour earlier
  (each may be up to ``MINUTE_TOLERANCE`` older), in percent;
- ATR14 (Wilder, ``app.ta.indicators.atr``) of the 1h candles closed by the bucket end, in percent of the last
  1h close; the newest of them must have closed within ``HOUR_STALE`` of the bucket end.

With both known it stores ``price_move_atr`` (the signed return in ATR units) and ``divergence``
(``app.intel.divergence``; NULL = no divergence) in the 0019 columns. Without them the bucket is retried on
later steps (candles can arrive late) until it leaves the window; it then keeps NULLs (price unknown).

A bucket with z >= 3 is a mention spike: one ``community_spike`` request (P3, category ``news``,
``group_key=community:<asset>``, expiry 24 h) is published when its label is stored, or, while its price is
still unknown, from ``LAST_CHANCE`` on. The event ID is derived from (source, asset, bucket), so a repeat is
delivered at most once. Requests are published inside the labelling transaction: a failed publish rolls the
labels back and the next step repeats both. The orchestrator never pushes this kind (no renderer, forced P3):
the community never raises a P0/P1 on its own. Report C counts the spikes from the stored rows
(``app.intel.queries.community_spikes``).
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import structlog

from app.intel.divergence import divergence, is_spike, price_move_atr
from app.notifier.messages import (
    NotificationCategory,
    NotificationKind,
    NotificationRequest,
    Priority,
    request_notification,
)
from app.repositories import community as repo
from app.repositories.market import active_markets
from app.ta.indicators import atr

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.bus import StreamPublisher
    from app.core.clock import Clock
    from app.core.config import IntelSettings

log = structlog.get_logger(__name__)

PRODUCER = "news"
COMMUNITY_LOOP = "intel_community"
STEP_S = 300.0
# Watchdog: one step plus the wait between steps (beats every BEAT_STEP_S while waiting).
LOOP_SILENCE_S = 900.0
BEAT_STEP_S = 30.0
RESTART_DELAY_S = 60.0
BUCKET = timedelta(minutes=15)
LOOKBACK = timedelta(hours=2)
# The 1m candle closing at the bucket end is stored a few seconds after it; wait this long before reading.
PRICE_GRACE = timedelta(seconds=90)
# A spike whose price is still unknown is published from this age of its bucket end on.
LAST_CHANCE = timedelta(minutes=100)
EXCHANGE = "binance"
QUOTE = "USDT"
RETURN_SPAN = timedelta(hours=1)
MINUTE_TOLERANCE = timedelta(minutes=5)
ATR_PERIOD = 14
ATR_CANDLES = 3 * ATR_PERIOD  # Wilder smoothing warm-up
HOUR_STALE = timedelta(hours=2)
SPIKE_EXPIRY = timedelta(hours=24)
SPIKE_NAMESPACE = uuid.UUID("6f0c2b52-6b2e-4c51-9f3a-3d7f1f0e9a10")
_DECIMALS = 6


@dataclass(frozen=True, slots=True)
class PriceInputs:
    """Inputs of the divergence rules at a bucket end; None where the stored candles do not tell."""

    ret_1h_pct: float | None
    atr_pct_1h: float | None

    @property
    def move_atr(self) -> float | None:
        return price_move_atr(self.ret_1h_pct, self.atr_pct_1h)


NO_PRICE = PriceInputs(ret_1h_pct=None, atr_pct_1h=None)


# --- pure parts ------------------------------------------------------------------------------------------


def close_at(
    closes: Sequence[tuple[datetime, float]], at: datetime, *, tolerance: timedelta = MINUTE_TOLERANCE
) -> float | None:
    """The close of the newest candle in ``closes`` ((close time, close), any order) that closed in
    ``(at - tolerance, at]``; None without one."""
    best: tuple[datetime, float] | None = None
    for closed, value in closes:
        if at - tolerance < closed <= at and (best is None or closed > best[0]):
            best = (closed, value)
    return None if best is None else best[1]


def return_pct(start: float | None, end: float | None) -> float | None:
    """``(end / start - 1) x 100``; None when a price is unknown or not positive."""
    if start is None or end is None or start <= 0 or end <= 0:
        return None
    return (end / start - 1.0) * 100.0


def atr_pct(hours: Sequence[repo.HourCandle], *, period: int = ATR_PERIOD) -> float | None:
    """ATR(``period``) of ``hours`` (oldest first) in percent of the last close; None with fewer than
    ``period + 1`` candles."""
    if len(hours) <= period:
        return None
    value = atr([h.high for h in hours], [h.low for h in hours], [h.close for h in hours], period)[-1]
    last = hours[-1].close
    if value is None or last <= 0 or not math.isfinite(value):
        return None
    return value / last * 100.0


def spike_event_id(source: str, asset: str, bucket: datetime) -> uuid.UUID:
    """Deterministic outbox event ID of one spike: published again, it is delivered at most once."""
    return uuid.uuid5(SPIKE_NAMESPACE, f"community_spike:{source}:{asset}:{bucket.isoformat()}")


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, _DECIMALS)


def spike_request(row: repo.ScoredBucket, prices: PriceInputs, label: str | None) -> NotificationRequest:
    """The ``community_spike`` request of a spike bucket (P3, never pushed)."""
    end = row.bucket + BUCKET
    data: dict[str, Any] = {
        "asset": row.asset_symbol,
        "source": row.source,
        "bucket": row.bucket.isoformat(),
        "bucket_end": end.isoformat(),
        "mentions": row.mentions,
        "unique_authors": row.unique_authors,
        "baseline_mean": _round(row.baseline_mean),
        "baseline_std": _round(row.baseline_std),
        "z": _round(row.z),
        "ret_1h_pct": _round(prices.ret_1h_pct),
        "atr_pct_1h": _round(prices.atr_pct_1h),
        "price_move_atr": _round(prices.move_atr),
        "divergence": label,
    }
    return NotificationRequest(
        kind=NotificationKind.COMMUNITY_SPIKE,
        data=data,
        category=NotificationCategory.NEWS,
        priority=Priority.P3,
        dedupe_key=f"community:{row.asset_symbol}",
        group_key=f"community:{row.asset_symbol}",
        span_start=row.bucket,
        span_end=end,
        expires_at=end + SPIKE_EXPIRY,
    )


# --- database --------------------------------------------------------------------------------------------


async def usdt_markets(session: AsyncSession) -> dict[str, int]:
    """Asset -> market ID of the active Binance ``<asset>USDT`` markets."""
    return {
        market.asset: market.market_id
        for market in await active_markets(session, EXCHANGE)
        if market.exchange_symbol == f"{market.asset}{QUOTE}"
    }


async def price_inputs(session: AsyncSession, market_id: int | None, *, at: datetime) -> PriceInputs:
    """1h return and ATR14(1h)% at ``at`` (a bucket end) from the stored candles of ``market_id``."""
    if market_id is None:
        return NO_PRICE
    closes = await repo.minute_closes(session, market_id, start=at - RETURN_SPAN - MINUTE_TOLERANCE, end=at)
    ret = return_pct(close_at(closes, at - RETURN_SPAN), close_at(closes, at))
    hours = await repo.hour_candles(session, market_id, closed_by=at, count=ATR_CANDLES)
    fresh = bool(hours) and hours[-1].open_time + timedelta(hours=1) > at - HOUR_STALE
    return PriceInputs(ret_1h_pct=ret, atr_pct_1h=atr_pct(hours) if fresh else None)


# --- runtime ---------------------------------------------------------------------------------------------


async def community_step(
    sessions: async_sessionmaker[AsyncSession],
    publisher: StreamPublisher,
    clock: Clock,
    settings: IntelSettings,
    *,
    producer: str = PRODUCER,
) -> int:
    """Label the closed, scored, unlabelled buckets of the last ``LOOKBACK`` and publish their spikes
    (module docstring). Returns the buckets labelled. Returns 0 at once when Jetstream is disabled (no
    buckets are produced)."""
    if not settings.jetstream_enabled:
        return 0
    now = clock.now()
    labelled = published = 0
    async with sessions() as session, session.begin():
        rows = await repo.unlabelled_buckets(session, since=now - LOOKBACK, until=now - PRICE_GRACE - BUCKET)
        if not rows:
            return 0
        markets = await usdt_markets(session)
        for row in rows:
            end = row.bucket + BUCKET
            prices = await price_inputs(session, markets.get(row.asset_symbol), at=end)
            move = prices.move_atr
            label: str | None = None
            if move is not None:
                label = divergence(row.z, prices.ret_1h_pct, prices.atr_pct_1h)
                if not await repo.store_label(
                    session,
                    bucket=row.bucket,
                    asset_symbol=row.asset_symbol,
                    source=row.source,
                    divergence=label,
                    price_move_atr=move,
                ):
                    continue  # labelled by a concurrent step
                labelled += 1
            elif now - end < LAST_CHANCE:
                continue  # price unknown so far: retried on the next step
            if is_spike(row.z):
                await request_notification(
                    publisher,
                    clock,
                    producer=producer,
                    request=spike_request(row, prices, label),
                    event_id=spike_event_id(row.source, row.asset_symbol, row.bucket),
                )
                published += 1
    log.info("community buckets labelled", candidates=len(rows), labelled=labelled, spikes=published)
    return labelled


async def run_community(
    sessions: async_sessionmaker[AsyncSession],
    publisher: StreamPublisher,
    clock: Clock,
    settings: IntelSettings,
    *,
    beat: Callable[[], None],
    stop: asyncio.Event,
    producer: str = PRODUCER,
    interval_s: float = STEP_S,
) -> None:
    """``community_step`` every ``interval_s`` until ``stop``; a failed step is logged and retried after
    ``RESTART_DELAY_S``. ``beat`` is called at least every ``BEAT_STEP_S`` while waiting."""
    while not stop.is_set():
        beat()
        delay = interval_s
        try:
            await community_step(sessions, publisher, clock, settings, producer=producer)
        except Exception:
            log.exception("community step failed; retrying", delay_s=RESTART_DELAY_S)
            delay = RESTART_DELAY_S
        beat()
        remaining = delay
        while remaining > 0 and not stop.is_set():
            step = min(remaining, BEAT_STEP_S)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=step)
            remaining -= step
            beat()

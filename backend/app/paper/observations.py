"""S7 observations of a paper run (SPEC §B.2): the daily risk snapshot and the market-alert quality.

Shadow only: nothing here changes a decision of ``risk_overlay_v1``. Rows in ``paper_observations`` are
append-only (the application role has no UPDATE or DELETE), one per run, kind and ``as_of``. Every input is
closed at or before the ``now`` passed in (the service passes 06:45 WIB of the day). Money is Decimal and
stored as decimal text; percentages carry ``_pct``.
"""

from __future__ import annotations

import math
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import structlog
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.core.timefmt import WIB
from app.models import (
    Alert,
    FearGreedDaily,
    NewsItem,
    NewsSource,
    PaperDecision,
    PaperEquity,
    PaperObservation,
    PaperRun,
    candles,
    orderbook_snapshots,
)
from app.paper import store
from app.paper.config import EQUAL_WEIGHT, UTAMA
from app.paper.metrics import max_drawdown
from app.paper.prices import market_ids
from app.risk import metrics as rm
from app.risk import stress
from app.ta.indicators import atr
from app.ta.paper import AJAIB_ASSUMED, CostModel

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

log = structlog.get_logger(__name__)

CODE_VERSION = "paper_observations_v1"
VERSION = 1
RISK = "risk"
ALERT_QUALITY = "alert_quality"
KINDS = (RISK, ALERT_QUALITY)
ALERT_QUALITY_DAYS = range(8, 15)  # run days with an alert_quality observation (SPEC §B.2, Q5)

DAY = timedelta(days=1)
BENCH_ASSET = "BTC"
SCENARIO_SHOCK_PCT = -20.0  # the report line and the scenario_loss rule
ATR_PERIOD = 14
BETA_DAYS = 90
CORRELATION_DAYS = 30
VOLATILITY_DAYS = 30
ATR_PERCENTILE_DAYS = 90
MIN_PERCENTILE_N = 30  # ATR% values needed for a 90-day percentile
DAILY_LOOKBACK = timedelta(days=140)  # 90 percentile days + ATR warm-up + gaps
H4_LOOKBACK = timedelta(days=20)
DEPTH_WINDOW = timedelta(days=7)
SPREAD_WINDOW = timedelta(hours=24)
NEWS_WINDOW = timedelta(hours=24)
NEGATIVE_IMPACTS = ("NEGATIVE", "VERY_NEGATIVE")
VERIFIED = ("confirmed", "official")
REACTION_LOOKBACK = timedelta(days=180)  # news_items are kept 180 days
REACTION_LIMIT = 300
REACTION_HORIZON = timedelta(hours=24)
PRICE_STALENESS = timedelta(hours=3)
SENTIMENT_SINCE = date(2018, 2, 1)
FORWARD_DAYS = 7

QUALITY_SINCE = timedelta(hours=28)
QUALITY_UNTIL = timedelta(hours=4)
QUALITY_HORIZON = timedelta(hours=4)
DUPLICATE_GAP = timedelta(hours=2)
WILSON_Z = 1.959963984540054
TIMEFRAMES = {
    "1m": timedelta(minutes=1),
    "5m": timedelta(minutes=5),
    "15m": timedelta(minutes=15),
    "1h": timedelta(hours=1),
    "4h": timedelta(hours=4),
    "1d": timedelta(days=1),
    "1w": timedelta(weeks=1),
}

UNITS: dict[str, str | None] = {
    "extreme_conditions": None,
    "news_negative": "count",
    "drawdown_excess": "pp",
    "liquidity": "pct",
    "concentration": "pct",
    "volatility": "percentile",
    "scenario_loss": "pct",
}
RISK_TITLES = {
    "extreme_conditions": "Kondisi ekstrem",
    "news_negative": "Berita negatif terverifikasi",
    "drawdown_excess": "Drawdown melebihi bh_ew5",
    "liquidity": "Posisi terhadap kedalaman order book 1%",
    "concentration": "Konsentrasi kantong terbesar",
    "volatility": "Persentil ATR% (1d) 90 hari",
    "scenario_loss": "Skenario -20% vs likuidasi sekarang",
}
LEVEL_TEXT = {"high": "tinggi", "medium": "sedang", "low": "rendah"}


# --- pure parts ---------------------------------------------------------------------------------------------


def money(value: Decimal) -> str:
    """Decimal text to the cent, never in exponent form."""
    return format(value.quantize(stress.CENT), "f")


def as_of_for(day: date, at: time) -> datetime:
    """The observation moment of a WIB date: ``at`` (06:45) WIB, returned in UTC."""
    return datetime.combine(day, at, tzinfo=WIB).astimezone(UTC)


def run_day(t0: datetime, moment: datetime) -> int:
    """Day number of the run at ``moment``: day 1 is the first 24 hours after T0."""
    return (moment - t0) // DAY + 1


def atr_series(bars: Sequence[tuple[datetime, float, float, float]]) -> list[tuple[float, float]]:
    """(ATR14, ATR14 in percent of the close) for every bar with a value, oldest first."""
    if len(bars) <= ATR_PERIOD:
        return []
    values = atr([b[1] for b in bars], [b[2] for b in bars], [b[3] for b in bars], ATR_PERIOD)
    return [(v, v / b[3] * 100) for v, b in zip(values, bars, strict=True) if v is not None]


def aligned_returns(
    a: Mapping[datetime, float], b: Mapping[datetime, float], days: int
) -> tuple[list[float], list[float]]:
    """Daily log returns of the last ``days`` returns on the days both series have a close."""
    common = sorted(set(a) & set(b))[-(days + 1) :]
    if len(common) < 2:
        return [], []
    return rm.daily_log_returns([a[d] for d in common]), rm.daily_log_returns([b[d] for d in common])


def scenario_values(
    holdings: Sequence[stress.Holding],
    cash_idr: Decimal,
    *,
    costs: CostModel = AJAIB_ASSUMED,
    news_reactions: Sequence[float] = (),
    fear_returns: Sequence[float] = (),
    greed_returns: Sequence[float] = (),
    atr_4h_idr: Mapping[str, Decimal] | None = None,
) -> list[stress.ScenarioValue]:
    """BLUEPRINT §8.1 scenarios: price shocks (PRICE_SHOCKS_PCT), volatility x2, volume -50%, negative
    news, extreme fear and extreme greed, in that order."""
    values = [stress.price_shock(holdings, cash_idr, k, costs) for k in stress.PRICE_SHOCKS_PCT]
    values.append(
        stress.slippage_stress(
            holdings,
            cash_idr,
            multiple=stress.VOLATILITY_MULTIPLE,
            costs=costs,
            code="volatility_x2",
            atr_4h_idr=atr_4h_idr,
        )
    )
    values.append(
        stress.slippage_stress(
            holdings, cash_idr, multiple=stress.VOLUME_SLIPPAGE_MULTIPLE, costs=costs, code="volume_minus_50"
        )
    )
    values.append(stress.news_shock(holdings, cash_idr, news_reactions, costs))
    values.append(stress.sentiment_shock(holdings, cash_idr, fear_returns, costs, tail="fear"))
    values.append(stress.sentiment_shock(holdings, cash_idr, greed_returns, costs, tail="greed"))
    return values


def main_scenario(values: Sequence[stress.ScenarioValue]) -> stress.ScenarioValue | None:
    """The -20% price shock among ``values``."""
    return next(
        (
            v
            for v in values
            if v.code.startswith("price_") and math.isclose(v.detail["shock_pct"], SCENARIO_SHOCK_PCT)
        ),
        None,
    )


def report_scenario(values: Sequence[stress.ScenarioValue]) -> dict[str, Any] | None:
    """``report.scenario`` of CONTRACTS §1, or None without the -20% shock."""
    main = main_scenario(values)
    if main is None:
        return None
    return {
        "shock_pct": SCENARIO_SHOCK_PCT,
        "value_exit_idr": money(main.value_exit_idr),
        "value_hold_idr": money(main.value_hold_idr),
        "liquidation_now_idr": money(Decimal(str(main.detail["exit_now_idr"]))),
        "assumption": main.assumption,
    }


def scenario_json(value: stress.ScenarioValue) -> dict[str, Any]:
    return {
        "code": value.code,
        "value_hold_idr": money(value.value_hold_idr),
        "value_exit_idr": money(value.value_exit_idr),
        "assumption": value.assumption,
        "detail": value.detail,
    }


def _asset_risk(code: str, pair: tuple[str, float] | None) -> stress.RiskItem | None:
    if pair is None:
        return None
    asset, value = pair
    return stress.threshold_risk(code, value, data={"asset": asset})


def risk_candidates(
    *,
    scenario_change_pct: float | None,
    drawdown_excess_pp: float | None,
    concentration_pct: tuple[str, float] | None,
    liquidity_pct: tuple[str, float] | None,
    volatility_percentile: tuple[str, float] | None,
    news_impacts: Sequence[str] | None,
    fear_greed: int | None,
    atr_percentile: float | None,
) -> list[stress.RiskItem]:
    """Candidate main risks with their v1 levels; an unknown input gives no candidate."""
    items = [
        stress.extreme_risk(fear_greed=fear_greed, atr_percentile=atr_percentile),
        stress.news_risk(news_impacts),
        stress.threshold_risk("drawdown_excess", drawdown_excess_pp),
        _asset_risk("liquidity", liquidity_pct),
        _asset_risk("concentration", concentration_pct),
        _asset_risk("volatility", volatility_percentile),
        stress.threshold_risk("scenario_loss", scenario_change_pct),
    ]
    return [item for item in items if item is not None]


def item_json(item: stress.RiskItem) -> dict[str, Any]:
    """One ``report.items`` entry of CONTRACTS §1."""
    detail = {key: value for key, value in item.data.items() if key != "asset"}
    asset = item.data.get("asset")
    return {
        "code": item.code,
        "level": item.level,
        "value": None if item.value is None else round(item.value, 4),
        "unit": UNITS.get(item.code),
        "asset": None if asset is None else str(asset),
        "detail": detail,
    }


def largest(values: Mapping[str, float | None]) -> tuple[str, float] | None:
    """The (name, value) with the largest known value; ties go to the alphabetically first name."""
    known = {name: value for name, value in values.items() if value is not None}
    if not known:
        return None
    name = min(known, key=lambda key: (-known[key], key))
    return name, known[name]


@dataclass(frozen=True, slots=True)
class AlertOutcome:
    kind: str
    severity: str
    status: str
    correct: bool | None  # None: not measurable (no ATR or no price)


@dataclass(frozen=True, slots=True)
class AlertSpan:
    asset: str
    direction: str
    start: datetime  # candle open time
    end: datetime  # candle open time + timeframe
    decided_at: datetime


def alert_correct(direction: str, reference: float, atr_value: float, later_closes: Sequence[float]) -> bool:
    """AGENT_DESIGN §8: a later 1m close moved further in the alert's direction by at least 1 x ATR14(1h)."""
    if direction == "up":
        return any(rm.at_least(close - reference, atr_value) for close in later_closes)
    return any(rm.at_least(reference - close, atr_value) for close in later_closes)


def count_duplicates(spans: Sequence[AlertSpan], *, since: datetime | None = None) -> int:
    """SENT alerts of the same asset and direction whose candle span overlaps an earlier SENT alert's span
    or starts within 2 h after its end. Earlier = decided first; only alerts decided after ``since`` count.
    """
    ordered = sorted(spans, key=lambda s: (s.decided_at, s.start))
    count = 0
    for index, span in enumerate(ordered):
        if since is not None and span.decided_at <= since:
            continue
        for earlier in ordered[:index]:
            if earlier.asset != span.asset or earlier.direction != span.direction:
                continue
            overlaps = span.start < earlier.end and earlier.start < span.end
            follows = earlier.end <= span.start <= earlier.end + DUPLICATE_GAP
            if overlaps or follows:
                count += 1
                break
    return count


def wilson(correct: int, n: int, *, z: float = WILSON_Z) -> tuple[float, float] | None:
    """Wilson score interval of correct / n as fractions; None for n = 0."""
    if n <= 0:
        return None
    p = correct / n
    denominator = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denominator
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denominator
    return max(0.0, centre - half), min(1.0, centre + half)


def _pct(value: float | None) -> float | None:
    return None if value is None else round(value * 100, 2)


def quality_group(
    kind: str, severity: str, status: str, *, n: int, correct: int, total: int, days: float
) -> dict[str, Any]:
    bounds = wilson(correct, n)
    return {
        "kind": kind,
        "severity": severity,
        "status": status,
        "n": n,
        "correct": correct,
        "precision_pct": None if n == 0 else round(100 * correct / n, 2),
        "wilson_lo_pct": None if bounds is None else _pct(bounds[0]),
        "wilson_hi_pct": None if bounds is None else _pct(bounds[1]),
        "per_day": round(total / days, 3) if days > 0 else None,
        "unevaluated": total - n,
    }


def quality_groups(outcomes: Sequence[AlertOutcome], *, days: float) -> list[dict[str, Any]]:
    """Per (kind, severity, status): n measurable alerts, correct, precision and Wilson 95% in percent, and
    alerts per day (all alerts of the group, measurable or not)."""
    groups: list[dict[str, Any]] = []
    for key in sorted({(o.kind, o.severity, o.status) for o in outcomes}):
        members = [o for o in outcomes if (o.kind, o.severity, o.status) == key]
        judged = [o for o in members if o.correct is not None]
        correct = sum(1 for o in judged if o.correct)
        groups.append(quality_group(*key, n=len(judged), correct=correct, total=len(members), days=days))
    return groups


# --- storage ------------------------------------------------------------------------------------------------


async def store_observation(
    session: AsyncSession, run_id: uuid.UUID, kind: str, *, as_of: datetime, data: dict[str, Any]
) -> bool:
    """Insert one observation; True when stored, False when (run, kind, as_of) already exists."""
    if kind not in KINDS:
        raise ValueError(f"unknown observation kind {kind!r}")
    stmt = (
        insert(PaperObservation)
        .values(run_id=run_id, kind=kind, as_of=as_of, data=data, code_version=CODE_VERSION)
        .on_conflict_do_nothing(constraint="uq_paper_observations_run_id_kind_as_of")
        .returning(PaperObservation.id)
    )
    return (await session.execute(stmt)).scalar_one_or_none() is not None


async def latest_observation(
    session: AsyncSession, run_id: uuid.UUID, kind: str, *, now: datetime
) -> PaperObservation | None:
    """The observation of ``kind`` with the latest ``as_of`` at or before ``now``."""
    query = (
        select(PaperObservation)
        .where(
            PaperObservation.run_id == run_id, PaperObservation.kind == kind, PaperObservation.as_of <= now
        )
        .order_by(PaperObservation.as_of.desc())
        .limit(1)
    )
    return (await session.execute(query)).scalar_one_or_none()


async def observations(
    session: AsyncSession, run_id: uuid.UUID, kind: str, *, now: datetime
) -> list[PaperObservation]:
    """All observations of ``kind`` with ``as_of`` at or before ``now``, oldest first."""
    query = (
        select(PaperObservation)
        .where(
            PaperObservation.run_id == run_id, PaperObservation.kind == kind, PaperObservation.as_of <= now
        )
        .order_by(PaperObservation.as_of)
    )
    return list((await session.execute(query)).scalars().all())


# --- data access (inputs closed at or before now) -----------------------------------------------------------


async def _bars(
    session: AsyncSession, market_id: int, timeframe: str, *, since: datetime, now: datetime
) -> list[tuple[datetime, float, float, float]]:
    c = candles.c
    rows = (
        await session.execute(
            select(c.open_time, c.high, c.low, c.close)
            .where(
                c.market_id == market_id,
                c.timeframe == timeframe,
                c.open_time >= since,
                c.close_time <= now,
            )
            .order_by(c.open_time)
        )
    ).all()
    return [(r.open_time, float(r.high), float(r.low), float(r.close)) for r in rows]


async def _close_at(session: AsyncSession, market_id: int, timeframe: str, moment: datetime) -> float | None:
    """Close of the last candle closed at or before ``moment`` (at most PRICE_STALENESS old)."""
    c = candles.c
    value = (
        await session.execute(
            select(c.close)
            .where(
                c.market_id == market_id,
                c.timeframe == timeframe,
                c.close_time <= moment,
                c.open_time >= moment - PRICE_STALENESS,
            )
            .order_by(c.open_time.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return None if value is None else float(value)


async def _marks(
    session: AsyncSession, account_id: uuid.UUID, *, since: datetime, now: datetime
) -> list[PaperEquity]:
    query = (
        select(PaperEquity)
        .where(PaperEquity.account_id == account_id, PaperEquity.ts >= since, PaperEquity.ts <= now)
        .order_by(PaperEquity.ts)
    )
    return list((await session.execute(query)).scalars().all())


async def _median(session: AsyncSession, column: Any, *where: Any) -> float | None:
    value = (
        await session.execute(select(func.percentile_cont(0.5).within_group(column)).where(*where))
    ).scalar_one_or_none()
    return None if value is None else float(value)


async def _depth_and_spread(
    session: AsyncSession, market_id: int, *, now: datetime
) -> tuple[float | None, float | None]:
    """Median ``bid_depth_1pct`` over 7 days (USDT notional) and median spread over 24 h (bps)."""
    o = orderbook_snapshots.c
    depth = await _median(
        session,
        o.bid_depth_1pct,
        o.market_id == market_id,
        o.ts > now - DEPTH_WINDOW,
        o.ts <= now,
        o.bid_depth_1pct.is_not(None),
    )
    spread = await _median(
        session, o.spread_bps, o.market_id == market_id, o.ts > now - SPREAD_WINDOW, o.ts <= now
    )
    return depth, spread


async def _trend(
    session: AsyncSession, account_id: uuid.UUID, asset: str, *, at: datetime
) -> dict[str, str | None] | None:
    query = (
        select(PaperDecision.features)
        .where(
            PaperDecision.account_id == account_id,
            PaperDecision.asset == asset,
            PaperDecision.decision_time <= at,
        )
        .order_by(PaperDecision.decision_time.desc())
        .limit(1)
    )
    features = (await session.execute(query)).scalar_one_or_none()
    if not isinstance(features, Mapping):
        return None
    frames = features.get("timeframes") or {}
    return {tf: (frames.get(tf) or {}).get("trend") for tf in ("4h", "1d")}


async def _news_alive(session: AsyncSession, *, now: datetime) -> bool:
    """The news module ran in the last 24 h: an item was seen or a source fetched."""
    since = now - NEWS_WINDOW
    seen = (
        await session.execute(
            select(func.count())
            .select_from(NewsItem)
            .where(NewsItem.first_seen_at > since, NewsItem.first_seen_at <= now)
        )
    ).scalar_one()
    if seen:
        return True
    fetched = (
        await session.execute(
            select(func.count())
            .select_from(NewsSource)
            .where(NewsSource.last_fetch_at > since, NewsSource.last_fetch_at <= now)
        )
    ).scalar_one()
    return bool(fetched)


def _negative_news(assets: Sequence[str]) -> list[Any]:
    return [
        NewsItem.relevant.is_(True),
        NewsItem.verification.in_(VERIFIED),
        NewsItem.impact.in_(NEGATIVE_IMPACTS),
        NewsItem.assets.overlap(list(assets)),
    ]


async def _news_items(
    session: AsyncSession, assets: Sequence[str], *, now: datetime
) -> list[dict[str, Any]] | None:
    """Verified relevant negative items on run assets in 24 h; None when the news module is down."""
    if not await _news_alive(session, now=now):
        return None
    if not assets:
        return []
    query = (
        select(NewsItem.id, NewsItem.title, NewsItem.impact, NewsItem.assets, NewsItem.first_seen_at)
        .where(
            *_negative_news(assets), NewsItem.first_seen_at > now - NEWS_WINDOW, NewsItem.first_seen_at <= now
        )
        .order_by(NewsItem.first_seen_at.desc())
    )
    return [
        {
            "id": row.id,
            "title": row.title,
            "impact": row.impact,
            "assets": list(row.assets),
            "first_seen_at": row.first_seen_at.isoformat(),
        }
        for row in (await session.execute(query)).all()
    ]


async def _news_reactions(session: AsyncSession, *, now: datetime) -> list[float]:
    """24 h returns (percent) of the reaction asset after verified negative items with a stored reaction."""
    query = (
        select(NewsItem.published_at, NewsItem.first_seen_at, NewsItem.price_reaction)
        .where(
            NewsItem.relevant.is_(True),
            NewsItem.verification.in_(VERIFIED),
            NewsItem.impact.in_(NEGATIVE_IMPACTS),
            NewsItem.price_reaction.is_not(None),
            NewsItem.first_seen_at > now - REACTION_LOOKBACK,
            NewsItem.first_seen_at <= now - REACTION_HORIZON,
        )
        .order_by(NewsItem.first_seen_at.desc())
        .limit(REACTION_LIMIT)
    )
    rows = (await session.execute(query)).all()
    wanted = sorted({str((row.price_reaction or {}).get("asset") or BENCH_ASSET) for row in rows})
    ids = await market_ids(session, wanted) if wanted else {}
    returns: list[float] = []
    for row in rows:
        asset = str((row.price_reaction or {}).get("asset") or BENCH_ASSET)
        if asset not in ids:
            continue
        published = row.published_at
        t0 = published if published is not None and published <= row.first_seen_at else row.first_seen_at
        if t0 + REACTION_HORIZON > now:
            continue
        start = await _close_at(session, ids[asset].usdt, "1h", t0)
        end = await _close_at(session, ids[asset].usdt, "1h", t0 + REACTION_HORIZON)
        if start and end:
            returns.append((end / start - 1) * 100)
    return returns


async def _fear_greed_latest(session: AsyncSession, *, now: datetime) -> FearGreedDaily | None:
    query = (
        select(FearGreedDaily)
        .where(FearGreedDaily.source_ts <= now, FearGreedDaily.day <= now.date())
        .order_by(FearGreedDaily.day.desc())
        .limit(1)
    )
    return (await session.execute(query)).scalar_one_or_none()


async def _sentiment_returns(
    session: AsyncSession, btc_market: int | None, *, now: datetime
) -> tuple[list[float], list[float]]:
    """BTC 7-day forward returns (percent, close of day d to close of day d + 7) on the days with Fear &
    Greed <= 10 and >= 90 since 2018-02-01."""
    if btc_market is None:
        return [], []
    days = (
        await session.execute(
            select(FearGreedDaily.day, FearGreedDaily.value).where(
                FearGreedDaily.day >= SENTIMENT_SINCE,
                FearGreedDaily.source_ts <= now,
                (FearGreedDaily.value <= stress.EXTREME_FEAR_MAX)
                | (FearGreedDaily.value >= stress.EXTREME_GREED_MIN),
            )
        )
    ).all()
    if not days:
        return [], []
    start = datetime.combine(SENTIMENT_SINCE, time(), tzinfo=UTC)
    closes = {b[0].date(): b[3] for b in await _bars(session, btc_market, "1d", since=start, now=now)}
    fear: list[float] = []
    greed: list[float] = []
    for row in days:
        first, last = closes.get(row.day), closes.get(row.day + timedelta(days=FORWARD_DAYS))
        if not first or last is None:
            continue
        move = (last / first - 1) * 100
        (fear if row.value <= stress.EXTREME_FEAR_MAX else greed).append(move)
    return fear, greed


def _held(mark: PaperEquity | None) -> dict[str, dict[str, Any]]:
    if mark is None:
        return {}
    held: dict[str, dict[str, Any]] = {}
    for asset, entry in sorted(mark.positions.items()):
        if not isinstance(entry, Mapping) or entry.get("mid_idr") is None:
            continue
        quantity = Decimal(str(entry.get("quantity", "0")))
        if quantity > 0:
            held[asset] = dict(entry)
    return held


def _drawdown(marks: Sequence[PaperEquity]) -> float | None:
    values = [m.market_value_idr for m in marks if m.market_value_idr > 0]
    return max_drawdown(values).max_drawdown if values else None


# --- risk snapshot ------------------------------------------------------------------------------------------


async def build_risk_snapshot(session: AsyncSession, run_id: uuid.UUID, *, now: datetime) -> dict[str, Any]:
    """The S7 risk snapshot of the strategy account ``utama`` (CONTRACTS §1 ``data``)."""
    run = await session.get(PaperRun, run_id)
    if run is None:
        raise ValueError(f"no paper run {run_id}")
    assets = list(run.assets or [])
    accounts = {account.code: account for account in await store.accounts(session, run_id)}
    utama, bench = accounts.get(UTAMA), accounts.get(EQUAL_WEIGHT)
    marks = [] if utama is None else await _marks(session, utama.id, since=run.t0, now=now)
    mark = marks[-1] if marks else None
    held = _held(mark)
    ids = await market_ids(session, sorted({*assets, BENCH_ASSET}))
    daily = {
        a: await _bars(session, m.usdt, "1d", since=now - DAILY_LOOKBACK, now=now) for a, m in ids.items()
    }
    closes = {a: {b[0]: b[3] for b in bars} for a, bars in daily.items()}
    btc = closes.get(BENCH_ASSET, {})

    per_asset: dict[str, dict[str, Any]] = {}
    atr_4h_idr: dict[str, Decimal] = {}
    for asset in assets:
        info: dict[str, Any] = {"held": asset in held, "market": asset in ids}
        per_asset[asset] = info
        if asset not in ids:
            continue
        series_1d = atr_series(daily[asset])
        pct_1d = [pct for _, pct in series_1d][-ATR_PERCENTILE_DAYS:]
        info["atr14_1d_pct"] = pct_1d[-1] if pct_1d else None
        info["atr14_1d_percentile_90d"] = (
            rm.percentile_of(pct_1d, pct_1d[-1]) if len(pct_1d) >= MIN_PERCENTILE_N else None
        )
        series_4h = atr_series(await _bars(session, ids[asset].usdt, "4h", since=now - H4_LOOKBACK, now=now))
        info["atr14_4h_pct"] = series_4h[-1][1] if series_4h else None
        ordered = [closes[asset][d] for d in sorted(closes[asset])][-(VOLATILITY_DAYS + 1) :]
        info["volatility_30d"] = (
            rm.annualised_volatility(rm.daily_log_returns(ordered)) if len(ordered) > 1 else None
        )
        info["beta_90d"] = (
            1.0 if asset == BENCH_ASSET else rm.beta(*aligned_returns(closes[asset], btc, BETA_DAYS))
        )
        info["correlation_btc_30d"] = (
            None
            if asset == BENCH_ASSET
            else rm.correlation(*aligned_returns(closes[asset], btc, CORRELATION_DAYS))
        )
        depth, spread = await _depth_and_spread(session, ids[asset].usdt, now=now)
        info["bid_depth_1pct_median_7d_usdt"] = depth
        info["spread_bps_median_24h"] = spread
        if utama is not None:
            current = await _trend(session, utama.id, asset, at=now)
            previous = await _trend(session, utama.id, asset, at=now - DAY)
            info["trend"] = current
            info["trend_previous_day"] = previous
            info["trend_changed"] = (
                None
                if current is None or previous is None
                else {tf: current[tf] != previous[tf] for tf in current}
            )
        entry = held.get(asset)
        if entry is not None:
            quantity = Decimal(str(entry["quantity"]))
            value_usdt = float(quantity * Decimal(str(entry.get("price_usdt") or "0")))
            info["position_usdt"] = value_usdt
            info["liquidity_pct"] = value_usdt / depth * 100 if depth else None
            if series_4h and entry.get("usdt_idr") is not None:
                atr_4h_idr[asset] = (
                    Decimal(repr(series_4h[-1][0])) * Decimal(str(entry["usdt_idr"]))
                ).quantize(stress.PRICE_QUANTUM)

    holdings = [
        stress.Holding(
            asset,
            Decimal(str(entry["quantity"])),
            Decimal(str(entry["mid_idr"])),
            per_asset.get(asset, {}).get("beta_90d"),
        )
        for asset, entry in held.items()
    ]
    news = await _news_items(session, assets, now=now)
    reactions = await _news_reactions(session, now=now)
    btc_market = ids[BENCH_ASSET].usdt if BENCH_ASSET in ids else None
    fear, greed = await _sentiment_returns(session, btc_market, now=now)
    values: list[stress.ScenarioValue] = []
    if mark is not None:
        values = scenario_values(
            holdings,
            mark.cash_idr,
            news_reactions=reactions,
            fear_returns=fear,
            greed_returns=greed,
            atr_4h_idr=atr_4h_idr,
        )
    main = main_scenario(values)

    dd_utama = _drawdown(marks)
    dd_bench = None if bench is None else _drawdown(await _marks(session, bench.id, since=run.t0, now=now))
    excess = None if dd_utama is None or dd_bench is None else (dd_utama - dd_bench) * 100
    sleeves: dict[str, Decimal] = {}
    if mark is not None:
        for asset, entry in mark.positions.items():
            if isinstance(entry, Mapping):
                sleeves[asset] = Decimal(str(entry.get("cash_idr") or "0")) + Decimal(
                    str(entry.get("value_idr") or "0")
                )
    top = rm.concentration(sleeves) if sleeves else None
    fng = await _fear_greed_latest(session, now=now)
    market_wide = {a: per_asset.get(a, {}).get("atr14_1d_percentile_90d") for a in {*held, BENCH_ASSET}}
    extreme_pct = largest(market_wide)
    candidates = risk_candidates(
        scenario_change_pct=None if main is None else main.detail.get("change_exit_pct"),
        drawdown_excess_pp=excess,
        concentration_pct=None if top is None else (top[0], top[1] * 100),
        liquidity_pct=largest({a: per_asset[a].get("liquidity_pct") for a in held if a in per_asset}),
        volatility_percentile=largest(
            {a: per_asset[a].get("atr14_1d_percentile_90d") for a in held if a in per_asset}
        ),
        news_impacts=None if news is None else [item["impact"] for item in news],
        fear_greed=None if fng is None else int(fng.value),
        atr_percentile=None if extreme_pct is None else extreme_pct[1],
    )
    ranked = stress.rank_risks(candidates)
    return {
        "version": VERSION,
        "as_of": now.astimezone(UTC).isoformat(),
        "report": {
            "items": [item_json(item) for item in ranked],
            "scenario": report_scenario(values),
            "cost_model": AJAIB_ASSUMED.name,
        },
        "metrics": {
            "account": {
                "mark_ts": None if mark is None else mark.ts.isoformat(),
                "cash_idr": None if mark is None else money(mark.cash_idr),
                "market_value_idr": None if mark is None else money(mark.market_value_idr),
                "liquidation_value_idr": None if mark is None else money(mark.liquidation_value_idr),
                "max_drawdown_pct": None if dd_utama is None else dd_utama * 100,
                "bench_max_drawdown_pct": None if dd_bench is None else dd_bench * 100,
                "drawdown_excess_pp": excess,
                "concentration": None if top is None else {"sleeve": top[0], "pct": top[1] * 100},
                "fear_greed": None
                if fng is None
                else {
                    "value": int(fng.value),
                    "classification": fng.classification,
                    "day": fng.day.isoformat(),
                },
                "news_negative_24h": news,
                "correlation_30d": _correlations(closes, sorted(held)),
            },
            "assets": per_asset,
        },
        "scenarios": [scenario_json(value) for value in values],
        "candidates": [item_json(item) for item in candidates],
    }


def _correlations(
    closes: Mapping[str, Mapping[datetime, float]], held: Sequence[str]
) -> dict[str, float | None]:
    out: dict[str, float | None] = {}
    for index, first in enumerate(held):
        for second in held[index + 1 :]:
            if first in closes and second in closes:
                out[f"{first}/{second}"] = rm.correlation(
                    *aligned_returns(closes[first], closes[second], CORRELATION_DAYS)
                )
    return out


# --- alert quality ------------------------------------------------------------------------------------------


async def _alert_outcome(session: AsyncSession, alert: Alert, *, now: datetime) -> bool | None:
    decided = alert.decided_at
    if decided is None:
        return None
    hourly = atr_series(
        await _bars(session, alert.market_id, "1h", since=decided - timedelta(days=3), now=decided)
    )
    reference = await _close_at(session, alert.market_id, "1m", decided)
    if not hourly or reference is None:
        return None
    c = candles.c
    row = (
        await session.execute(
            select(func.max(c.close), func.min(c.close)).where(
                c.market_id == alert.market_id,
                c.timeframe == "1m",
                c.close_time > decided,
                c.close_time <= min(decided + QUALITY_HORIZON, now),
            )
        )
    ).one()
    later = [float(v) for v in row if v is not None]
    if not later:
        return None
    return alert_correct(alert.direction, reference, hourly[-1][0], later)


async def build_alert_quality(session: AsyncSession, *, now: datetime) -> dict[str, Any]:
    """Market-alert quality of SENT and SHADOW alerts decided in (now - 28 h, now - 4 h] (CONTRACTS §2)."""
    since, until = now - QUALITY_SINCE, now - QUALITY_UNTIL
    rows = (
        (
            await session.execute(
                select(Alert)
                .where(
                    Alert.status.in_(("SENT", "SHADOW")), Alert.decided_at > since, Alert.decided_at <= until
                )
                .order_by(Alert.decided_at, Alert.id)
            )
        )
        .scalars()
        .all()
    )
    outcomes = [
        AlertOutcome(a.kind, a.severity, a.status, await _alert_outcome(session, a, now=now)) for a in rows
    ]
    sent = (
        await session.execute(
            select(
                Alert.asset, Alert.direction, Alert.timeframe, Alert.candle_open_time, Alert.decided_at
            ).where(Alert.status == "SENT", Alert.decided_at > since - DAY, Alert.decided_at <= until)
        )
    ).all()
    spans = [
        AlertSpan(
            r.asset,
            r.direction,
            r.candle_open_time,
            r.candle_open_time + TIMEFRAMES.get(r.timeframe, DAY),
            r.decided_at,
        )
        for r in sent
        if r.decided_at is not None
    ]
    return {
        "version": VERSION,
        "window": {"since": since.astimezone(UTC).isoformat(), "until": until.astimezone(UTC).isoformat()},
        "groups": quality_groups(outcomes, days=(until - since) / DAY),
        "duplicates": count_duplicates(spans, since=since),
        "unevaluated": sum(1 for o in outcomes if o.correct is None),
    }


# --- final report (CONTRACTS §4) ----------------------------------------------------------------------------


def _value_text(item: Mapping[str, Any]) -> str:
    value, unit = item.get("value"), item.get("unit")
    if item.get("code") == "extreme_conditions":
        detail = item.get("detail") or {}
        parts = []
        if detail.get("fear_greed") is not None:
            parts.append(f"Fear & Greed {detail['fear_greed']}")
        if detail.get("atr_percentile_1d") is not None:
            parts.append(f"persentil ATR% {detail['atr_percentile_1d']:.0f}")
        return ", ".join(parts) or "-"
    if value is None:
        return "-"
    suffix = {"pct": "%", "pp": " pp", "percentile": "", "count": " berita"}.get(str(unit), "")
    text = f"{value:.0f}{suffix}" if unit in ("count", "percentile") else f"{value:.1f}{suffix}"
    return f"{text} ({item['asset']})" if item.get("asset") else text


def _risk_line(items: Sequence[Mapping[str, Any]]) -> str:
    parts = [
        f"{n}. {RISK_TITLES.get(str(i['code']), str(i['code']))}: {_value_text(i)} "
        f"({LEVEL_TEXT.get(str(i['level']), i['level'])})"
        for n, i in enumerate(items, 1)
    ]
    return "; ".join(parts) or "tidak ada"


async def _risk_lines(
    session: AsyncSession, run: PaperRun, rows: Sequence[PaperObservation], *, now: datetime
) -> list[str]:
    if not rows:
        return ["Snapshot risiko harian (06:45 WIB): belum ada yang tersimpan."]

    def day(row: PaperObservation) -> str:
        return row.as_of.astimezone(WIB).date().isoformat()

    reports = [row.data.get("report") or {} for row in rows]
    high_days = [r for r in reports if any(i.get("level") == "high" for i in r.get("items") or [])]
    codes = Counter(i["code"] for r in reports for i in r.get("items") or [] if i.get("level") == "high")
    lines = [
        f"Snapshot risiko harian tersimpan: {len(rows)} hari "
        f"({day(rows[0])} s.d. {day(rows[-1])}, 06:45 WIB); "
        f"biaya asumsi {AJAIB_ASSUMED.name}; keputusan risk_overlay_v1 tidak diubah."
    ]
    common = ", ".join(f"{RISK_TITLES.get(code, code)} {n} hari" for code, n in codes.most_common(3))
    lines.append(
        f"Hari dengan minimal satu risiko tinggi: {len(high_days)} dari {len(rows)}"
        + (f" ({common})." if common else ".")
    )
    last = reports[-1]
    lines.append(f"Risiko utama terakhir ({day(rows[-1])}): {_risk_line(last.get('items') or [])}.")
    scenario = last.get("scenario")
    if scenario:
        lines.append(
            f"Skenario -20% (beta ke BTC) terakhir: jika keluar Rp{scenario['value_exit_idr']}, jika tahan "
            f"Rp{scenario['value_hold_idr']}, nilai likuidasi saat itu Rp{scenario['liquidation_now_idr']}"
            + (" (sebagian beta asumsi)." if scenario.get("assumption") else ".")
        )
    first = next(
        ((row, r["scenario"]) for row, r in zip(rows, reports, strict=True) if r.get("scenario")), None
    )
    accounts = {a.code: a for a in await store.accounts(session, run.id)}
    utama = accounts.get(UTAMA)
    if first is not None and utama is not None:
        row, scen = first
        later = await _marks(session, utama.id, since=row.as_of, now=now)
        if later:
            low = min(later, key=lambda m: m.liquidation_value_idr)
            base = Decimal(str(scen["liquidation_now_idr"]))
            if base > 0:
                actual = float((low.liquidation_value_idr / base - 1) * 100)
                expected = float((Decimal(str(scen["value_exit_idr"])) / base - 1) * 100)
                lines.append(
                    f"Dibandingkan dengan kejadian sesudahnya: nilai likuidasi terendah utama "
                    f"setelah snapshot "
                    f"pertama ({day(row)}) Rp{money(low.liquidation_value_idr)} ({actual:+.2f}% dari "
                    f"Rp{scen['liquidation_now_idr']}); skenario -20% saat itu {expected:+.2f}%."
                )
    return lines


def _run_window(run: PaperRun, now: datetime) -> tuple[datetime, datetime]:
    return run.t0, min(now, run.t_end)


async def _news_lines(
    session: AsyncSession, run: PaperRun, *, now: datetime, labels_score: Mapping[str, Any] | None
) -> list[str]:
    start, end = _run_window(run, now)
    assets = list(run.assets or [])
    total = (
        await session.execute(select(func.count()).select_from(NewsItem).where(NewsItem.first_seen_at <= end))
    ).scalar_one()
    lines: list[str] = []
    if not total:
        lines.append("Data berita belum tersimpan di database (modul berita S6 belum berjalan selama run).")
    elif assets:
        window = [NewsItem.first_seen_at >= start, NewsItem.first_seen_at <= end]
        base = [
            NewsItem.relevant.is_(True),
            NewsItem.verification.in_(VERIFIED),
            NewsItem.assets.overlap(assets),
        ]
        rows = (
            await session.execute(
                select(NewsItem.impact, func.count()).where(*window, *base).group_by(NewsItem.impact)
            )
        ).all()
        counts = {str(impact): int(n) for impact, n in rows}
        negative = sum(counts.get(i, 0) for i in NEGATIVE_IMPACTS)
        lines.append(
            f"Berita relevan terverifikasi pada aset run selama periode: {sum(counts.values())}; negatif "
            f"{negative} (sangat negatif {counts.get('VERY_NEGATIVE', 0)})."
        )
    if labels_score:
        score = ", ".join(f"{key} {value}" for key, value in labels_score.items())
        lines.append(f"Skor set judul berlabel: {score}.")
    return lines


async def _sentiment_lines(session: AsyncSession, run: PaperRun, *, now: datetime) -> list[str]:
    start, end = _run_window(run, now)
    rows = (
        (
            await session.execute(
                select(FearGreedDaily)
                .where(
                    FearGreedDaily.day >= start.date(),
                    FearGreedDaily.day <= end.date(),
                    FearGreedDaily.source_ts <= end,
                )
                .order_by(FearGreedDaily.day)
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return ["Fear & Greed belum tersimpan untuk periode run."]
    values = [int(r.value) for r in rows]
    fear = sum(1 for v in values if v <= stress.EXTREME_FEAR_MAX)
    greed = sum(1 for v in values if v >= stress.EXTREME_GREED_MIN)
    last = rows[-1]
    return [
        f"Fear & Greed selama run: {len(rows)} hari, terendah {min(values)}, "
        f"tertinggi {max(values)}, terakhir "
        f"{last.value} ({last.classification}, {last.day.isoformat()}); hari <= {stress.EXTREME_FEAR_MAX}: "
        f"{fear}, hari >= {stress.EXTREME_GREED_MIN}: {greed}."
    ]


def _quality_lines(rows: Sequence[PaperObservation]) -> list[str]:
    if not rows:
        return ["Kualitas alert pasar (Q5, hari 8-14): belum ada pengukuran tersimpan."]
    sums: dict[tuple[str, str, str], list[int]] = {}
    duplicates = 0
    hours = 0.0
    for row in rows:
        duplicates += int(row.data.get("duplicates") or 0)
        window = row.data.get("window") or {}
        if window.get("since") and window.get("until"):
            span = datetime.fromisoformat(window["until"]) - datetime.fromisoformat(window["since"])
            hours += span / timedelta(hours=1)
        for group in row.data.get("groups") or []:
            key = (str(group["kind"]), str(group["severity"]), str(group["status"]))
            total = int(group["n"]) + int(group.get("unevaluated") or 0)
            acc = sums.setdefault(key, [0, 0, 0])
            acc[0] += int(group["n"])
            acc[1] += int(group["correct"])
            acc[2] += total
    days = hours / 24 if hours else float(len(rows))
    lines = [
        f"Kualitas alert pasar (Q5): {len(rows)} hari diukur; benar = close 1m bergerak searah "
        ">= 1 x ATR14(1h) "
        "dalam 4 jam setelah keputusan."
    ]
    for (kind, severity, status), (n, correct, total) in sorted(sums.items()):
        group = quality_group(kind, severity, status, n=n, correct=correct, total=total, days=days)
        precision = "-" if group["precision_pct"] is None else f"{group['precision_pct']:.1f}%"
        interval = (
            ""
            if group["wilson_lo_pct"] is None
            else f", Wilson 95% {group['wilson_lo_pct']:.1f}-{group['wilson_hi_pct']:.1f}%"
        )
        lines.append(
            f"{kind} {severity} {status}: {correct}/{n} benar ({precision}{interval}), "
            f"{group['per_day']} alert/hari."
        )
    lines.append(
        f"Duplikat (SENT, aset dan arah sama, rentang candle tumpang tindih atau mulai <= 2 jam sesudahnya): "
        f"{duplicates}."
    )
    return lines


async def final_report_checks(
    session: AsyncSession,
    run_id: uuid.UUID,
    *,
    now: datetime,
    labels_score: Mapping[str, Any] | None = None,
) -> dict[str, list[str]]:
    """Text lines (Indonesian) for the final report sections risk, news, sentiment and alert quality."""
    run = await session.get(PaperRun, run_id)
    if run is None:
        raise ValueError(f"no paper run {run_id}")
    return {
        "risk": await _risk_lines(session, run, await observations(session, run_id, RISK, now=now), now=now),
        "news": await _news_lines(session, run, now=now, labels_score=labels_score),
        "sentiment": await _sentiment_lines(session, run, now=now),
        "alert_quality": _quality_lines(await observations(session, run_id, ALERT_QUALITY, now=now)),
    }


async def observe(
    session_factory: async_sessionmaker[AsyncSession], run: PaperRun, kind: str, *, as_of: datetime
) -> bool:
    """Build and store one observation of ``kind`` at ``as_of``; True when a new row was stored."""
    async with session_factory() as session:
        data = (
            await build_risk_snapshot(session, run.id, now=as_of)
            if kind == RISK
            else await build_alert_quality(session, now=as_of)
        )
    async with session_factory() as session, session.begin():
        stored: bool = await store_observation(session, run.id, kind, as_of=as_of, data=data)
    log.info("paper observation", kind=kind, as_of=as_of.isoformat(), stored=stored)
    return stored

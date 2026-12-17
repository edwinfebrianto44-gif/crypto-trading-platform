"""Risk agent runtime for the real portfolio (SPEC M4-M11 §B.6, M7).

Every ``RISK_INTERVAL_S`` the runner evaluates each open position of the configured portfolios (``utama``):
data gate, the 10 questions, the level with overrides and hysteresis, and the cut-loss scenarios. The
hysteresis state lives in ``bot_state`` key ``risk:state:<portfolio>:<asset>``.

- A pass is a *full* evaluation when a new 1h candle has closed since the last one, the position changed
  (``portfolio_positions.updated_at``) or there is no state yet; otherwise it is a *light* check. Both
  compute every answer from the stored data; a light check uses the supports and resistance stored by
  the last full evaluation (no ``levels_for`` call) and never counts towards a step down (hysteresis).
- The overrides compare the last closed 1h close with the Bearish and Severe levels stored by the
  previous evaluation (a close through S1 moves the fresh levels down with it).
- A ``portfolio_alerts`` row (unique ``dedupe_key``) is written when the level changes, when a 1h close
  breaks the Bearish level, or when the price is within 0.5 x ATR14(1h) of Bearish while ELEVATED. Rows of
  levels WATCH and above (and the near-Bearish case) also publish a ``risk_level_changed`` request:
  CRITICAL P0 (expires after 30 min), HIGH and near-Bearish P1, WATCH/ELEVATED P2. NORMAL and INSUFFICIENT
  are stored only. The orchestrator keeps requests in shadow unless ``NOTIFY_PUSH_KINDS`` lists the kind.
- ``risk_reminder`` (P2, once per WIB day) when HIGH or CRITICAL lasted ``RISK_REMINDER_AFTER_H`` without
  a ``portfolio_notes`` row (kind ``user`` or ``decision``) for the asset since the level started.
- Precision: HIGH/CRITICAL rows get ``outcome_4h`` once ``RISK_PRECISION_HORIZON_H`` has passed.

Indicators and levels use Binance USDT candles converted to IDR with ``k = P_idr / close_usdt``, where
``close_usdt`` is the Binance price behind the BUSD reference (the same minute), else the last 1h close
(``price_refs.k_source``). The texts never say "jual sekarang"; the system places no orders.
"""

from __future__ import annotations

import math
import re
import uuid
from collections.abc import Awaitable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast

import structlog
from sqlalchemy import select

from app.analysis.detectors import Bar, return_z
from app.core.config import RiskSettings
from app.core.timefmt import WIB
from app.intel.queries import bad_news_24h
from app.market.timeframes import Timeframe, last_closed_open_time
from app.models import Portfolio, PortfolioPosition
from app.notifier.analysis_templates import RISK_UNKNOWN_TEXT
from app.notifier.contracts import RiskAlertData
from app.notifier.messages import (
    NotificationCategory,
    NotificationKind,
    NotificationRequest,
    Priority,
    request_notification,
)
from app.portfolio.prices import Price, latest_prices, usdt_idr
from app.portfolio.valuation import plain, valuation_view, value_position
from app.repositories import risk as repo
from app.repositories.market import MarketRef, active_markets, dt_to_ms
from app.repositories.ta import levels_for as ta_levels_for
from app.repositories.ta import load_frame
from app.risk.checklist import RULES_VERSION, CheckAnswer, RiskInputs, answer_all
from app.risk.gate import GateInput, GateResult, data_gate
from app.risk.levels import HysteresisState, RiskLevel, apply_overrides, level_from_answers, step_hysteresis
from app.risk.metrics import daily_log_returns, stdev
from app.risk.report import risk_alert_data
from app.risk.scenarios import ScenarioInputs, ScenarioSet, scenarios
from app.ta import indicators
from app.ta.frame import CandleFrame, CandleRow
from app.ta.levels import LevelSet
from app.ta.paper import AJAIB_ASSUMED
from app.ta.structure import trend_state

if TYPE_CHECKING:
    from redis.asyncio import Redis
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.bus import StreamPublisher
    from app.core.clock import Clock

log = structlog.get_logger(__name__)

EXCHANGE = "binance"
USER_EXCHANGES = ("ajaib", "indodax")
HISTORY_1H = 600  # >= 200 returns for question 3 and the 150-candle warm-up
HISTORY_4H = 300  # >= 150 candles for question 5
HISTORY_1D = 31  # 30 daily log returns for sigma_d
HISTORY_15M = 120  # trend of /detail
SIGMA_RETURNS = 30
NEAR_BEARISH_ATR = Decimal("0.5")
P0_EXPIRY = timedelta(minutes=30)
HIGH_LEVELS = (RiskLevel.HIGH, RiskLevel.CRITICAL)
LEVEL_RANK = {
    RiskLevel.NORMAL: 0,
    RiskLevel.WATCH: 1,
    RiskLevel.ELEVATED: 2,
    RiskLevel.HIGH: 3,
    RiskLevel.CRITICAL: 4,
}
LEVEL_PRIORITY = {
    RiskLevel.CRITICAL: Priority.P0,
    RiskLevel.HIGH: Priority.P1,
    RiskLevel.ELEVATED: Priority.P2,
    RiskLevel.WATCH: Priority.P2,
}
TREND_WORDS = {"up": "up", "down": "down", "neutral": "flat"}
_ASSET_RE = re.compile(r"^[A-Z0-9]{2,15}$")
_NAMESPACE = uuid.UUID("6f1c3e0e-4d55-4f7e-9a49-2f0d7e1b7a17")  # event and alert ids from dedupe keys

Trigger = Literal["level", "bearish_break", "near_bearish"]


class LevelsFor(Protocol):
    """``app.repositories.ta.levels_for``: support and resistance in USDT at ``now``."""

    def __call__(
        self, session: AsyncSession, market: MarketRef, now: datetime, /
    ) -> Awaitable[LevelSet | None]:
        """Levels of ``market`` at ``now``; None without stored candles."""
        ...


def stable_id(key: str) -> uuid.UUID:
    """A deterministic id for a dedupe key (alert row id and notification event id)."""
    return uuid.uuid5(_NAMESPACE, key)


def _dec(value: float | None) -> Decimal | None:
    return None if value is None or not math.isfinite(value) else Decimal(repr(value))


def _dec_text(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _text(value: Decimal | None) -> str | None:
    return None if value is None else plain(value)


def _time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.utcoffset() is not None else None


@dataclass(frozen=True, slots=True)
class StoredState:
    """The JSON value of ``risk:state:<portfolio>:<asset>``."""

    hysteresis: HysteresisState
    high_since: datetime | None = None  # start of the current HIGH-or-CRITICAL period (reminder)
    candle_1h: int | None = None  # open time of the last closed 1h candle of the last full evaluation
    position_updated_at: str | None = None
    below_bearish: bool = False
    near_bearish: bool = False
    levels_idr: Mapping[str, str | None] | None = None  # s1, s2, r1, bearish, severe of the last evaluation
    reminded_on: str | None = None  # WIB date of the last reminder

    def to_json(self) -> dict[str, Any]:
        return {
            "level": self.hysteresis.level.value,
            "below_count": self.hysteresis.below_count,
            "since": self.hysteresis.since.isoformat(),
            "high_since": None if self.high_since is None else self.high_since.isoformat(),
            "candle_1h": self.candle_1h,
            "position_updated_at": self.position_updated_at,
            "below_bearish": self.below_bearish,
            "near_bearish": self.near_bearish,
            "levels_idr": None if self.levels_idr is None else dict(self.levels_idr),
            "reminded_on": self.reminded_on,
            "rules_version": RULES_VERSION,
        }

    @classmethod
    def from_json(cls, value: Mapping[str, Any] | None) -> StoredState | None:
        """None for a missing, malformed or other-rules-version state (it starts again)."""
        if not value or value.get("rules_version") != RULES_VERSION:
            return None
        since = _time(value.get("since"))
        try:
            level = RiskLevel(str(value.get("level")))
            hysteresis = HysteresisState(level, int(value.get("below_count") or 0), since) if since else None
        except (ValueError, TypeError):
            return None
        if hysteresis is None:
            return None
        candle = value.get("candle_1h")
        levels = value.get("levels_idr")
        return cls(
            hysteresis=hysteresis,
            high_since=_time(value.get("high_since")),
            candle_1h=int(candle) if isinstance(candle, int) else None,
            position_updated_at=value.get("position_updated_at"),
            below_bearish=bool(value.get("below_bearish")),
            near_bearish=bool(value.get("near_bearish")),
            levels_idr=dict(levels) if isinstance(levels, dict) else None,
            reminded_on=value.get("reminded_on"),
        )


@dataclass(frozen=True, slots=True)
class MarketContext:
    """Inputs shared by every position of one pass: markets, 24 h returns, Fear & Greed, exchange news."""

    markets: Mapping[str, MarketRef]  # asset -> Binance USDT market
    returns_24h: Mapping[str, float]  # asset -> 24 h return (fraction) of the 1h closes
    fear_greed: int | None
    fear_greed_prev: int | None
    critical_news: bool
    newest_1h: Mapping[str, int] = field(default_factory=dict)  # asset -> open time of its newest closed 1h


@dataclass(frozen=True, slots=True)
class RiskEvaluation:
    portfolio: str
    asset: str
    evaluated_at: datetime
    full: bool
    gate: GateResult
    answers: tuple[CheckAnswer, ...]
    computed: RiskLevel  # counted level after the overrides, before the hysteresis
    previous: StoredState | None
    state: StoredState  # after this evaluation (the runner stores it)
    below_bearish: bool  # last 1h close below the stored Bearish level
    near_bearish: bool  # price within 0.5 x ATR14(1h) above Bearish
    data: RiskAlertData  # template B data with ``level_since`` (and ``unknown_questions``)
    price_refs: dict[str, Any]
    technical: dict[str, Any] | None
    scenario_set: ScenarioSet | None

    @property
    def level(self) -> RiskLevel:
        return self.state.hysteresis.level

    @property
    def previous_level(self) -> RiskLevel | None:
        return None if self.previous is None else self.previous.hysteresis.level


def _ret_24h(rows: Sequence[CandleRow]) -> float | None:
    if len(rows) < 2:
        return None
    last = rows[-1]
    target = last.open_time - 24 * Timeframe.H1.duration_ms
    base = next((row for row in rows if row.open_time == target), None)
    if base is None or base.close <= 0:
        return None
    return last.close / base.close - 1


async def market_context(session: AsyncSession, now: datetime) -> MarketContext:
    markets = {
        m.asset: m for m in await active_markets(session, EXCHANGE) if m.exchange_symbol.endswith("USDT")
    }
    until = last_closed_open_time(dt_to_ms(now), Timeframe.H1)
    returns: dict[str, float] = {}
    newest: dict[str, int] = {}
    for asset, market in markets.items():
        frame = await load_frame(session, market.market_id, Timeframe.H1, until_ms=until, limit=25)
        value = _ret_24h(frame.rows)
        if value is not None:
            returns[asset] = value
        if frame.rows:
            newest[asset] = frame.rows[-1].open_time
    fear_greed, previous = await repo.fear_greed_pair(session, now=now)
    critical = await repo.critical_news(session, now=now)
    return MarketContext(markets, returns, fear_greed, previous, critical, newest)


def _last(values: Sequence[float | None]) -> float | None:
    return values[-1] if values else None


def _scaled(values: Sequence[float | None], k: float) -> list[float | None]:
    return [None if value is None else value * k for value in values]


def _trend(frame: CandleFrame) -> str | None:
    closes = [row.close for row in frame.rows]
    if not closes:
        return None
    state = trend_state(closes[-1], _last(indicators.ema(closes, 20)), _last(indicators.ema(closes, 50)))
    return None if state is None else TREND_WORDS.get(state)


def supports_idr(levels: LevelSet | None, k: Decimal) -> dict[str, str | None]:
    """S1 and S2 (>= 2 touches, below the price) and R1 (nearest above), in IDR."""
    if levels is None:
        return {"s1": None, "s2": None, "r1": None}
    below = sorted(
        (level.price for level in levels.levels if level.touches >= 2 and level.price < levels.price),
        reverse=True,
    )
    r1 = levels.resistance.price if levels.resistance is not None else None

    def idr(price: float | None) -> str | None:
        value = _dec(price)
        return None if value is None or value <= 0 else plain(value * k)

    return {
        "s1": idr(below[0]) if below else None,
        "s2": idr(below[1]) if len(below) > 1 else None,
        "r1": idr(r1),
    }


def _scenario_price(scenario_set: ScenarioSet | None, name: str) -> Decimal | None:
    if scenario_set is None:
        return None
    for item in scenario_set.scenarios:
        if item["name"] == name:
            return _dec_text(item["price_idr"])
    return None


def _usdt_reference(
    prices: Mapping[str, Price], primary: Price, now: datetime, h1: CandleFrame
) -> tuple[Decimal, str]:
    busd = prices.get("BUSD")
    if busd is not None and busd.native_price is not None and busd.native_price > 0 and not busd.stale(now):
        return busd.native_price, "busd"
    if primary.native_price is not None and primary.native_price > 0 and primary.ref == "BUSD":
        return primary.native_price, "busd"
    return Decimal(repr(h1.rows[-1].close)), "close_1h"


def _unknown_texts(answers: Sequence[CheckAnswer]) -> list[str]:
    return [
        f"pertanyaan {answer.number}: {RISK_UNKNOWN_TEXT.get(answer.code, answer.code)}"
        for answer in answers
        if answer.answer == "unknown"
    ]


async def evaluate(
    session: AsyncSession,
    portfolio: Portfolio,
    asset: str,
    *,
    now: datetime,
    full: bool,
    settings: RiskSettings | None = None,
    levels_for: LevelsFor = ta_levels_for,
    context: MarketContext | None = None,
    technical: bool = False,
) -> RiskEvaluation:
    """Evaluate one position at ``now`` from stored data; nothing is written (the runner stores the
    returned ``state`` and the alert rows). ``full``: the hysteresis may step down and fresh levels are
    computed (else the levels of the stored state are reused when present)."""
    if now.utcoffset() is None:
        raise ValueError(f"time {now.isoformat()} has no time zone")
    settings = settings or RiskSettings()
    context = context or await market_context(session, now)
    previous = StoredState.from_json(await repo.load_state(session, repo.state_key(portfolio.code, asset)))
    position = await session.scalar(
        select(PortfolioPosition).where(
            PortfolioPosition.portfolio_id == portfolio.id, PortfolioPosition.asset_symbol == asset
        )
    )
    held = await repo.held_positions(session, portfolio.id)
    costs = [row.cost_basis_idr for row in held if row.cost_basis_idr is not None]
    portfolio_cost = sum(costs, Decimal(0)) if costs else None
    rate = await usdt_idr(session, None, now=now)
    prices = (await latest_prices(session, [asset], now=now, rate=rate)).get(asset, {})
    market = context.markets.get(asset)
    now_ms = dt_to_ms(now)
    empty = CandleFrame(Timeframe.H1, ())
    h1 = h4 = d1 = m15 = empty
    if market is not None:
        h1 = await load_frame(
            session,
            market.market_id,
            Timeframe.H1,
            until_ms=last_closed_open_time(now_ms, Timeframe.H1),
            limit=HISTORY_1H,
        )
        h4 = await load_frame(
            session,
            market.market_id,
            Timeframe.H4,
            until_ms=last_closed_open_time(now_ms, Timeframe.H4),
            limit=HISTORY_4H,
        )
        d1 = await load_frame(
            session,
            market.market_id,
            Timeframe.D1,
            until_ms=last_closed_open_time(now_ms, Timeframe.D1),
            limit=HISTORY_1D,
        )
        if technical:
            m15 = await load_frame(
                session,
                market.market_id,
                Timeframe.M15,
                until_ms=last_closed_open_time(now_ms, Timeframe.M15),
                limit=HISTORY_15M,
            )
    gate = data_gate(
        GateInput(
            now=now, prices=prices, bars_1h=len(h1), bars_4h=len(h4), has_usdt_market=market is not None
        ),
        max_age_s=settings.price_max_age_s,
        max_diff_pct=settings.ref_max_diff_pct,
    )
    quantity = position.quantity if position is not None else None
    cost_basis = position.cost_basis_idr if position is not None else None
    valuation = value_position(
        asset,
        quantity=quantity,
        cost_basis_idr=cost_basis,
        prices=prices,
        now=now,
        estimated=bool(position is not None and position.quantity_estimated),
    )
    view = valuation_view(valuation, now) | {
        "quantity": _text(quantity),
        "cost_basis_idr": _text(cost_basis),
        "avg_cost_idr": _text(position.avg_cost_idr if position is not None else None),
    }
    answers: list[CheckAnswer] = []
    scenario_set: ScenarioSet | None = None
    below_bearish = near_bearish = False
    stored_levels = dict(previous.levels_idr) if previous is not None and previous.levels_idr else None
    levels_idr: dict[str, str | None] | None = stored_levels
    price_refs: dict[str, Any] = {"gate": list(gate.missing)}
    tech: dict[str, Any] | None = None
    candle_1h = h1.rows[-1].open_time if h1.rows else None
    if gate.ok and gate.primary is not None and market is not None:
        primary = gate.primary
        close_usdt, k_source = _usdt_reference(prices, primary, now, h1)
        k = primary.price_idr / close_usdt
        kf = float(k)
        highs = [row.high for row in h1.rows]
        lows = [row.low for row in h1.rows]
        closes = [row.close for row in h1.rows]
        atr_1h = _last(indicators.atr(highs, lows, closes, 14)) or 0.0
        closes_4h = [row.close for row in h4.rows]
        atr_4h = (
            _last(indicators.atr([r.high for r in h4.rows], [r.low for r in h4.rows], closes_4h, 14)) or 0.0
        )
        z = return_z([Bar(r.open_time, r.open, r.close, r.volume) for r in h1.rows], Timeframe.H1)
        if full or stored_levels is None:
            levels_idr = supports_idr(await levels_for(session, market, now), k)
        supports = levels_idr or {}
        s1_text = supports.get("s1")
        returns = daily_log_returns([row.close for row in d1.rows])
        sigma = stdev(returns[-SIGMA_RETURNS:]) if len(returns) >= SIGMA_RETURNS else None
        book = await repo.book_stats(session, market.market_id, now=now)
        depth = _dec(book.depth_now)
        depth_idr = depth * rate.rate if depth is not None and rate is not None else None
        atr_1h_idr = (_dec(atr_1h) or Decimal(0)) * k
        scenario_set = scenarios(
            ScenarioInputs(
                price=primary.price_idr,
                atr_1h=atr_1h_idr,
                atr_4h=(_dec(atr_4h) or Decimal(0)) * k,
                sigma_daily=sigma,
                s1=_dec_text(supports.get("s1")),
                s2=_dec_text(supports.get("s2")),
                r1=_dec_text(supports.get("r1")),
                quantity=quantity,
                cost_basis=cost_basis,
                portfolio_cost=portfolio_cost,
                depth_1pct_idr=depth_idr,
                costs=AJAIB_ASSUMED,
            )
        )
        bearish = _scenario_price(scenario_set, "bearish")
        severe = _scenario_price(scenario_set, "severe")
        close_idr = Decimal(repr(closes[-1])) * k
        old_bearish = _dec_text((stored_levels or {}).get("bearish")) or bearish
        old_severe = _dec_text((stored_levels or {}).get("severe")) or severe
        below_bearish = old_bearish is not None and close_idr < old_bearish
        below_severe = old_severe is not None and close_idr < old_severe
        near_bearish = (
            bearish is not None
            and primary.price_idr > bearish
            and primary.price_idr - bearish <= NEAR_BEARISH_ATR * atr_1h_idr
        )
        news_bad = await bad_news_24h(session, asset=asset, exchanges=USER_EXCHANGES, now=now)
        unrealized = valuation.unrealized_pct
        share = (
            float(cost_basis / portfolio_cost)
            if cost_basis is not None and portfolio_cost is not None and portfolio_cost > 0
            else None
        )
        inputs = RiskInputs(
            close_1h=[value * kf for value in closes],
            volume_1h=[row.volume for row in h1.rows],
            taker_buy_quote_1h=[row.taker_buy_quote for row in h1.rows],
            quote_volume_1h=[row.quote_volume for row in h1.rows],
            atr_1h=atr_1h * kf if atr_1h else None,
            ewma_z_1h=None if z is None else z["z"],
            close_4h=[value * kf for value in closes_4h],
            ema20_4h=_scaled(indicators.ema(closes_4h, 20), kf),
            ema50_4h=_scaled(indicators.ema(closes_4h, 50), kf),
            support=None if s1_text is None else float(s1_text),
            bearish_level=None if bearish is None else float(bearish),
            ret_24h=context.returns_24h.get(asset),
            btc_ret_24h=context.returns_24h.get("BTC"),
            universe_ret_24h=list(context.returns_24h.values()),
            is_btc=asset == "BTC",
            fear_greed=context.fear_greed,
            fear_greed_prev=context.fear_greed_prev,
            news_bad_24h=news_bad,
            spread_now=book.spread_1h,
            spread_median_7d=book.spread_7d,
            depth_now=book.depth_now,
            depth_median_7d=book.depth_7d,
            unrealized_pct=None if unrealized is None else float(unrealized),
            position_cost_share=share,
            quantity_known=quantity is not None,
            price=float(primary.price_idr),
        )
        answers = answer_all(inputs)
        computed = apply_overrides(
            level_from_answers(answers),
            below_bearish=below_bearish,
            below_severe=below_severe,
            critical_news=context.critical_news,
        )
        levels_idr = {**supports, "bearish": _text(bearish), "severe": _text(severe)}
        price_refs |= {
            "primary": primary.ref,
            "price_idr": plain(primary.price_idr),
            "k": plain(k),
            "k_source": k_source,
            "close_usdt": plain(close_usdt),
            "close_1h_idr": plain(close_idr),
            "candle_1h": candle_1h,
            "atr_1h_idr": plain(atr_1h_idr),
            "market_id": market.market_id,
            "usdt_idr": None if rate is None else plain(rate.rate),
            "levels_idr": levels_idr,
            "levels_source": "fresh" if full or stored_levels is None else "stored",
        }
        if technical:
            s1 = _dec_text(supports.get("s1"))
            tech = {
                "trends": {"15m": _trend(m15), "1h": _trend(h1), "4h": _trend(h4)},
                "s1_idr": supports.get("s1"),
                "s1_atr": float((primary.price_idr - s1) / atr_1h_idr)
                if s1 is not None and atr_1h_idr > 0
                else None,
                "r1_idr": supports.get("r1"),
                "rsi_1h": _last(indicators.rsi(closes, 14)),
                "atr_pct_1h": atr_1h / closes[-1] * 100 if closes[-1] > 0 else None,
            }
    else:
        computed = apply_overrides(
            RiskLevel.INSUFFICIENT,
            below_bearish=False,
            below_severe=False,
            critical_news=context.critical_news,
        )
    hysteresis = step_hysteresis(
        None if previous is None else previous.hysteresis, computed, now=now, full_evaluation=full
    )
    level = hysteresis.level
    high_since: datetime | None = None
    if level in HIGH_LEVELS:
        was_high = previous is not None and previous.hysteresis.level in HIGH_LEVELS
        high_since = (
            (previous.high_since or previous.hysteresis.since) if was_high and previous else hysteresis.since
        )
    state = StoredState(
        hysteresis=hysteresis,
        high_since=high_since,
        candle_1h=candle_1h if full else (previous.candle_1h if previous else None),
        position_updated_at=(
            position.updated_at.isoformat()
            if position is not None and full
            else (previous.position_updated_at if previous else None)
        ),
        below_bearish=below_bearish,
        near_bearish=near_bearish,
        levels_idr=levels_idr,
        reminded_on=previous.reminded_on if previous else None,
    )
    changed = previous is None or previous.hysteresis.level is not level
    base = risk_alert_data(
        portfolio=portfolio.code,
        asset=asset,
        level=level,
        previous=previous.hysteresis.level if previous is not None and changed else None,
        answers=answers,
        scenario_set=scenario_set,
        gate=gate,
        valuation=view,
        evaluated_at=now,
    )
    data: dict[str, Any] = {**base, "level_since": hysteresis.since.isoformat()}
    if level is RiskLevel.INSUFFICIENT:
        unknown = [answer.code for answer in answers if answer.answer == "unknown"]
        data["unknown_questions"] = unknown
        data["insufficient"] = [*base["insufficient"], *_unknown_texts(answers)]
    price_refs["prices"] = base["prices"]
    return RiskEvaluation(
        portfolio=portfolio.code,
        asset=asset,
        evaluated_at=now,
        full=full,
        gate=gate,
        answers=tuple(answers),
        computed=computed,
        previous=previous,
        state=state,
        below_bearish=below_bearish,
        near_bearish=near_bearish,
        data=cast("RiskAlertData", data),
        price_refs=price_refs,
        technical=tech,
        scenario_set=scenario_set,
    )


def _trigger(evaluation: RiskEvaluation) -> Trigger | None:
    """Why this evaluation gets a ``portfolio_alerts`` row, if it does."""
    previous = evaluation.previous
    if previous is None or previous.hysteresis.level is not evaluation.level:
        return "level"
    if evaluation.full and evaluation.below_bearish and not previous.below_bearish:
        return "bearish_break"
    if (
        evaluation.full
        and evaluation.near_bearish
        and not previous.near_bearish
        and evaluation.level is RiskLevel.ELEVATED
    ):
        return "near_bearish"
    return None


def alert_kind(trigger: Trigger, level: RiskLevel) -> str:
    if trigger != "level":
        return "scenario_level"
    return "data_gap" if level is RiskLevel.INSUFFICIENT else "risk_level"


def alert_priority(trigger: Trigger, level: RiskLevel) -> Priority | None:
    """None: stored only (NORMAL, INSUFFICIENT)."""
    if trigger == "near_bearish":
        return Priority.P1
    return LEVEL_PRIORITY.get(level)


def dedupe_key(evaluation: RiskEvaluation, trigger: Trigger) -> str:
    base = f"risk:{evaluation.portfolio}:{evaluation.asset}"
    if trigger == "level":
        since = evaluation.state.hysteresis.since.isoformat()
        return f"{base}:level:{evaluation.level.value}:{since}"
    return f"{base}:{trigger}:{evaluation.state.candle_1h}"


def risk_request(
    kind: NotificationKind,
    data: Mapping[str, Any],
    *,
    priority: Priority,
    key: str,
    level: RiskLevel,
    asset: str,
    now: datetime,
) -> NotificationRequest:
    return NotificationRequest(
        kind=kind,
        data=dict(data),
        category=NotificationCategory.PORTFOLIO,
        priority=priority,
        dedupe_key=key,
        group_key=key,
        level_rank=LEVEL_RANK.get(level),
        holding_asset=asset if _ASSET_RE.match(asset) else None,
        expires_at=now + P0_EXPIRY if priority is Priority.P0 else None,
    )


class RiskRunner:
    """One pass over the open positions per ``run_once``; ``redis`` is accepted for the SPEC signature."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        redis: Redis | None,
        publisher: StreamPublisher,
        clock: Clock,
        settings: RiskSettings,
        levels_for: LevelsFor = ta_levels_for,
        *,
        producer: str = "analysis",
    ) -> None:
        self._sessions = sessions
        self._redis = redis
        self._publisher = publisher
        self._clock = clock
        self._settings = settings
        self._levels_for = levels_for
        self._producer = producer

    async def run_once(self) -> int:
        """Evaluate every open position; returns the number of ``portfolio_alerts`` rows inserted."""
        if not self._settings.enabled:
            return 0
        now = self._clock.now()
        async with self._sessions() as session:
            context = await market_context(session, now)
        inserted = 0
        for code in self._settings.portfolio_list:
            async with self._sessions() as session:
                portfolio = await session.scalar(select(Portfolio).where(Portfolio.code == code))
                held = [] if portfolio is None else await repo.held_positions(session, portfolio.id)
                assets = [(row.asset_symbol, row.updated_at) for row in held]
            if portfolio is None:
                log.warning("risk portfolio not found", portfolio=code)
                continue
            for asset, updated_at in assets:
                try:
                    inserted += await self._position(portfolio, asset, updated_at, context, now)
                except Exception as exc:  # one position never blocks the others
                    log.warning(
                        "risk evaluation failed",
                        portfolio=code,
                        asset=asset,
                        error=f"{type(exc).__name__}: {exc}",
                    )
        try:
            await self.fill_precision(now)
        except Exception as exc:
            log.warning("risk precision failed", error=f"{type(exc).__name__}: {exc}")
        return inserted

    async def _position(
        self, portfolio: Portfolio, asset: str, updated_at: datetime, context: MarketContext, now: datetime
    ) -> int:
        key = repo.state_key(portfolio.code, asset)
        async with self._sessions() as session, session.begin():
            stored = StoredState.from_json(await repo.load_state(session, key))
            # The newest *stored* closed 1h candle: a late candle must not make every pass a full one.
            candle = context.newest_1h.get(asset)
            full = (
                stored is None
                or stored.candle_1h != candle
                or stored.position_updated_at != updated_at.isoformat()
            )
            evaluation = await evaluate(
                session,
                portfolio,
                asset,
                now=now,
                full=full,
                settings=self._settings,
                levels_for=self._levels_for,
                context=context,
            )
            rows = 0
            trigger = _trigger(evaluation)
            if trigger is not None:
                rows = await self._record(session, portfolio, evaluation, trigger, now)
            state = await self._remind(session, portfolio, evaluation, now)
            await repo.save_state(session, key, state.to_json())
        return rows

    async def _record(
        self,
        session: AsyncSession,
        portfolio: Portfolio,
        evaluation: RiskEvaluation,
        trigger: Trigger,
        now: datetime,
    ) -> int:
        level = evaluation.level
        key = dedupe_key(evaluation, trigger)
        priority = alert_priority(trigger, level)
        previous = evaluation.previous_level
        alert_id = await repo.insert_portfolio_alert(
            session,
            {
                "id": stable_id(key),
                "portfolio_id": portfolio.id,
                "asset_symbol": evaluation.asset,
                "evaluated_at": evaluation.evaluated_at,
                "kind": alert_kind(trigger, level),
                "level": level.value,
                "previous_level": None if previous is None else previous.value,
                "rules_version": RULES_VERSION,
                "checklist": evaluation.data["checklist"],
                "scenarios": evaluation.data["scenarios"],
                "price_refs": evaluation.price_refs | {"trigger": trigger},
                "dedupe_key": key,
                "status": "recorded" if priority is None else "notified",
            },
        )
        if alert_id is None:
            return 0  # stored before (restart)
        log.info(
            "risk alert recorded",
            asset=evaluation.asset,
            level=level.value,
            previous=None if previous is None else previous.value,
            trigger=trigger,
            priority=None if priority is None else priority.value,
        )
        if priority is not None:
            request = risk_request(
                NotificationKind.RISK_LEVEL_CHANGED,
                evaluation.data,
                priority=priority,
                key=f"risk:{evaluation.asset}",
                level=level,
                asset=evaluation.asset,
                now=now,
            )
            # Inside the transaction: a failed publish rolls the row and the state back (retried next pass);
            # the deterministic event id lets the notifier deliver a re-published request once.
            await request_notification(
                self._publisher,
                self._clock,
                producer=self._producer,
                request=request,
                event_id=stable_id(key),
            )
        return 1

    async def _remind(
        self, session: AsyncSession, portfolio: Portfolio, evaluation: RiskEvaluation, now: datetime
    ) -> StoredState:
        state = evaluation.state
        since = state.high_since
        today = now.astimezone(WIB).date().isoformat()
        if (
            evaluation.level not in HIGH_LEVELS
            or since is None
            or now - since < timedelta(hours=self._settings.reminder_after_h)
            or state.reminded_on == today
        ):
            return state
        if await repo.decision_note_since(session, portfolio.id, evaluation.asset, since):
            return state
        key = f"remind:{evaluation.asset}:{today}"
        data = {**evaluation.data, "level_since": since.isoformat()}
        request = risk_request(
            NotificationKind.RISK_REMINDER,
            data,
            priority=Priority.P2,
            key=key,
            level=evaluation.level,
            asset=evaluation.asset,
            now=now,
        )
        await request_notification(
            self._publisher,
            self._clock,
            producer=self._producer,
            request=request,
            event_id=stable_id(f"{portfolio.code}:{key}"),
        )
        log.info("risk reminder requested", asset=evaluation.asset, level=evaluation.level.value)
        return replace(state, reminded_on=today)

    async def fill_precision(self, now: datetime) -> int:
        """``outcome_4h`` of the HIGH/CRITICAL rows whose horizon has passed; returns the rows filled."""
        horizon = self._settings.precision_horizon_h
        filled = 0
        async with self._sessions() as session, session.begin():
            for alert in await repo.due_precision(session, now=now, horizon_h=horizon):
                outcome = await precision_outcome(session, alert.price_refs, alert.evaluated_at, horizon)
                await repo.set_outcome(session, alert.id, outcome)
                filled += 1
        return filled


async def precision_outcome(
    session: AsyncSession, price_refs: Mapping[str, Any], evaluated_at: datetime, horizon_h: int
) -> dict[str, Any]:
    """``fell_further``: a 1h low within ``horizon_h`` after the alert at or below P - 1 x ATR14(1h)."""
    market_id = price_refs.get("market_id")
    k = _dec_text(price_refs.get("k"))
    price = _dec_text(price_refs.get("price_idr"))
    atr = _dec_text(price_refs.get("atr_1h_idr"))
    if not isinstance(market_id, int) or k is None or price is None or atr is None:
        return {"fell_further": None, "reason": "no_reference", "horizon_h": horizon_h}
    start = dt_to_ms(evaluated_at)
    first = start - start % Timeframe.H1.duration_ms
    frame = await load_frame(
        session,
        market_id,
        Timeframe.H1,
        after_ms=first - 1,
        until_ms=first + (horizon_h - 1) * Timeframe.H1.duration_ms,
        limit=horizon_h,
    )
    if not frame.rows:
        return {"fell_further": None, "reason": "no_candles", "horizon_h": horizon_h}
    low = Decimal(repr(min(row.low for row in frame.rows))) * k
    close = Decimal(repr(frame.rows[-1].close)) * k
    return {
        "fell_further": low <= price - atr,
        "low_idr": plain(low),
        "close_idr": plain(close),
        "change_pct": float((close / price - 1) * 100),
        "threshold_idr": plain(price - atr),
        "candles": len(frame.rows),
        "horizon_h": horizon_h,
    }

"""Live rule evaluation and paper trading, run by the analysis service (docs/SIGNALS.md).

For every watched market, each closed 4h candle is processed once, in order, in one transaction:

1. the decision taken at the previous candle's close is filled at this candle's open (paper trade only);
2. the rule is evaluated at this candle's close and stored in ``ta_signals``.

The first run starts at the newest closed candle (no history replay). After downtime, missed candles are
caught up in order. A candle that is still missing from the database stops the market's run until the
ingestor's gap repair stores it; one that stays missing for longer than ``skip_missing_after_s`` is skipped.
While ``shadow`` is set, nothing is sent: signals and paper trades are only recorded.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

import structlog

from app.market.timeframes import last_closed_open_time
from app.repositories.market import dt_to_ms
from app.repositories.signals import (
    close_paper_trade,
    insert_signal,
    latest_signal_time,
    load_bars,
    new_paper_trade,
    open_paper_trade,
    recent_bars,
    signal_direction_at,
)
from app.ta.paper import AJAIB_ASSUMED, CostModel, Fill, OpenPosition, close_position, fill_for
from app.ta.rules import (
    ACTIONS,
    DEFAULT_PARAMS,
    RULE_NAME,
    RULE_TIMEFRAME,
    RULE_VERSION,
    RuleParams,
    evaluate_series,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.clock import Clock
    from app.market.timeframes import Timeframe
    from app.repositories.market import MarketRef

log = structlog.get_logger(__name__)


class SignalRunner:
    def __init__(
        self,
        *,
        sessions: async_sessionmaker[AsyncSession],
        clock: Clock,
        params: RuleParams = DEFAULT_PARAMS,
        costs: CostModel = AJAIB_ASSUMED,
        timeframe: Timeframe = RULE_TIMEFRAME,
        history: int = 500,
        max_catch_up: int = 200,
        skip_missing_after_s: float = 6 * 3600,
        shadow: bool = True,
        beat: Callable[[], None] = lambda: None,
    ) -> None:
        if history <= params.first_index:
            raise ValueError(f"history must exceed the rule's warm-up of {params.first_index} candles")
        self._sessions = sessions
        self._clock = clock
        self._params = params
        self._costs = costs
        self._timeframe = timeframe
        self._history = history
        self._max_catch_up = max_catch_up
        self._skip_missing_after_ms = int(skip_missing_after_s * 1000)
        self._shadow = shadow
        self._beat = beat

    async def run_once(self, markets: Sequence[MarketRef]) -> int:
        """Process every closed candle not evaluated yet. Returns the number of evaluations stored."""
        now_ms = int(self._clock.time() * 1000)
        last_closed = last_closed_open_time(now_ms, self._timeframe)
        written = 0
        for market in markets:
            written += await self._run_market(market, last_closed, now_ms)
            self._beat()
        return written

    async def _run_market(self, market: MarketRef, last_closed: int, now_ms: int) -> int:
        duration = self._timeframe.duration_ms
        async with self._sessions() as session:
            done = await latest_signal_time(
                session, market.market_id, self._timeframe, name=RULE_NAME, version=RULE_VERSION
            )
        if done is None:
            targets = [last_closed]
        else:
            targets = list(range(done + duration, last_closed + 1, duration))[: self._max_catch_up]
        written = 0
        for open_time in targets:
            stored = await self._process(market, open_time)
            self._beat()
            if stored:
                written += 1
                continue
            # The candle is not in the database. Wait for it, unless it has been missing for long.
            if now_ms - (open_time + duration) < self._skip_missing_after_ms:
                break
            log.warning("candle missing; skipped by the signal rule", asset=market.asset, open_time=open_time)
        return written

    async def _process(self, market: MarketRef, open_time: int) -> bool:
        """Fill the previous decision and evaluate this candle. False when the candle is missing."""
        timeframe, duration = self._timeframe, self._timeframe.duration_ms
        async with self._sessions() as session, session.begin():
            bars = await recent_bars(
                session, market.market_id, timeframe, until_ms=open_time, limit=self._history
            )
            if not bars or bars[-1].open_time != open_time:
                return False
            evaluation = evaluate_series(bars, self._params)[-1]
            if evaluation is None:
                log.warning("not enough candles for the signal rule", asset=market.asset, candles=len(bars))
                return False
            inserted = await insert_signal(
                session,
                market_id=market.market_id,
                timeframe=timeframe,
                name=RULE_NAME,
                version=RULE_VERSION,
                params_hash=self._params.params_hash,
                evaluation=evaluation,
                shadow=self._shadow,
            )
            if not inserted:
                return True  # evaluated before; its fill was applied in that transaction
            await self._apply_previous(session, market, open_time - duration, bars[-1].open, open_time)
        log.info(
            "signal evaluated",
            asset=market.asset,
            open_time=open_time,
            action=evaluation.action.value,
            rsi=round(evaluation.rsi, 2),
            shadow=self._shadow,
        )
        return True

    async def _apply_previous(
        self, session: AsyncSession, market: MarketRef, previous_time: int, open_price: float, open_time: int
    ) -> None:
        direction = await signal_direction_at(
            session, market.market_id, self._timeframe, previous_time, name=RULE_NAME, version=RULE_VERSION
        )
        previous = ACTIONS.get(direction) if direction is not None else None
        trade = await open_paper_trade(
            session, market.market_id, rule_name=RULE_NAME, rule_version=RULE_VERSION
        )
        fill = fill_for(previous, holding=trade is not None)
        if fill is Fill.ENTER:
            session.add(
                new_paper_trade(
                    market_id=market.market_id,
                    asset_symbol=market.asset,
                    timeframe=self._timeframe,
                    rule_name=RULE_NAME,
                    rule_version=RULE_VERSION,
                    params_hash=self._params.params_hash,
                    cost_model=self._costs.name,
                    entry_signal_time=previous_time,
                    entry_time=open_time,
                    entry_price=open_price,
                )
            )
            log.info("paper trade opened", asset=market.asset, price=open_price, shadow=self._shadow)
        elif fill is Fill.EXIT and trade is not None:
            entry_time = dt_to_ms(trade.entry_time)
            held = await load_bars(
                session, market.market_id, self._timeframe, start_ms=entry_time, end_ms=open_time
            )
            closed = close_position(
                OpenPosition(dt_to_ms(trade.entry_signal_time), entry_time, trade.entry_price),
                exit_signal_time=previous_time,
                exit_time=open_time,
                exit_price=open_price,
                exit_reason="signal",
                held=held,
                costs=self._costs,
            )
            close_paper_trade(trade, closed)
            log.info(
                "paper trade closed",
                asset=market.asset,
                ret_net=round(closed.ret_net, 5),
                candles_held=closed.candles_held,
                shadow=self._shadow,
            )

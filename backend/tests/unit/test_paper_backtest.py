"""Backtest of risk_overlay_v1 (app/paper/backtest.py) on synthetic candles (BLUEPRINT.md §6, §9, §13).

Every path is a list of 4h opens: candle i opens at path[i] and closes at path[i + 1], and the 1d candles are
the daily aggregates of the 4h candles. Paths start 300 days before START, so the warm-up of 300 daily (and
300 4h) candles exists. Up candles have their high 0.2% above the close and their low 0.1% below the open;
down candles the other way round, so neighbouring highs and lows never tie.

- STEADY: BTC and ETH rise 0.05% and 0.08% per 4h, SOL (a benchmark-only asset) 0.03%; USDT/IDR rises by one
  rupiah per hour. risk_overlay_v1 never exits.
- V: BTC rises 0.05% per 4h; the candle that opens 24 h after START falls 15%, the next six rise 5% each, then
  0.05% again. X2 exits at the close of the falling candle (START + 28 h) and N re-enters 24 h later.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal, localcontext

import pytest

from app.market.timeframes import Timeframe
from app.paper import backtest, metrics
from app.paper.accounts import AJAIB_COSTS, buy_with_cash, liquidation_value, market_value
from app.paper.backtest import (
    IDR,
    LABEL,
    USDT,
    BacktestDataError,
    BacktestResult,
    peak_window_effects,
    report_markdown,
    simulate,
)
from app.paper.config import RunConfig
from app.paper.features import Series
from app.paper.prices import mid_price, to_decimal
from app.repositories.market import dt_to_ms
from app.ta.bars import Bar

H4 = timedelta(hours=4)
HOUR_MS = 3_600_000
H4_MS = 4 * HOUR_MS
START = datetime(2026, 3, 1, tzinfo=UTC)
WARM_DAYS = 300
WICK = 0.002
CONFIG = RunConfig()
CENT = Decimal("0.01")
FEE, SLIPPAGE, TAX = Decimal("0.003"), Decimal("0.001"), Decimal("0.0021")
with localcontext(prec=60):
    KEEP = (1 - SLIPPAGE) * (1 - FEE - TAX) / ((1 + SLIPPAGE) * (1 + FEE))  # round trip at an unchanged price
    BOUGHT = 1 / ((1 + SLIPPAGE) * (1 + FEE))  # market value per rupiah right after a buy
CRASH = START + timedelta(hours=24)  # open of the falling candle
EXIT = CRASH + H4  # its close: the X2 decision
REENTRY = EXIT + timedelta(hours=24)

Paths = dict[str, dict[Timeframe, Series]]


# --- synthetic candles ------------------------------------------------------------------------------------


def candle(open_time: int, open_: float, close: float) -> Bar:
    if close >= open_:
        return Bar(open_time, open_, close * (1 + WICK), open_ * (1 - WICK / 2), close)
    return Bar(open_time, open_, open_ * (1 + WICK / 2), close * (1 - WICK), close)


def series_from(
    path: Sequence[float], *, first: datetime | None = None, daily: bool = True
) -> dict[Timeframe, Series]:
    """4h candles from ``path`` (the first opens at ``first``, by default 300 days before START) and their
    daily aggregates."""
    first_ms = dt_to_ms(first or START - timedelta(days=WARM_DAYS))
    four = [candle(first_ms + i * H4_MS, path[i], path[i + 1]) for i in range(len(path) - 1)]
    found: dict[Timeframe, Series] = {Timeframe.H4: Series(Timeframe.H4, four, [1000.0] * len(four))}
    if daily:
        days = []
        for d in range(len(four) // 6):
            group = four[d * 6 : d * 6 + 6]
            high, low = max(b.high for b in group), min(b.low for b in group)
            days.append(Bar(group[0].open_time, group[0].open, high, low, group[-1].close))
        found[Timeframe.D1] = Series(Timeframe.D1, days, [6000.0] * len(days))
    return found


def steady_path(base: float, growth: float, days: int, *, warm_days: int = WARM_DAYS) -> list[float]:
    return [base * growth**i for i in range((warm_days + days) * 6 + 1)]


def v_path(days: int) -> list[float]:
    """The V path: candle k (k = 0 opens at START) ends at path[k + 1 + warm-up]."""
    warm = WARM_DAYS * 6
    path = [100_000.0]
    for i in range(1, (WARM_DAYS + days) * 6 + 1):
        k = i - 1 - warm
        if k == 6:
            step = 0.85
        elif 7 <= k <= 12:
            step = 1.05
        else:
            step = 1.0005
        path.append(path[-1] * step)
    return path


def bar_at(series: Mapping[Timeframe, Series], moment: datetime) -> Bar:
    ms = dt_to_ms(moment)
    return next(bar for bar in series[Timeframe.H4].bars if bar.open_time == ms)


def hourly_rates(end: datetime, rate: float | None = None, *, step: float = 1.0) -> dict[int, float]:
    """USDT/IDR per hour from START to ``end``: ``rate`` throughout, or 16,000 rising by ``step`` an hour."""
    hours = int((end - START) / timedelta(hours=1))
    return {
        dt_to_ms(START) + h * HOUR_MS: rate if rate is not None else 16_000.0 + step * h
        for h in range(hours + 1)
    }


def without(series: Series, *moments: datetime) -> Series:
    drop = {dt_to_ms(moment) for moment in moments}
    keep = [i for i, bar in enumerate(series.bars) if bar.open_time not in drop]
    return Series(series.timeframe, [series.bars[i] for i in keep], [series.volumes[i] for i in keep])


def before(series: Series, moment: datetime) -> Series:
    """The candles of ``series`` that open before ``moment``."""
    cut = dt_to_ms(moment)
    keep = [i for i, bar in enumerate(series.bars) if bar.open_time < cut]
    return Series(series.timeframe, [series.bars[i] for i in keep], [series.volumes[i] for i in keep])


# --- fixtures ---------------------------------------------------------------------------------------------

STEADY_END = START + timedelta(days=4)
V_END = START + timedelta(days=4)


@pytest.fixture(scope="module")
def steady() -> Paths:
    return {
        "BTC": series_from(steady_path(100_000.0, 1.0005, 5)),
        "ETH": series_from(steady_path(3_000.0, 1.0008, 5)),
        # Benchmark-only: 4h candles of the period, no warm-up and no daily candles.
        "SOL": series_from(steady_path(150.0, 1.0003, 5, warm_days=0), first=START, daily=False),
    }


@pytest.fixture(scope="module")
def steady_fx() -> dict[int, float]:
    return hourly_rates(STEADY_END)


@pytest.fixture(scope="module")
def steady_run(steady: Paths, steady_fx: dict[int, float]) -> tuple[BacktestResult, list[datetime]]:
    days: list[datetime] = []
    result = simulate(
        steady,
        assets=("BTC", "ETH"),
        start=START,
        end=STEADY_END,
        config=CONFIG,
        fx=steady_fx,
        progress=days.append,
    )
    return result, days


@pytest.fixture(scope="module")
def steady_result(steady_run: tuple[BacktestResult, list[datetime]]) -> BacktestResult:
    return steady_run[0]


@pytest.fixture(scope="module")
def v_series() -> Paths:
    return {"BTC": series_from(v_path(5))}  # one day more than V_END: later candles are ignored


@pytest.fixture(scope="module")
def v_idr(v_series: Paths) -> BacktestResult:
    return simulate(
        v_series, assets=("BTC",), start=START, end=V_END, config=CONFIG, fx=hourly_rates(V_END, 16_000.0)
    )


@pytest.fixture(scope="module")
def v_usdt(v_series: Paths) -> BacktestResult:
    return simulate(v_series, assets=("BTC",), start=START, end=V_END, config=CONFIG)


# --- steady uptrend and benchmarks --------------------------------------------------------------------------


def test_a_steady_uptrend_never_exits_and_equals_the_equal_weight_benchmark(
    steady_result: BacktestResult,
) -> None:
    result = steady_result
    assert len(result.decisions) == 2 * 23  # 4h closes strictly between START and START + 4 days
    assert {(d.action, d.reasons[0]) for d in result.decisions} == {("hold", "hold")}
    utama, ew = result.account("utama"), result.account("bh_ew5")
    assert utama.marks == ew.marks
    assert [f.fill for f in utama.fills] == [f.fill for f in ew.fills]
    assert all(f.initial for f in utama.fills)
    assert utama.total_return == ew.total_return
    assert [(s.asset, s.difference, s.strategy_fills) for s in result.sleeves] == [
        ("BTC", Decimal("0.00"), 0),
        ("ETH", Decimal("0.00"), 0),
    ]
    assert result.exits == ()
    assert utama.trades.count == 0
    assert len(utama.open_legs) == 2


def test_accounts_are_the_live_plan_and_a_benchmark_without_data_is_left_out(
    steady_run: tuple[BacktestResult, list[datetime]],
) -> None:
    result, days = steady_run
    assert [a.code for a in result.accounts] == ["utama", "bh_ew5", "bh_btc", "bh_eth", "bh_sol", "kas"]
    assert result.benchmarks_missing == ("BNB", "XRP")
    assert {s.asset: s.initial_cash for s in result.account("utama").sleeves} == {
        "BTC": Decimal("250000.00"),
        "ETH": Decimal("250000.00"),
    }
    assert all(a.initial == Decimal("500000.00") for a in result.accounts)
    assert result.currency == IDR
    # 300 warm-up candles each; daily candles up to the one that closed before the last decision.
    assert result.candles == {"BTC:1d": 303, "BTC:4h": 324, "ETH:1d": 303, "ETH:4h": 324, "SOL:4h": 24}
    assert result.fx_rates == 25  # every 4h boundary from START to the end
    assert days == [START + timedelta(days=d) for d in range(5)]


def test_every_buy_and_hold_benchmark_matches_its_closed_form(
    steady_result: BacktestResult, steady: Paths, steady_fx: dict[int, float]
) -> None:
    def rate(moment: datetime) -> Decimal:
        return to_decimal(steady_fx[dt_to_ms(moment)])

    def fill_mid(asset: str, moment: datetime) -> Decimal:
        return mid_price(to_decimal(bar_at(steady[asset], moment).open), rate(moment))

    def mark_mid(asset: str, moment: datetime) -> Decimal:
        return mid_price(to_decimal(bar_at(steady[asset], moment - H4).close), rate(moment))

    checked = 0
    for code in ("bh_ew5", "bh_btc", "bh_eth", "bh_sol"):
        account = steady_result.account(code)
        quantities = {}
        for sleeve in account.sleeves:
            p0, p1 = fill_mid(sleeve.asset, START), mark_mid(sleeve.asset, STEADY_END)
            quantity = buy_with_cash(sleeve.initial_cash, p0, AJAIB_COSTS).quantity
            quantities[sleeve.asset] = quantity
            assert (sleeve.cash, sleeve.quantity) == (Decimal("0.00"), quantity)
            assert sleeve.liquidation_value == liquidation_value(quantity, p1, AJAIB_COSTS)
            with localcontext(prec=60):
                # Closed form: cash x (P1 / P0) x (1 - s)(1 - f - t) / ((1 + s)(1 + f)), to rounding.
                assert abs(sleeve.liquidation_value - sleeve.initial_cash * p1 / p0 * KEEP) <= Decimal("0.02")
                assert abs(sleeve.market_value - sleeve.initial_cash * p1 / p0 * BOUGHT) <= CENT
            checked += 1
        assert account.marks[0].market_value == account.marks[0].liquidation_value == Decimal("500000.00")
        for mark in account.marks[1:]:
            mids = {asset: mark_mid(asset, mark.time) for asset in quantities}
            assert mark.cash == Decimal("0.00")
            assert mark.market_value == sum(market_value(q, mids[a]) for a, q in quantities.items())
            assert mark.liquidation_value == sum(
                liquidation_value(q, mids[a], AJAIB_COSTS) for a, q in quantities.items()
            )
        final = sum((s.liquidation_value for s in account.sleeves), Decimal(0))
        assert account.final.liquidation_value == final
        assert account.total_return == float((final - Decimal("500000.00")) / Decimal("500000.00"))
        assert account.pnl == final - Decimal("500000.00")
    assert checked == 5

    cash = steady_result.account("kas")
    assert {(m.cash, m.market_value, m.liquidation_value) for m in cash.marks} == {
        (Decimal("500000.00"),) * 3
    }
    assert (cash.total_return, cash.sharpe, cash.fills) == (0.0, None, ())
    assert cash.drawdown_daily is not None
    assert cash.drawdown_daily.max_drawdown == 0.0


def test_values_at_midnight_drive_the_metrics_and_four_days_give_no_sharpe(
    steady_result: BacktestResult,
) -> None:
    utama = steady_result.account("utama")
    midnights = [m for m in utama.marks if m.time.hour == 0]
    assert [m.time for m in midnights] == [START + timedelta(days=d) for d in range(5)]
    assert utama.daily_returns == 4
    assert (utama.sharpe, utama.sharpe_interval) == (None, None)  # fewer than 20 daily returns
    assert len(utama.marks) == 25
    assert utama.costs.fills == 2
    assert utama.costs.tax == Decimal("0.00")  # buys pay no sell tax
    assert utama.strategy_costs.fills == 0


# --- crash: X2, its fill and costs, re-entry --------------------------------------------------------------


def test_a_crash_exits_with_x2_at_the_close_of_the_falling_candle(
    v_idr: BacktestResult, v_series: Paths
) -> None:
    btc = v_series["BTC"]
    decisions = v_idr.decisions
    assert [d.action for d in decisions if d.time < EXIT] == ["hold"] * 6
    exit_decision = next(d for d in decisions if d.time == EXIT)
    assert exit_decision.action == "exit"
    assert exit_decision.reasons[:2] == ("X2", "X2 2/2")
    inputs = exit_decision.inputs
    crashed = bar_at(btc, CRASH)
    assert inputs["close_4h"] == crashed.close == crashed.open * 0.85
    assert inputs["max_close_since_entry"] == crashed.open  # the close before the fall
    assert inputs["trend_4h"] == "down"
    assert inputs["close_4h"] <= inputs["max_close_since_entry"] - 3 * inputs["atr_4h"]

    utama = v_idr.account("utama")
    initial, sale = utama.fills[0], utama.fills[1]
    assert (sale.fill.side, sale.time, sale.decision_time, sale.reasons[0]) == ("sell", EXIT, EXIT, "X2")
    assert sale.price_usdt == to_decimal(bar_at(btc, EXIT).open) == to_decimal(crashed.close)
    assert sale.usdt_idr == Decimal("16000.0")
    quantity = initial.fill.quantity
    with localcontext(prec=60):
        mid = (to_decimal(bar_at(btc, EXIT).open) * 16_000).quantize(Decimal("1e-10"), ROUND_HALF_EVEN)
        gross = (quantity * mid * (1 - SLIPPAGE)).quantize(CENT, ROUND_HALF_EVEN)
        fee = (gross * FEE).quantize(CENT, ROUND_HALF_EVEN)
        tax = (gross * TAX).quantize(CENT, ROUND_HALF_EVEN)
        slippage = (quantity * mid * SLIPPAGE).quantize(CENT, ROUND_HALF_EVEN)
    fill = sale.fill
    assert (fill.quantity, fill.mid_price_idr) == (quantity, mid)
    assert (fill.gross_idr, fill.fee_idr, fill.tax_idr, fill.slippage_idr) == (gross, fee, tax, slippage)
    assert fill.cash_idr == sale.cash_after == gross - fee - tax
    assert sale.cash_before == Decimal("0.00")
    assert utama.strategy_costs.fills == 2  # the exit and the re-entry


def test_the_re_entry_comes_24_hours_after_the_exit_and_is_flagged(
    v_idr: BacktestResult, v_series: Paths
) -> None:
    moves = [
        (d.time, d.action, d.reasons[0], d.at_24h_boundary) for d in v_idr.decisions if d.action != "hold"
    ]
    assert moves == [(EXIT, "exit", "X2", False), (REENTRY, "enter", "N", True)]
    waits = [d for d in v_idr.decisions if EXIT < d.time < REENTRY]
    assert all(d.reasons[0] == "wait" for d in waits)
    assert "N blocked: cooldown" in waits[-1].reasons  # 20 h after the exit the rule held but had to wait
    utama = v_idr.account("utama")
    sale, entry = utama.fills[1], utama.fills[2]
    mid = mid_price(to_decimal(bar_at(v_series["BTC"], REENTRY).open), Decimal("16000.0"))
    assert entry.fill == buy_with_cash(sale.cash_after, mid, AJAIB_COSTS)
    assert entry.risk is not None
    assert entry.risk > 0
    assert (len(utama.round_trips), len(utama.open_legs)) == (1, 1)
    trip = utama.round_trips[0]
    # The closed round trip is the initial allocation, which has no 1R.
    assert (trip.entry_time, trip.exit_time, trip.r_multiple) == (START, EXIT, None)
    assert trip.pnl_idr == sale.fill.cash_idr - Decimal("500000.00")
    (review,) = v_idr.exits
    assert (review.asset, review.exit_time, review.reasons[0]) == ("BTC", EXIT, "X2")
    expected = float(review.later_prices["24h"] or 0) / float(review.exit_price) - 1
    assert review.changes["24h"] == pytest.approx(expected, rel=1e-12)
    assert review.changes["7d"] is None  # after the end of the period


def test_no_decision_reads_a_candle_after_its_time(v_idr: BacktestResult) -> None:
    for decision in v_idr.decisions:
        # The newest candle a decision reads is the 4h candle that closed 1 ms before the decision time.
        assert decision.data_cutoff == decision.time - timedelta(milliseconds=1)
    for account in v_idr.accounts:
        assert all(fill.time == fill.decision_time for fill in account.fills)
        assert account.marks[0].time == START
        assert account.marks[0].liquidation_value == Decimal("500000.00")  # before the initial buy


def test_results_up_to_t_do_not_change_when_later_candles_are_appended(
    v_idr: BacktestResult, v_series: Paths
) -> None:
    cut = START + timedelta(days=3)
    btc = v_series["BTC"]
    truncated = {"BTC": {tf: before(series, cut) for tf, series in btc.items()}}
    short = simulate(
        truncated, assets=("BTC",), start=START, end=cut, config=CONFIG, fx=hourly_rates(cut, 16_000.0)
    )
    assert {d.action for d in short.decisions} == {"hold", "exit", "enter"}
    assert short.decisions == tuple(d for d in v_idr.decisions if d.time < cut)
    for account in short.accounts:
        longer = v_idr.account(account.code)
        assert account.fills == tuple(f for f in longer.fills if f.time < cut)
        assert account.marks == tuple(m for m in longer.marks if m.time <= cut)
    assert short.candles["BTC:4h"] == 300 + 18
    assert v_idr.candles["BTC:4h"] == 300 + 24  # the candles after the end were ignored


# --- currencies -------------------------------------------------------------------------------------------


def test_usdt_and_idr_modes_give_the_same_decisions_and_returns(
    v_idr: BacktestResult, v_usdt: BacktestResult
) -> None:
    assert (v_idr.currency, v_usdt.currency) == (IDR, USDT)
    assert (v_idr.fx_rates, v_usdt.fx_rates) == (25, 0)
    assert v_idr.decisions == v_usdt.decisions
    assert v_idr.dataset_hash != v_usdt.dataset_hash  # the rates are part of the data
    assert v_idr.volume_sha256 == v_usdt.volume_sha256
    for idr_account in v_idr.accounts:
        usdt_account = v_usdt.account(idr_account.code)
        assert idr_account.total_return == pytest.approx(usdt_account.total_return, abs=1e-6)
        assert [f.price_usdt for f in idr_account.fills] == [f.price_usdt for f in usdt_account.fills]
        assert {f.usdt_idr for f in idr_account.fills} <= {Decimal("16000.0")}
        assert {f.usdt_idr for f in usdt_account.fills} <= {Decimal(1)}
    idr_text, usdt_text = report_markdown(v_idr), report_markdown(v_usdt)
    assert "Mata uang: IDR" in idr_text
    assert "Rp500.000" in idr_text
    assert "Mata uang: USDT" in usdt_text
    assert "500.000,00 USDT" in usdt_text
    assert "**Mode USDT.**" in usdt_text
    assert "**Mode USDT.**" not in idr_text


def test_a_rising_usdt_idr_rate_adds_its_change_to_the_idr_returns(
    v_series: Paths, v_usdt: BacktestResult
) -> None:
    fx = hourly_rates(V_END, step=16.0)  # 16,000 rising to 17,536 (+9.6%)
    result = simulate(v_series, assets=("BTC",), start=START, end=V_END, config=CONFIG, fx=fx)
    assert result.decisions == v_usdt.decisions
    change = fx[dt_to_ms(V_END)] / fx[dt_to_ms(START)]
    held = result.account("bh_btc").total_return
    assert 1 + held == pytest.approx((1 + v_usdt.account("bh_btc").total_return) * change, rel=1e-6)
    sale = result.account("utama").fills[1]
    assert sale.usdt_idr == to_decimal(fx[dt_to_ms(EXIT)])


# --- data checks ------------------------------------------------------------------------------------------

SHORT_END = START + timedelta(days=2)


def short_btc() -> dict[Timeframe, Series]:
    return series_from(steady_path(100_000.0, 1.0005, 2))


def refused(series: Paths, *, fx: dict[int, float] | None = None, end: datetime = SHORT_END) -> list[str]:
    with pytest.raises(BacktestDataError) as caught:
        simulate(series, assets=("BTC",), start=START, end=end, config=CONFIG, fx=fx)
    return list(caught.value.problems)


def test_a_missing_4h_candle_inside_the_period_is_refused() -> None:
    btc = short_btc()
    gap = START + timedelta(hours=20)
    problems = refused({"BTC": {**btc, Timeframe.H4: without(btc[Timeframe.H4], gap)}})
    assert problems == [
        "BTC 4h: 1 gaps, 311 of 312 candles; first gap after 2026-03-01 16:00 UTC",
    ]


def test_a_short_warm_up_is_refused() -> None:
    btc = short_btc()
    first_needed = START - 300 * H4
    late = {Timeframe.H4: without(btc[Timeframe.H4], first_needed), Timeframe.D1: btc[Timeframe.D1]}
    (problem,) = refused({"BTC": late})
    assert problem.startswith(
        "BTC 4h: candles from 2026-01-10 04:00 UTC to 2026-03-02 20:00 UTC; needed from"
    )
    assert "2026-01-10 00:00 UTC" in problem


def test_a_gap_in_the_daily_warm_up_is_refused() -> None:
    btc = short_btc()
    problems = refused(
        {"BTC": {**btc, Timeframe.D1: without(btc[Timeframe.D1], START - timedelta(days=100))}}
    )
    assert problems == ["BTC 1d: 1 gaps, 300 of 301 candles; first gap after 2025-11-20 00:00 UTC"]


def test_missing_usdt_idr_rates_are_refused_with_a_hint_to_use_usdt_mode() -> None:
    fx = hourly_rates(SHORT_END, 16_000.0)
    del fx[dt_to_ms(START + timedelta(hours=8))]
    (problem,) = refused({"BTC": short_btc()}, fx=fx)
    assert problem.startswith("USDTIDR 1h: no open at 1 of the 13 4h boundaries")
    assert "first 2026-03-01 08:00 UTC" in problem
    assert "USDT mode (currency='USDT')" in problem


def test_a_benchmark_asset_with_gaps_is_refused_and_one_without_candles_is_left_out() -> None:
    btc = short_btc()
    sol = series_from(steady_path(150.0, 1.0003, 2, warm_days=0), first=START, daily=False)
    gappy = {Timeframe.H4: without(sol[Timeframe.H4], START + timedelta(hours=8))}
    assert refused({"BTC": btc, "SOL": gappy}) == [
        "SOL 4h: 1 gaps, 11 of 12 candles; first gap after 2026-03-01 04:00 UTC"
    ]
    end = START + timedelta(days=1)
    elsewhere = series_from(steady_path(150.0, 1.0003, 1, warm_days=0), first=START + timedelta(days=5))
    result = simulate({"BTC": btc, "SOL": elsewhere}, assets=("BTC",), start=START, end=end, config=CONFIG)
    assert result.benchmarks_missing == ("ETH", "SOL", "BNB", "XRP")
    assert [a.code for a in result.accounts] == ["utama", "bh_ew5", "bh_btc", "kas"]


def test_the_period_must_run_between_4h_closes() -> None:
    btc = {"BTC": short_btc()}
    with pytest.raises(ValueError, match="has no time zone"):
        simulate(btc, assets=("BTC",), start=START.replace(tzinfo=None), end=SHORT_END, config=CONFIG)
    with pytest.raises(ValueError, match="is not a 4h close"):
        simulate(btc, assets=("BTC",), start=START + timedelta(hours=1), end=SHORT_END, config=CONFIG)
    with pytest.raises(ValueError, match="end must be after start"):
        simulate(btc, assets=("BTC",), start=START, end=START, config=CONFIG)
    with pytest.raises(ValueError, match="decision_timeframe"):
        simulate(btc, assets=("BTC",), start=START, end=SHORT_END, config=RunConfig(decision_timeframe="1h"))
    with pytest.raises(ValueError, match="without repeats"):
        simulate(btc, assets=("BTC", "BTC"), start=START, end=SHORT_END, config=CONFIG)


# --- the 300-candle window of X2's peak, Sharpe -----------------------------------------------------------


def test_x2_sees_the_peak_only_inside_the_feature_window(monkeypatch: pytest.MonkeyPatch) -> None:
    """A spike in the candle that opens at START + 4 h stays the highest close since the entry. The live
    engine's window is 300 4h candles (50 days); a window of 60, the least the features accept, shows the
    same effect after 10 days."""
    monkeypatch.setattr(backtest, "LOOKBACK", 60)
    warm = WARM_DAYS * 6
    path = [100_000.0]
    for i in range(1, (WARM_DAYS + 20) * 6 + 1):
        k = i - 1 - warm
        step = {1: 1.03, 2: 1.0005 / 1.03}.get(k, 1.0005 if k < 1 else 1.0001)
        path.append(path[-1] * step)
    end = START + timedelta(days=20)
    result = simulate({"BTC": series_from(path)}, assets=("BTC",), start=START, end=end, config=CONFIG)
    assert {d.action for d in result.decisions} == {"hold"}
    spike, spike_closed = path[warm + 2], START + 2 * H4
    early = [d for d in result.decisions if d.time < START + timedelta(days=10)]
    assert all(d.peak_since_entry == d.inputs["max_close_since_entry"] for d in early)
    late = result.decisions[-1]
    assert late.peak_since_entry == spike
    assert late.inputs["max_close_since_entry"] < spike  # the spike has left the 60-candle window
    limited, missed = peak_window_effects(result)
    window_lower = [
        d for d in result.decisions if d.time >= spike_closed and d.inputs["max_close_since_entry"] < spike
    ]
    assert limited == len(window_lower) == 58  # from START + 10 days 8 h to the last decision, 4 h apart
    assert window_lower[0].time == spike_closed + 60 * H4
    assert missed == []  # the 4h trend never turned down
    text = report_markdown(result)
    assert f"Di backtest ini {limited} keputusan memakai titik tertinggi yang lebih rendah" in text

    utama = result.account("utama")
    liquid = [(m.time, m.liquidation_value) for m in utama.marks]
    returns = metrics.daily_returns(metrics.daily_values(liquid))
    assert len(returns) == utama.daily_returns == 20
    assert utama.sharpe is not None
    assert utama.sharpe == metrics.sharpe(returns, periods_per_year=365)
    assert utama.sharpe_interval == metrics.sharpe_interval(returns, periods_per_year=365)
    assert result.account("kas").sharpe is None


# --- report -----------------------------------------------------------------------------------------------


def test_the_report_is_labelled_everywhere_and_states_the_caveats(v_idr: BacktestResult) -> None:
    text = report_markdown(v_idr)
    lines = text.splitlines()
    assert lines[0] == f"# Backtest `risk_overlay_v1`: 2026-03-01 sampai 2026-03-05 ({LABEL})"
    headings = [line for line in lines if line.startswith("#")]
    assert len(headings) == 10
    assert all(line.endswith(f"({LABEL})") for line in headings)
    for value in (v_idr.dataset_hash, v_idr.volume_sha256, v_idr.code_sha256, v_idr.backtest_sha256):
        assert f"`{value}`" in text
    assert f"`{v_idr.config_sha256}`" in text
    for caveat in (
        "**Survivorship.**",
        "**In-sample.**",
        "**Biaya adalah asumsi.**",
        "**Penghitung 24 jam.**",
    ):
        assert caveat in text
    assert "1 keputusan di backtest ini terjadi tepat di batas itu" in text
    assert "Tidak ada keunggulan yang diklaim" in text
    assert "Round trip yang ditutup: 1 (kurang dari 100)." in text
    for code in ("utama", "bh_ew5", "bh_btc", "kas"):
        assert f"| `{code}` |" in text
    assert "| BTC | 2026-03-02 04:00 UTC | X2 |" in text
    assert "`bh_eth`, `bh_sol`, `bh_bnb`, `bh_xrp`" in text
    assert text.endswith("\n")
    assert not text.endswith("\n\n")

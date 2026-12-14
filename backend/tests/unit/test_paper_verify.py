"""Pure parts of the paper trading verification (app/paper/verify.py, BLUEPRINT.md §10 H1 to H4): minute
counting and gaps, the decision schedule, coverage statuses, result merging, and the sleeve replay and mark
recomputation of the accounting check on fills built with the real cost model."""

from __future__ import annotations

import json
import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from app.models import PaperEquity, PaperFill
from app.paper.accounts import (
    AJAIB_COSTS,
    Sleeve,
    apply,
    buy_with_cash,
    liquidation_value,
    market_value,
    sell_all,
)
from app.paper.prices import mid_price
from app.paper.verify import (
    LATE,
    MISSING,
    ON_TIME,
    PENDING,
    CheckResult,
    PricePoint,
    SleeveWalk,
    check_mark,
    coverage_summary,
    decision_status,
    expected_minutes,
    merge_results,
    minute_ceil,
    minute_completeness,
    minute_floor,
    on_schedule,
    schedule,
    stale_timeframes,
    walk_sleeve,
)

T0 = datetime(2026, 12, 19, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
H4 = timedelta(hours=4)
MAX_AGE = timedelta(minutes=15)
ASSET = "BTC"
START_CASH = Decimal("100000.00")
RATE = Decimal("16650.0")


# Minutes and gaps -----------------------------------------------------------------------------------------


def test_minute_floor_and_ceil() -> None:
    moment = T0 + timedelta(seconds=90)
    assert minute_floor(moment) == T0 + MINUTE
    assert minute_ceil(moment) == T0 + 2 * MINUTE
    assert minute_floor(T0) == minute_ceil(T0) == T0


@pytest.mark.parametrize(
    ("since", "until", "expected"),
    [
        (T0, T0 + HOUR, 60),
        (T0 + timedelta(seconds=30), T0 + HOUR, 59),  # the 00:00 candle opened before the window
        (T0, T0 + HOUR + timedelta(seconds=30), 60),  # the 01:00 candle has not closed yet
        (T0, T0 + timedelta(seconds=59), 0),
        (T0, T0, 0),
        (T0 + HOUR, T0, 0),
        (T0, T0 + timedelta(days=30), 43_200),
    ],
)
def test_expected_minutes(since: datetime, until: datetime, expected: int) -> None:
    assert expected_minutes(since, until) == expected
    assert minute_completeness(since, until, []).expected == expected


def test_complete_minutes_have_no_gap() -> None:
    minutes = [T0 + i * MINUTE for i in range(60)]
    found = minute_completeness(T0, T0 + HOUR, minutes)
    assert (found.expected, found.stored, found.gaps, found.longest_gap_minutes) == (60, 60, 0, 0)
    assert found.longest_gap_start is None
    assert found.pct == 100.0


def test_no_minutes_is_one_gap_over_the_whole_window() -> None:
    found = minute_completeness(T0, T0 + HOUR, [])
    assert (found.stored, found.gaps, found.longest_gap_minutes, found.longest_gap_start) == (0, 1, 60, T0)
    assert found.pct == 0.0


def test_gaps_at_the_start_in_the_middle_and_at_the_end() -> None:
    present = set(range(60)) - {0, 1} - set(range(20, 25)) - {58, 59}
    found = minute_completeness(T0, T0 + HOUR, [T0 + i * MINUTE for i in sorted(present)])
    assert (found.expected, found.stored, found.gaps) == (60, 51, 3)
    assert (found.longest_gap_minutes, found.longest_gap_start) == (5, T0 + 20 * MINUTE)
    assert found.pct == pytest.approx(85.0)


def test_the_first_of_two_equally_long_gaps_is_the_longest() -> None:
    present = set(range(30)) - {5, 6} - {10, 11}
    found = minute_completeness(T0, T0 + 30 * MINUTE, [T0 + i * MINUTE for i in present])
    assert (found.gaps, found.longest_gap_minutes, found.longest_gap_start) == (2, 2, T0 + 5 * MINUTE)


def test_minutes_outside_the_window_unaligned_or_repeated_are_ignored() -> None:
    minutes = [
        T0 - MINUTE,  # before the window
        T0,
        T0,  # repeated
        T0 + MINUTE + timedelta(seconds=1),  # not on a whole minute
        T0 + 2 * MINUTE,
        T0 + 10 * MINUTE,  # the window ends before it
    ]
    found = minute_completeness(T0, T0 + 3 * MINUTE, minutes)
    assert (found.expected, found.stored, found.gaps, found.longest_gap_minutes) == (3, 2, 1, 1)
    assert found.longest_gap_start == T0 + MINUTE


def test_an_empty_window_has_no_percentage() -> None:
    found = minute_completeness(T0 + HOUR, T0, [T0])
    assert (found.expected, found.stored, found.gaps, found.pct) == (0, 0, 0, None)
    assert found.as_json()["pct"] is None


def test_completeness_matches_a_brute_force_count() -> None:
    rng = random.Random(20261219)
    for _ in range(300):
        size = rng.randint(0, 120)
        share = rng.random()
        flags = [rng.random() < share for _ in range(size)]
        minutes = [T0 + i * MINUTE for i, present in enumerate(flags) if present]
        found = minute_completeness(T0, T0 + size * MINUTE, minutes)
        runs: list[tuple[int, int]] = []  # (length, start) of every run of missing minutes
        start: int | None = None
        for i, present in enumerate([*flags, True]):
            if not present and start is None:
                start = i
            elif present and start is not None:
                runs.append((i - start, start))
                start = None
        longest = max(runs, key=lambda run: run[0], default=(0, None))
        assert found.stored == sum(flags)
        assert found.gaps == len(runs)
        assert found.longest_gap_minutes == longest[0]
        expected_start = None if longest[1] is None else T0 + longest[1] * MINUTE
        assert found.longest_gap_start == expected_start


# Schedule and coverage ------------------------------------------------------------------------------------


def test_a_thirty_day_schedule_has_179_decision_times_after_t0() -> None:
    t_end = T0 + timedelta(days=30)
    times = schedule(T0, t_end, t_end + timedelta(days=1), H4)
    assert len(times) == 30 * 6 - 1  # T0 is the initial allocation; t_end closes the run
    assert times[0] == T0 + H4
    assert times[-1] == t_end - H4
    assert all(on_schedule(moment, T0, t_end, H4) for moment in times)


def test_the_schedule_stops_at_now() -> None:
    t_end = T0 + timedelta(days=30)
    assert schedule(T0, t_end, T0 + H4 - timedelta(seconds=1), H4) == []
    assert schedule(T0, t_end, T0 + H4, H4) == [T0 + H4]
    assert schedule(T0, t_end, T0 + 9 * HOUR, H4) == [T0 + H4, T0 + 2 * H4]
    assert schedule(T0, t_end, T0 - HOUR, H4) == []


def test_on_schedule() -> None:
    t_end = T0 + timedelta(days=1)
    assert on_schedule(T0 + H4, T0, t_end, H4)
    assert not on_schedule(T0, T0, t_end, H4)
    assert not on_schedule(T0 + H4 + timedelta(seconds=1), T0, t_end, H4)
    assert not on_schedule(t_end, T0, t_end, H4)


def decision(action: str, late_s: float = 5.0, reasons: tuple[str, ...] = ()) -> SimpleNamespace:
    return SimpleNamespace(action=action, late_s=late_s, reasons=list(reasons))


def test_decision_status() -> None:
    grace = timedelta(hours=1)
    moment = T0 + H4

    def status(found: Any, now: datetime) -> str:
        return decision_status(found, moment, now, grace=grace, late_after_s=900)

    assert status(decision("hold", late_s=900), moment) == ON_TIME
    assert status(decision("exit", late_s=901), moment) == LATE
    assert status(decision("skip", reasons=("superseded",)), moment) == "skip:superseded"
    assert (
        status(decision("skip", reasons=("data_missing", "latest_candle:4h")), moment) == "skip:data_missing"
    )
    assert status(decision("skip"), moment) == "skip:unknown"
    assert status(None, moment + grace - timedelta(seconds=1)) == PENDING
    assert status(None, moment + grace) == MISSING


def test_coverage_counts_on_time_decisions_of_the_due_ones() -> None:
    statuses = [ON_TIME] * 17 + [LATE, "skip:superseded", "skip:superseded", "skip:data_missing", MISSING]
    summary = coverage_summary([*statuses, PENDING])
    assert summary == {
        "scheduled": 23,
        "due": 22,
        "on_time": 17,
        "late": 1,
        "skipped": {"data_missing": 1, "superseded": 2},
        "missing": 1,
        "pending": 1,
        "coverage_pct": pytest.approx(17 / 22 * 100),
    }
    assert coverage_summary([])["coverage_pct"] is None
    assert coverage_summary([PENDING])["coverage_pct"] is None


# Results ------------------------------------------------------------------------------------------------


def test_merged_results_keep_every_problem_and_the_metrics_per_check() -> None:
    merged = merge_results(
        {
            "accounting": CheckResult(ok=True, metrics={"fills": 20}),
            "data": CheckResult(ok=False, problems=["candles_incomplete:BTCUSDT:98.958<99.5"], metrics={}),
            "coverage": CheckResult(ok=False, problems=["coverage_low:80.00<95.0", "decision_unscheduled:x"]),
        }
    )
    assert merged.ok is False
    assert merged.problems == [
        "candles_incomplete:BTCUSDT:98.958<99.5",
        "coverage_low:80.00<95.0",
        "decision_unscheduled:x",
    ]
    assert merged.metrics == {
        "accounting": {"fills": 20, "ok": True, "problems": 0},
        "data": {"ok": False, "problems": 1},
        "coverage": {"ok": False, "problems": 2},
    }
    assert merge_results({"a": CheckResult(ok=True), "b": CheckResult(ok=True)}).ok is True


def test_as_json_is_json_safe() -> None:
    result = CheckResult(
        ok=True,
        metrics={
            "cash": Decimal("1.50"),
            "at": T0,
            "nan": float("nan"),
            "items": (1, 2),
            "nested": {3: [T0]},
        },
    )
    data = result.as_json()
    assert json.loads(json.dumps(data, allow_nan=False)) == {
        "ok": True,
        "problems": [],
        "metrics": {
            "cash": "1.50",
            "at": T0.isoformat(),
            "nan": None,
            "items": [1, 2],
            "nested": {"3": [T0.isoformat()]},
        },
    }


def test_stale_timeframes() -> None:
    decision_time = T0 + H4
    latest = {
        "5m": decision_time - timedelta(minutes=5),
        "15m": decision_time - timedelta(minutes=15),
        "1h": decision_time - HOUR,
        "4h": T0,
        "1d": T0 - timedelta(days=1),
    }
    fresh = {tf: {"open_time": moment.isoformat()} for tf, moment in latest.items()}
    assert stale_timeframes({"timeframes": fresh}, decision_time) == []
    older = {**fresh, "1h": {"open_time": (decision_time - 2 * HOUR).isoformat()}, "5m": {"bars": 0}}
    assert stale_timeframes({"timeframes": older}, decision_time) == ["5m", "1h"]
    assert stale_timeframes({}, decision_time) == ["5m", "15m", "1h", "4h", "1d"]


# Sleeve replay --------------------------------------------------------------------------------------------


def trade(sleeve: Sleeve, side: str, price_usdt: Decimal, at: datetime) -> tuple[PaperFill, Sleeve]:
    """A fill row as the engine stores it, and the sleeve after it."""
    mid = mid_price(price_usdt, RATE)
    if side == "buy":
        fill = buy_with_cash(sleeve.cash_idr, mid, AJAIB_COSTS)
    else:
        fill = sell_all(sleeve.quantity, mid, AJAIB_COSTS)
    after = apply(sleeve, fill)
    row = PaperFill(
        asset=ASSET,
        side=fill.side,
        fill_time=at,
        price_usdt=price_usdt,
        usdt_idr=RATE,
        mid_price_idr=fill.mid_price_idr,
        fill_price_idr=fill.fill_price_idr,
        quantity=fill.quantity,
        gross_idr=fill.gross_idr,
        fee_idr=fill.fee_idr,
        tax_idr=fill.tax_idr,
        slippage_idr=fill.slippage_idr,
        cash_idr=fill.cash_idr,
        cash_before_idr=sleeve.cash_idr,
        cash_after_idr=after.cash_idr,
    )
    return row, after


def round_trip() -> tuple[list[PaperFill], list[Sleeve]]:
    """Buy at T0 + 1 minute, sell at T0 + 8 hours + 1 minute, buy again a day later."""
    start = Sleeve(ASSET, START_CASH)
    first, held = trade(start, "buy", Decimal("100000.5"), T0 + MINUTE)
    second, sold = trade(held, "sell", Decimal("95123.25"), T0 + 8 * HOUR + MINUTE)
    third, again = trade(sold, "buy", Decimal("97000"), T0 + 32 * HOUR + MINUTE)
    return [first, second, third], [start, held, sold, again]


def walk(rows: list[PaperFill]) -> SleeveWalk:
    return walk_sleeve(f"utama:{ASSET}", ASSET, "100000.00", rows, AJAIB_COSTS)


def test_a_clean_sleeve_replays_without_problems() -> None:
    rows, states = round_trip()
    found = walk(rows)
    assert found.problems == ()
    assert found.complete
    assert found.states == tuple(states)
    assert found.at(T0) == states[0]
    assert found.at(T0 + MINUTE) == states[0]  # a mark counts the fills strictly before it
    assert found.at(T0 + HOUR) == states[1]
    assert found.at(T0 + 9 * HOUR) == states[2]
    assert found.at(T0 + timedelta(days=3)) == states[3]
    assert [(p.minute, p.kind) for p in found.prices] == [(r.fill_time, "open") for r in rows]


def test_a_changed_amount_that_still_adds_up_breaks_the_cash_chain() -> None:
    rows, states = round_trip()
    rows[1].fee_idr -= Decimal("0.01")  # the sale still satisfies cash = gross - fee - tax
    rows[1].cash_idr += Decimal("0.01")
    when = f"utama:{ASSET}:{rows[1].fill_time.isoformat()}"
    replayed = states[2].cash_idr + Decimal("0.01")
    # accounts.replay accepts the sale: only the cash chain and the recomputed fill show the change.
    assert walk(rows[:2]).problems == (
        f"cash_after_mismatch:{when}:{states[2].cash_idr}!={replayed}",
        f"fill_mismatch:{when}:fee_idr,cash_idr",
    )
    # The buy after it spent the stored cash, which is no longer all of the replayed cash.
    found = walk(rows)
    assert found.problems[0].startswith(f"replay_failed:utama:{ASSET}:fill 2:")
    assert found.problems[1:] == walk(rows[:2]).problems


def test_a_fill_that_does_not_add_up_fails_the_replay() -> None:
    rows, _ = round_trip()
    rows[0].fee_idr += Decimal("0.01")  # a buy pays gross + fee: no longer true
    found = walk(rows)
    assert len(found.problems) == 1
    assert found.problems[0].startswith(f"replay_failed:utama:{ASSET}:{rows[0].fill_time.isoformat()}:")
    assert not found.complete
    assert found.at(T0) is not None
    assert found.at(T0 + HOUR) is None  # depends on the fill that failed


def test_a_buy_while_holding_fails_the_replay() -> None:
    rows, _ = round_trip()
    found = walk([rows[0], rows[2]])
    assert len(found.problems) == 1
    assert found.problems[0].startswith(f"replay_failed:utama:{ASSET}:fill 1:")
    assert len(found.states) == 2  # the start and the first buy
    assert found.at(T0 + 40 * HOUR) is None


def test_a_wrong_mid_price_and_an_invalid_start_are_reported() -> None:
    rows, _ = round_trip()
    rows[0].price_usdt += Decimal(1)
    found = walk(rows)
    assert found.problems == (f"fill_price_mismatch:utama:{ASSET}:{rows[0].fill_time.isoformat()}",)
    invalid = walk_sleeve("utama:BTC", ASSET, "a lot", rows, AJAIB_COSTS)
    assert invalid.problems == ("sleeve_invalid:utama:BTC:'a lot'",)
    assert invalid.at(T0) is None


# Marks ----------------------------------------------------------------------------------------------------


def engine_mark(
    sleeve: Sleeve, ts: datetime, price_usdt: Decimal, minute: datetime | None = None
) -> PaperEquity:
    """A mark of a one-sleeve account as the engine writes it (PaperEngine._mark_one)."""
    entry: dict[str, Any] = {"cash_idr": str(sleeve.cash_idr), "quantity": str(sleeve.quantity)}
    value = liquid = Decimal(0)
    if sleeve.holding:
        mid = mid_price(price_usdt, RATE)
        value = market_value(sleeve.quantity, mid)
        liquid = liquidation_value(sleeve.quantity, mid, AJAIB_COSTS)
        entry |= {
            "minute": (minute or ts - MINUTE).isoformat(),
            "price_usdt": str(price_usdt),
            "usdt_idr": str(RATE),
            "mid_idr": str(mid),
            "idx_idr": None,
            "value_idr": str(value),
            "liquidation_idr": str(liquid),
        }
    return PaperEquity(
        ts=ts,
        cash_idr=sleeve.cash_idr,
        market_value_idr=sleeve.cash_idr + value,
        liquidation_value_idr=sleeve.cash_idr + liquid,
        positions={ASSET: entry},
    )


def mark_problems(mark: PaperEquity, rows: list[PaperFill] | None = None) -> tuple[str, ...]:
    walks = {ASSET: walk(rows if rows is not None else round_trip()[0])}
    result = check_mark("utama", walks, Decimal("500000.00"), mark, AJAIB_COSTS, MAX_AGE)
    assert result.verified
    return result.problems


def test_marks_written_like_the_engine_recompute_exactly() -> None:
    _, states = round_trip()
    ts = T0 + 2 * HOUR
    price = Decimal("99000.75")
    mark = engine_mark(states[1], ts, price)
    walks = {ASSET: walk(round_trip()[0])}
    result = check_mark("utama", walks, Decimal("500000.00"), mark, AJAIB_COSTS, MAX_AGE)
    assert result.problems == ()
    assert result.prices == (PricePoint(ASSET, ts - MINUTE, "close", price, RATE, ts - MINUTE - MAX_AGE),)
    assert mark_problems(engine_mark(states[0], T0, price)) == ()  # before the first fill: cash only
    assert mark_problems(engine_mark(states[2], T0 + 9 * HOUR, price)) == ()  # after the sale
    older = engine_mark(states[1], ts, price, minute=ts - MINUTE - MAX_AGE)  # the oldest minute allowed
    assert mark_problems(older) == ()


def test_a_mark_with_a_wrong_value_is_reported() -> None:
    _, states = round_trip()
    ts = T0 + 2 * HOUR
    mark = engine_mark(states[1], ts, Decimal("99000.75"))
    mark.market_value_idr += Decimal("0.01")
    assert mark_problems(mark) == (f"mark_mismatch:utama:{ts.isoformat()}:market_value_idr",)


def test_a_mark_that_missed_a_fill_is_reported() -> None:
    _, states = round_trip()
    ts = T0 + 2 * HOUR
    # Written while the buy at T0 + 1 min was still pending (its candle late): cash only, no price.
    mark = engine_mark(states[0], ts, Decimal("99000.75"))
    fields = "cash_idr,BTC.cash_idr,BTC.quantity"
    assert mark_problems(mark) == (
        f"mark_price_missing:utama:{ts.isoformat()}:BTC",
        f"mark_mismatch:utama:{ts.isoformat()}:{fields}",
    )


def test_mark_prices_must_be_consistent_and_from_an_allowed_minute() -> None:
    _, states = round_trip()
    ts = T0 + 2 * HOUR
    label = f"utama:{ts.isoformat()}"
    too_old = engine_mark(states[1], ts, Decimal("99000.75"), minute=ts - MINUTE - MAX_AGE - MINUTE)
    assert mark_problems(too_old) == (f"mark_minute_invalid:{label}:BTC:{(ts - 17 * MINUTE).isoformat()}",)
    future = engine_mark(states[1], ts, Decimal("99000.75"), minute=ts)
    assert mark_problems(future) == (f"mark_minute_invalid:{label}:BTC:{ts.isoformat()}",)
    inconsistent = engine_mark(states[1], ts, Decimal("99000.75"))
    inconsistent.positions[ASSET]["price_usdt"] = "99000.76"
    assert mark_problems(inconsistent) == (f"mark_price_mismatch:{label}:BTC",)


def test_the_cash_account_is_worth_its_initial_cash() -> None:
    cash = Decimal("500000.00")
    mark = PaperEquity(ts=T0, cash_idr=cash, market_value_idr=cash, liquidation_value_idr=cash, positions={})
    assert check_mark("kas", {}, cash, mark, AJAIB_COSTS, MAX_AGE).problems == ()
    mark.liquidation_value_idr = Decimal("499999.99")
    mark.positions = {"BTC": {}}
    assert check_mark("kas", {}, cash, mark, AJAIB_COSTS, MAX_AGE).problems == (
        f"mark_positions_mismatch:kas:{T0.isoformat()}:BTC",
        f"mark_mismatch:kas:{T0.isoformat()}:liquidation_value_idr",
    )


def test_a_mark_after_a_failed_replay_is_not_verified() -> None:
    rows, states = round_trip()
    rows[0].fee_idr += Decimal("0.01")
    mark = engine_mark(states[1], T0 + 2 * HOUR, Decimal("99000.75"))
    result = check_mark("utama", {ASSET: walk(rows)}, Decimal("500000.00"), mark, AJAIB_COSTS, MAX_AGE)
    assert result.verified is False
    assert result.problems == ()

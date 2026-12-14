"""Service helpers: quiet hours, stable message IDs, the account plan and the decision schedule."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from decimal import Decimal

import pytest

from app.core.timefmt import WIB
from app.models import PaperRun
from app.paper.config import RunConfig
from app.paper.engine import account_plan, decision_times, next_minute
from app.services.paper import clock_time, event_id, in_quiet_hours

QUIET = (time(23, 0), time(6, 0))


@pytest.mark.parametrize(
    ("hour", "minute", "quiet"),
    [(22, 59, False), (23, 0, True), (2, 30, True), (5, 59, True), (6, 0, False), (12, 0, False)],
)
def test_quiet_hours_cross_midnight(hour: int, minute: int, quiet: bool) -> None:
    local = datetime(2026, 12, 20, hour, minute, tzinfo=WIB)
    assert in_quiet_hours(local, *QUIET) is quiet


def test_quiet_hours_within_one_day() -> None:
    assert in_quiet_hours(datetime(2026, 12, 20, 13, 0, tzinfo=WIB), time(12, 0), time(14, 0))
    assert not in_quiet_hours(datetime(2026, 12, 20, 14, 0, tzinfo=WIB), time(12, 0), time(14, 0))


def test_message_ids_are_stable() -> None:
    assert event_id("paper:trade:1") == event_id("paper:trade:1")
    assert event_id("paper:trade:1") != event_id("paper:trade:2")
    assert clock_time("07:05") == time(7, 5)


def test_account_plan_has_the_strategy_benchmarks_and_cash() -> None:
    run = PaperRun(assets=["BTC", "ETH", "XRP", "BNB", "SOL"])
    plan = {item["code"]: item for item in account_plan(run, RunConfig(assets=tuple(run.assets or [])))}
    assert list(plan) == ["utama", "bh_ew5", "bh_btc", "bh_eth", "bh_sol", "bh_bnb", "bh_xrp", "kas"]
    assert plan["utama"]["sleeves"] == {a: "100000.00" for a in ["BTC", "ETH", "XRP", "BNB", "SOL"]}
    assert plan["bh_sol"]["sleeves"] == {"SOL": "500000.00"}
    assert plan["kas"]["sleeves"] == {}


def test_equal_sleeves_always_add_up_to_the_capital() -> None:
    run = PaperRun(assets=["BTC", "ETH", "SOL"])
    sleeves = account_plan(run, RunConfig(assets=("BTC", "ETH", "SOL")))[0]["sleeves"]
    assert sum(Decimal(v) for v in sleeves.values()) == Decimal("500000.00")
    assert sleeves["SOL"] == "166666.68"


def test_schedule_and_fill_minute() -> None:
    t0 = datetime(2026, 12, 19, tzinfo=UTC)
    four = timedelta(hours=4)
    end = t0 + timedelta(days=1)
    assert decision_times(t0, t0 + timedelta(hours=9), end, four) == [t0 + four, t0 + 2 * four]
    # The run's end is not a decision time.
    assert decision_times(t0 + 5 * four, end + four, end, four) == []
    assert next_minute(t0 + timedelta(seconds=5)) == t0 + timedelta(minutes=1)
    assert next_minute(t0) == t0 + timedelta(minutes=1)

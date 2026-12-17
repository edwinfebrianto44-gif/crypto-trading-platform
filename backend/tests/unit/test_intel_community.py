"""M10 community runtime: pure helpers, the spike request and the orchestrator rule (never pushed)."""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from app.core.clock import FakeClock
from app.core.config import IntelSettings, NotifierSettings
from app.intel import community
from app.intel.community import (
    BUCKET,
    PriceInputs,
    atr_pct,
    close_at,
    return_pct,
    spike_event_id,
    spike_request,
)
from app.notifier.messages import NotificationCategory, NotificationKind, NotificationRequest, Priority
from app.orchestrator.decide import Action, classify, decide
from app.orchestrator.state import OrchestratorConfig, OrchestratorState
from app.repositories.community import HourCandle, ScoredBucket

T = datetime(2026, 12, 16, 3, 15, tzinfo=UTC)
ROW = ScoredBucket(
    bucket=T,
    asset_symbol="BTC",
    source="bluesky",
    mentions=40,
    unique_authors=31,
    baseline_mean=6.25,
    baseline_std=2.5,
    z=13.5,
)


def test_close_at_takes_the_newest_close_inside_the_tolerance() -> None:
    closes = [
        (T - timedelta(minutes=6), 1.0),
        (T - timedelta(minutes=2), 2.0),
        (T + timedelta(minutes=1), 9.0),
    ]
    assert close_at(closes, T) == 2.0
    assert close_at(closes, T - timedelta(minutes=3)) == 1.0  # 3 minutes old: inside the tolerance
    assert close_at(closes, T - timedelta(minutes=12)) is None  # the newest earlier close is 6 minutes old
    assert close_at([(T, 5.0)], T) == 5.0
    assert close_at([], T) is None


def test_return_pct() -> None:
    assert return_pct(100.0, 101.5) == pytest.approx(1.5)
    assert return_pct(100.0, 98.0) == pytest.approx(-2.0)
    assert return_pct(None, 1.0) is None
    assert return_pct(0.0, 1.0) is None


def test_atr_pct_is_wilder_atr14_in_percent_of_the_last_close() -> None:
    hours = [
        HourCandle(open_time=T - timedelta(hours=15 - i), high=101.0, low=99.0, close=100.0)
        for i in range(15)
    ]
    assert atr_pct(hours) == pytest.approx(2.0)  # every true range is 2
    assert atr_pct(hours[1:]) is None  # 14 candles give no ATR14
    assert atr_pct([replace(h, high=100.0, low=100.0) for h in hours]) == 0.0


def test_price_inputs_move_in_atr_units() -> None:
    assert PriceInputs(ret_1h_pct=-1.5, atr_pct_1h=0.5).move_atr == pytest.approx(-3.0)
    assert PriceInputs(ret_1h_pct=None, atr_pct_1h=0.5).move_atr is None
    assert PriceInputs(ret_1h_pct=1.0, atr_pct_1h=0.0).move_atr is None


def test_spike_event_id_is_deterministic_per_source_asset_and_bucket() -> None:
    assert spike_event_id("bluesky", "BTC", T) == spike_event_id("bluesky", "BTC", T)
    assert spike_event_id("bluesky", "BTC", T) != spike_event_id("bluesky", "ETH", T)
    assert spike_event_id("bluesky", "BTC", T) != spike_event_id("bluesky", "BTC", T + BUCKET)


def test_spike_request_fields() -> None:
    request = spike_request(ROW, PriceInputs(ret_1h_pct=0.2, atr_pct_1h=0.8), "attention_without_price")
    assert request.kind is NotificationKind.COMMUNITY_SPIKE
    assert request.category is NotificationCategory.NEWS
    assert request.priority is Priority.P3
    assert request.group_key == "community:BTC"
    assert request.dedupe_key == "community:BTC"
    assert (request.span_start, request.span_end) == (T, T + BUCKET)
    assert request.expires_at == T + BUCKET + timedelta(hours=24)
    assert request.holding_asset is None
    assert request.shadow is None
    assert request.data == {
        "asset": "BTC",
        "source": "bluesky",
        "bucket": T.isoformat(),
        "bucket_end": (T + BUCKET).isoformat(),
        "mentions": 40,
        "unique_authors": 31,
        "baseline_mean": 6.25,
        "baseline_std": 2.5,
        "z": 13.5,
        "ret_1h_pct": 0.2,
        "atr_pct_1h": 0.8,
        "price_move_atr": 0.25,
        "divergence": "attention_without_price",
    }
    unknown = spike_request(ROW, community.NO_PRICE, None)
    assert unknown.data["price_move_atr"] is None
    assert unknown.data["divergence"] is None
    # Round trip through the outbox payload.
    assert NotificationRequest.model_validate(request.model_dump(mode="json")) == request


def test_community_spike_is_never_pushed_nor_raised_to_p0_or_p1() -> None:
    """Property test: whatever the producer sets and whatever the settings, a community spike is not sent,
    held or aggregated as P0/P1 (the community never triggers P0/P1 on its own)."""
    rng = random.Random(10)
    base = spike_request(ROW, PriceInputs(ret_1h_pct=0.2, atr_pct_1h=0.8), "attention_without_price")
    now = T + timedelta(minutes=20)
    for _ in range(300):
        request = base.model_copy(
            update={
                "priority": rng.choice([None, *Priority]),
                "shadow": rng.choice([None, False, True]),
                "holding_asset": rng.choice([None, "BTC"]),
            }
        )
        settings = NotifierSettings(
            push_kinds=rng.choice(["", "community_spike", "community_spike,market_move"]),
            orchestrator_enabled=rng.choice([True, False]),
        )
        item = classify(
            request,
            event_id=spike_event_id("bluesky", "BTC", T),
            requested_at=now,
            holdings=frozenset({"BTC"}),
        )
        assert item.priority is Priority.P3
        decision = decide(
            item,
            OrchestratorState(recent=(), holdings=frozenset({"BTC"})),
            now=now + timedelta(hours=rng.choice([0, 3, 20])),  # also inside quiet hours (WIB)
            config=OrchestratorConfig.from_settings(settings),
        )
        assert decision.action in (Action.SUPPRESS, Action.EXPIRE)
        assert decision.priority not in (Priority.P0, Priority.P1)


async def test_community_step_does_nothing_while_jetstream_is_disabled() -> None:
    def explode() -> None:
        raise AssertionError("no session may be opened")

    settings = IntelSettings(jetstream_enabled=False)
    assert await community.community_step(explode, None, FakeClock(T), settings) == 0  # type: ignore[arg-type]

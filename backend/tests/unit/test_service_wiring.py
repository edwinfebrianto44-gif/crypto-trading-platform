"""M4-M11 runtime wiring (LEAD-INT-2): every new loop starts only with its switch, a failure in it is logged
and retried, and it is registered with the watchdog only while it runs."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, ClassVar, cast

import httpx
import pytest
from pydantic import SecretStr

from app.core.config import (
    BotSettings,
    IntelSettings,
    LlmSettings,
    NewsSettings,
    NotifierSettings,
    OpportunitySettings,
    ResearchSettings,
    RiskSettings,
    SignalSettings,
    TaSettings,
    UniverseSettings,
)
from app.notifier import report_c
from app.notifier.messages import NotificationKind, NotificationRequest
from app.notifier.templates import render
from app.portfolio import bot as portfolio_bot
from app.portfolio.parser import Trade
from app.services import analysis
from app.services import bot as bot_service
from app.services import news as news_service
from app.services import notifier as notifier_service
from app.telegram.router import BOT_COMMANDS, BotAction

NOW = datetime(2026, 12, 17, 1, 0, tzinfo=UTC)


class FakeWatchdog:
    def __init__(self) -> None:
        self.registered: dict[str, float] = {}
        self.beats: list[str] = []
        self.unregistered: list[str] = []

    def register(self, name: str, max_silence_s: float) -> None:
        self.registered[name] = max_silence_s

    def beat(self, name: str) -> None:
        self.beats.append(name)

    def unregister(self, name: str) -> None:
        self.unregistered.append(name)


class FakeSession:
    async def __aenter__(self) -> FakeSession:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def begin(self) -> FakeSession:
        return self


def context() -> Any:
    return SimpleNamespace(
        watchdog=FakeWatchdog(),
        stopping=asyncio.Event(),
        settings=SimpleNamespace(runtime=SimpleNamespace(watchdog_max_silence_s=300.0)),
        session_factory=FakeSession,
        redis=object(),
        publisher=object(),
        clock=SimpleNamespace(now=lambda: NOW),
        service_name="svc",
    )


def market(market_id: int, asset: str) -> Any:
    return SimpleNamespace(market_id=market_id, asset=asset)


# --------------------------------------------------------------------------- analysis


class FakeTa:
    instances: ClassVar[list[FakeTa]] = []

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.on_signals: Any = None
        self.timeframes: list[Any] = []
        self.markets: list[Any] = []
        FakeTa.instances.append(self)

    def set_markets(self, markets: Any) -> None:
        self.markets = list(markets)


class FakeOpportunities:
    instances: ClassVar[list[FakeOpportunities]] = []

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.markets: list[Any] = []
        FakeOpportunities.instances.append(self)

    def set_markets(self, markets: Any) -> None:
        self.markets = list(markets)

    async def signals_hook(self, market: Any, rows: Any) -> None:
        return None


LOOPS = (
    "_consume",
    "_publish_loop",
    "_signal_loop",
    "_ta_loop",
    "_outcome_loop",
    "_risk_loop",
    "_opportunity_loop",
    "_reload_loop",
)


def analysis_service(monkeypatch: pytest.MonkeyPatch, *, on: bool) -> tuple[Any, list[str]]:
    async def no_markets(session: Any, exchange: str) -> list[Any]:
        return [market(1, "BTC")]

    monkeypatch.setattr(analysis, "active_markets", no_markets)
    monkeypatch.setattr(analysis, "AlertEngine", lambda **kwargs: object())
    monkeypatch.setattr(analysis, "TaRunner", FakeTa)
    monkeypatch.setattr(analysis, "OpportunityRunner", FakeOpportunities)
    FakeTa.instances.clear()
    FakeOpportunities.instances.clear()
    service = analysis.AnalysisService(
        cast("Any", SimpleNamespace(shadow_mode=True, max_push_per_hour=3)),
        SignalSettings(enabled=on),
        TaSettings(enabled=on),
        research=ResearchSettings(outcomes_enabled=on),
        risk=RiskSettings(enabled=on),
        opportunity=OpportunitySettings(enabled=on),
        universe=UniverseSettings(enabled=on),
    )
    started: list[str] = []
    for name in LOOPS:

        async def loop(*args: Any, _name: str = name) -> None:
            started.append(_name)

        monkeypatch.setattr(service, name, loop)
    return service, started


async def test_analysis_with_every_switch_off_starts_only_the_alert_loops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, started = analysis_service(monkeypatch, on=False)
    await asyncio.wait_for(service.run(context()), timeout=10)
    assert sorted(started) == ["_consume", "_publish_loop"]
    assert FakeTa.instances == []
    assert FakeOpportunities.instances == []


async def test_analysis_with_every_switch_on_hooks_the_scanner_into_ta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, started = analysis_service(monkeypatch, on=True)
    await asyncio.wait_for(service.run(context()), timeout=10)
    assert sorted(started) == sorted(LOOPS)
    (ta,) = FakeTa.instances
    (opportunities,) = FakeOpportunities.instances
    assert ta.on_signals == opportunities.signals_hook
    assert [m.asset for m in opportunities.markets] == ["BTC"]
    assert opportunities.kwargs["producer"] == "analysis"


async def test_opportunity_loop_logs_a_failure_retries_and_unregisters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = context()
    calls: list[str] = []

    class Runner:
        async def lifecycle(self) -> int:
            calls.append("lifecycle")
            if len(calls) == 1:
                raise RuntimeError("database down")
            ctx.stopping.set()
            return 2

    monkeypatch.setattr(analysis, "OPPORTUNITY_LIFECYCLE_S", 0.01)
    service = analysis.AnalysisService(cast("Any", None))
    await asyncio.wait_for(service._opportunity_loop(ctx, cast("Any", Runner())), timeout=10)
    assert calls == ["lifecycle", "lifecycle"]
    assert ctx.watchdog.registered == {"opportunity_lifecycle": 300.0}
    assert ctx.watchdog.unregistered == ["opportunity_lifecycle"]


async def test_reload_loop_reloads_markets_only_when_the_version_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = context()
    versions: list[Any] = [RuntimeError("first read failed"), "v1", "v1", "v2", "v2"]
    reads: list[int] = []

    async def version(session: Any) -> str:
        value = versions.pop(0)
        if not versions:
            ctx.stopping.set()
        if isinstance(value, Exception):
            raise value
        return str(value)

    async def markets(session: Any, exchange: str) -> list[Any]:
        reads.append(1)
        if len(reads) == 1:
            return [market(1, "BTC")]
        return [market(1, "BTC"), market(2, "SOL")]

    monkeypatch.setattr(analysis, "watchlist_version", version)
    monkeypatch.setattr(analysis, "active_markets", markets)
    service = analysis.AnalysisService(cast("Any", None), universe=UniverseSettings(enabled=True))
    monkeypatch.setattr(service, "_universe", SimpleNamespace(enabled=True, reload_interval_s=0.01))
    ta, opportunities = FakeTa(), FakeOpportunities()
    await asyncio.wait_for(service._reload_loop(ctx, cast("Any", ta), cast("Any", opportunities)), timeout=10)
    # None (failed first read) -> v1: reload; v1 -> v1: none; v1 -> v2: reload; v2 -> v2: none.
    assert len(reads) == 2
    assert sorted(service._markets) == [1, 2]
    assert [m.asset for m in ta.markets] == ["BTC", "SOL"]
    assert [m.asset for m in opportunities.markets] == ["BTC", "SOL"]
    assert ctx.watchdog.registered == {"watchlist_reload": 300.0}
    assert ctx.watchdog.unregistered == ["watchlist_reload"]


# --------------------------------------------------------------------------- notifier


def notifier(enabled: bool) -> Any:
    return notifier_service.NotifierService(
        cast("Any", None), NotifierSettings(orchestrator_enabled=enabled, backup_offsite_dir="")
    )


@pytest.mark.parametrize("enabled", [True, False])
def test_source_outages_are_recorded_only_with_the_orchestrator(enabled: bool) -> None:
    monitors = notifier(enabled)._build_monitors(context(), cast("Any", None), cast("Any", None), 1)
    assert (monitors.sources._outages is not None) is enabled
    assert monitors.services._outages is None


async def test_portfolio_report_is_sent_once_due(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = context()
    events: list[str] = []
    due = [False, True]

    async def last_sent(session: Any) -> None:
        return None

    async def collect(session: Any, **kwargs: Any) -> dict[str, str]:
        events.append(f"collect snapshot={kwargs['snapshot']}")
        return {"report_date": "2026-12-17"}

    async def start(session: Any, **kwargs: Any) -> int:
        events.append(f"start {kwargs['job']} {kwargs['details']['report_date']}")
        return 7

    async def finish(session: Any, job_id: int, **kwargs: Any) -> None:
        events.append(f"finish {job_id} {kwargs['succeeded']}")

    monkeypatch.setattr(report_c, "report_c_due", lambda now, last, settings: due.pop(0))
    monkeypatch.setattr(report_c, "last_sent_date", last_sent)
    monkeypatch.setattr(report_c, "collect_portfolio_report", collect)
    monkeypatch.setattr(notifier_service, "start_job_run", start)
    monkeypatch.setattr(notifier_service, "finish_job_run", finish)
    service = notifier(True)

    async def notify(ctx: Any, request: Any) -> None:
        events.append(f"notify {request.kind.value} {request.dedupe_key}")

    monkeypatch.setattr(service, "_notify", notify)
    await service._maybe_send_portfolio_report(ctx)
    assert events == []
    await service._maybe_send_portfolio_report(ctx)
    assert events == [
        "collect snapshot=True",
        "start daily_portfolio_report 2026-12-17",
        "notify report_portfolio_daily report_c:2026-12-17",
        "finish 7 True",
    ]


async def test_portfolio_report_loop_survives_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = context()
    calls: list[int] = []

    async def attempt(ctx_: Any) -> None:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("redis down")
        ctx.stopping.set()

    monkeypatch.setattr(notifier_service, "STARTUP_NOTICE_DELAY_S", 0.0)
    monkeypatch.setattr(notifier_service, "REPORT_CHECK_INTERVAL_S", 0.01)
    service = notifier(True)
    monkeypatch.setattr(service, "_maybe_send_portfolio_report", attempt)
    await asyncio.wait_for(service._portfolio_report_loop(ctx), timeout=10)
    assert len(calls) == 2
    assert ctx.watchdog.registered == {"portfolio_report": 300.0}
    assert ctx.watchdog.unregistered == ["portfolio_report"]


# --------------------------------------------------------------------------- news


@pytest.mark.parametrize("jetstream", [False, True])
async def test_community_loop_starts_only_with_jetstream(
    monkeypatch: pytest.MonkeyPatch, jetstream: bool
) -> None:
    service = news_service.NewsService(
        NewsSettings(digest_enabled=False), IntelSettings(enabled=True, jetstream_enabled=jetstream)
    )
    started: list[str] = []

    async def intel(ctx: Any, settings: Any) -> None:
        started.append("intel")

    async def community(ctx: Any, settings: Any) -> None:
        started.append("community")

    monkeypatch.setattr(service, "_run_intel", intel)
    monkeypatch.setattr(service, "_run_community", community)
    await asyncio.wait_for(service.run(context()), timeout=10)
    assert sorted(started) == (["community", "intel"] if jetstream else ["intel"])


async def test_community_loop_failure_is_logged_and_unregistered(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.intel import community

    async def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(community, "run_community", broken)
    ctx = context()
    service = news_service.NewsService(
        NewsSettings(digest_enabled=False), IntelSettings(jetstream_enabled=True)
    )
    await asyncio.wait_for(service._run_community(ctx, IntelSettings(jetstream_enabled=True)), timeout=10)
    assert ctx.watchdog.registered == {community.COMMUNITY_LOOP: community.LOOP_SILENCE_S}
    assert ctx.watchdog.unregistered == [community.COMMUNITY_LOOP]


async def test_intel_runner_gets_the_publisher_and_the_llm_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.intel import config as intel_config
    from app.intel import runner as intel_runner

    captured: dict[str, Any] = {}

    class Runner:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            captured.update(kwargs)

        def loops(self) -> dict[str, float]:
            return {"intel_feeds": 900.0}

        async def run(self, stop: asyncio.Event) -> None:
            return None

    monkeypatch.setattr(intel_runner, "IntelRunner", Runner)
    monkeypatch.setattr(intel_config, "load_intel_config", lambda settings: None)
    llm = LlmSettings(api_key=None)
    ctx = context()
    service = news_service.NewsService(NewsSettings(digest_enabled=False), IntelSettings(), llm)
    await asyncio.wait_for(service._run_intel(ctx, IntelSettings()), timeout=10)
    assert captured["publisher"] is ctx.publisher
    assert captured["llm_settings"] is llm
    assert ctx.watchdog.unregistered == ["intel_feeds"]


# --------------------------------------------------------------------------- bot service


def bot(*, fallback: bool, key: str | None, universe: bool | None) -> Any:
    return bot_service.BotService(
        cast("Any", None),
        BotSettings(nl_llm_fallback=fallback),
        cast("Any", SimpleNamespace(samples_days=5)),
        llm=LlmSettings(api_key=SecretStr(key) if key else None),
        universe=None if universe is None else UniverseSettings(enabled=universe),
    )


@pytest.mark.parametrize(("fallback", "key"), [(False, "k"), (True, None), (False, None)])
async def test_llm_fallback_is_off_without_the_flag_and_a_key(fallback: bool, key: str | None) -> None:
    async with httpx.AsyncClient() as http:
        assert bot(fallback=fallback, key=key, universe=None)._nl_fallback(context(), http) is None


async def test_llm_fallback_is_built_with_the_flag_and_a_key() -> None:
    ctx = context()
    ctx.redis = SimpleNamespace(register_script=lambda script: object())
    async with httpx.AsyncClient() as http:
        assert callable(bot(fallback=True, key="k", universe=None)._nl_fallback(ctx, http))


@pytest.mark.parametrize("universe", [None, False])
def test_watchlist_is_off_without_universe(universe: bool | None) -> None:
    assert bot(fallback=False, key=None, universe=universe)._watchlist_commands() is None


def test_watchlist_is_on_with_universe() -> None:
    from app.universe.commands import PENDING_KIND, WatchlistCommands

    assert isinstance(bot(fallback=False, key=None, universe=True)._watchlist_commands(), WatchlistCommands)
    assert PENDING_KIND == portfolio_bot.WATCHLIST_PENDING_KIND


# --------------------------------------------------------------------------- portfolio commands


def update() -> Any:
    return SimpleNamespace(text="beli btc 1 juta tadi", update_id=11, date=NOW, chat_id=1, message_id=2)


def commands(monkeypatch: pytest.MonkeyPatch, **kwargs: Any) -> tuple[Any, list[dict[str, Any]]]:
    pending: list[dict[str, Any]] = []

    async def no_question(session: Any, *, now: datetime) -> None:
        return None

    async def known(session: Any) -> frozenset[str]:
        return frozenset({"BTC"})

    async def create(session: Any, **values: Any) -> Any:
        pending.append(values)
        return SimpleNamespace(id=uuid.uuid4())

    async def no_questions(session: Any, *, now: datetime) -> list[Any]:
        return []

    monkeypatch.setattr(portfolio_bot.store, "open_question", no_question)
    monkeypatch.setattr(portfolio_bot.store, "close_questions", no_questions)
    monkeypatch.setattr(portfolio_bot.store, "known_assets", known)
    monkeypatch.setattr(portfolio_bot.store, "create_pending", create)
    monkeypatch.setattr(portfolio_bot, "parse_text", lambda text, *, known_assets: None)
    return portfolio_bot.PortfolioCommands(
        sessions=cast("Any", None), clock=cast("Any", None), **kwargs
    ), pending


async def test_unread_text_gets_the_help_reply_without_the_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    handler, pending = commands(monkeypatch)
    handled = await handler._dispatch(None, BotAction("text", args="beli btc 1 juta tadi"), update(), NOW)
    assert handled.outcome == "free_text"
    assert pending == []


async def test_a_trade_read_by_the_llm_still_needs_confirmation(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, frozenset[str]]] = []

    async def nl_parse(text: str, known: frozenset[str]) -> Trade:
        seen.append((text, known))
        return Trade(side="buy", asset="BTC", cash_idr=Decimal("1000000"))

    handler, pending = commands(monkeypatch, nl_parse=nl_parse)
    handled = await handler._dispatch(None, BotAction("text", args="beli btc 1 juta tadi"), update(), NOW)
    assert seen == [("beli btc 1 juta tadi", frozenset({"BTC"}))]
    assert handled.outcome == "confirm_requested"
    assert pending[0]["kind"] == "record_transaction"
    assert pending[0]["payload"]["parse_method"] == "llm"


async def test_a_failing_llm_reading_falls_back_to_the_help_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    async def nl_parse(text: str, known: frozenset[str]) -> None:
        raise RuntimeError("database down while recording the call")

    handler, pending = commands(monkeypatch, nl_parse=nl_parse)
    handled = await handler._dispatch(None, BotAction("text", args="apa kabar"), update(), NOW)
    assert handled.outcome == "free_text"
    assert pending == []


async def test_confirming_an_llm_trade_records_parse_method_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    handler, _ = commands(monkeypatch)
    trade = portfolio_bot.trade_json(Trade(side="buy", asset="BTC", cash_idr=Decimal("1"), executed_at=NOW))
    row = SimpleNamespace(
        id=uuid.uuid4(),
        status="pending",
        expires_at=NOW + timedelta(minutes=5),
        kind="record_transaction",
        payload={"trade": trade, "parse_method": "llm"},
    )
    recorded: list[str] = []

    async def claim(session: Any, pending_id: uuid.UUID) -> Any:
        return row

    async def record(session: Any, trade: Any, update: Any, now: Any, **kwargs: Any) -> Any:
        recorded.append(kwargs["parse_method"])
        return portfolio_bot.Handled(portfolio_bot._done("recorded"), "recorded")

    monkeypatch.setattr(portfolio_bot.store, "claim_pending", claim)
    monkeypatch.setattr(portfolio_bot.store, "resolve_pending", lambda *args, **kwargs: None)
    monkeypatch.setattr(handler, "_record", record)
    await handler._dispatch(None, BotAction("button", name="ok", args=str(row.id)), update(), NOW)
    assert recorded == ["llm"]


class FakeWatchlist:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def handle(self, session: Any, args: str, update: Any, now: datetime) -> Any:
        self.calls.append(("handle", args))
        return portfolio_bot.Handled(portfolio_bot._done("watchlist"), "watchlist_list")

    async def button(self, session: Any, pending: Any, choice: str, now: datetime) -> Any:
        self.calls.append(("button", choice))
        return portfolio_bot.Handled(portfolio_bot._done("watchlist"), "watchlist_removed")


async def test_watchlist_command_and_button_go_to_the_watchlist_handler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    watchlist = FakeWatchlist()
    handler, _ = commands(monkeypatch, watchlist=watchlist)
    handled = await handler._dispatch(
        None, BotAction("command", name="watchlist", args="tambah SOL"), update(), NOW
    )
    assert handled.outcome == "watchlist_list"
    row = SimpleNamespace(
        id=uuid.uuid4(),
        status="pending",
        expires_at=NOW + timedelta(minutes=5),
        kind="watchlist_change",
        payload={},
    )

    async def claim(session: Any, pending_id: uuid.UUID) -> Any:
        return row

    monkeypatch.setattr(portfolio_bot.store, "claim_pending", claim)
    handled = await handler._dispatch(None, BotAction("button", name="ok", args=str(row.id)), update(), NOW)
    assert handled.outcome == "watchlist_removed"
    assert watchlist.calls == [("handle", "tambah SOL"), ("button", "ok")]


async def test_without_universe_watchlist_gets_a_not_active_notice(monkeypatch: pytest.MonkeyPatch) -> None:
    handler, pending = commands(monkeypatch)
    for args in ("", "tambah SOL"):
        handled = await handler._dispatch(
            None, BotAction("command", name="watchlist", args=args), update(), NOW
        )
        assert handled.outcome == "watchlist_off"
        assert (handled.reply.kind, handled.reply.data) == (
            NotificationKind.REPLY_NOTICE,
            {"reason": portfolio_bot.WATCHLIST_OFF},
        )
        assert render(
            NotificationRequest(kind=handled.reply.kind, data=handled.reply.data), produced_at=NOW
        ) == ("Perintah /watchlist belum aktif. Daftar pantauan memakai <code>config/watchlist.yaml</code>.")
    assert pending == []
    # The command menu is static and keeps listing /watchlist; the notice is the answer while it is off.
    assert "watchlist" in dict(BOT_COMMANDS)

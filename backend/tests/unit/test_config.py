from __future__ import annotations

import os
from datetime import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from pydantic_settings import BaseSettings

from app.core.config import (
    AnalysisSettings,
    BotSettings,
    ConfigError,
    DatabaseSettings,
    IngestorSettings,
    IntelSettings,
    LlmSettings,
    NotifierSettings,
    OpportunitySettings,
    PaperSettings,
    RedisSettings,
    ResearchSettings,
    RiskSettings,
    RuntimeSettings,
    TaSettings,
    TelegramSettings,
    UniverseSettings,
    ensure_strong_secrets,
    load_settings,
)
from app.market.timeframes import Timeframe
from app.notifier.messages import NotificationKind

SECRET_VALUE = "s3cr3t-value-that-must-not-leak"
# Prefixes of the settings tested below; variables from the developer's shell must not change the defaults.
SETTINGS_PREFIXES = (
    "NOTIFY_",
    "BOT_",
    "INGEST_",
    "ALERT_",
    "PAPER_",
    "INTEL_",
    "GEMINI_",
    "TA_",
    "RESEARCH_",
    "RISK_",
    "UNIVERSE_",
    "OPPORTUNITY_",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "DB_PASSWORD",
        "DB_USER",
        "REDIS_PASSWORD",
        "REDIS_DB",
        "APP_ENV",
        "SERVICE_NAME",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_CHAT_ID",
        "NOTIFY_MONITORED_SERVICES",
    ):
        monkeypatch.delenv(name, raising=False)
    for name in list(os.environ):
        if name.upper().startswith(SETTINGS_PREFIXES):
            monkeypatch.delenv(name, raising=False)


def test_missing_secret_names_the_variable() -> None:
    with pytest.raises(ConfigError, match="DB_PASSWORD"):
        load_settings(DatabaseSettings)


def test_empty_secret_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REDIS_PASSWORD", "")
    with pytest.raises(ConfigError, match="REDIS_PASSWORD"):
        load_settings(RedisSettings)


def test_invalid_value_error_does_not_echo_input(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DB_PASSWORD", SECRET_VALUE)
    monkeypatch.setenv("DB_PORT", f"not-a-port-{SECRET_VALUE}")
    with pytest.raises(ConfigError) as excinfo:
        load_settings(DatabaseSettings)
    assert "DB_PORT" in str(excinfo.value)
    assert SECRET_VALUE not in str(excinfo.value)


def test_secret_is_hidden_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DB_PASSWORD", SECRET_VALUE)
    settings = load_settings(DatabaseSettings)
    assert SECRET_VALUE not in repr(settings)
    assert settings.password.get_secret_value() == SECRET_VALUE


def test_database_url_escapes_special_characters(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DB_PASSWORD", "p@ss:w/rd?#")
    url = load_settings(DatabaseSettings).url()
    assert url.password == "p@ss:w/rd?#"
    assert url.host == "timescaledb"
    assert url.drivername == "postgresql+asyncpg"
    assert "p@ss" not in url.render_as_string(hide_password=True)


def test_service_name_override_and_validation() -> None:
    assert load_settings(RuntimeSettings, service_name="ingestor").service_name == "ingestor"
    with pytest.raises(ConfigError, match="SERVICE_NAME"):
        load_settings(RuntimeSettings, service_name="Bad Name!")


@pytest.mark.parametrize("value", ["short", "change_me_in_production", "PASSWORD"])
def test_production_rejects_weak_secrets(value: str) -> None:
    with pytest.raises(ConfigError, match="DB_PASSWORD"):
        ensure_strong_secrets("production", {"DB_PASSWORD": SecretStr(value)})


def test_production_accepts_strong_secrets_and_development_skips_checks() -> None:
    ensure_strong_secrets("production", {"DB_PASSWORD": SecretStr("x" * 32)})
    ensure_strong_secrets("development", {"DB_PASSWORD": SecretStr("weak")})


BOT_TOKEN = "123456789:AAH4fakeTokenValue_abcdefghijklmnopqr"


def test_telegram_token_format_is_validated_without_echoing_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "not-a-token-" + SECRET_VALUE)
    with pytest.raises(ConfigError) as excinfo:
        load_settings(TelegramSettings)
    assert "TELEGRAM_BOT_TOKEN" in str(excinfo.value)
    assert SECRET_VALUE not in str(excinfo.value)


def test_empty_chat_id_means_not_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", BOT_TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "")
    settings = load_settings(TelegramSettings)
    assert settings.chat_id is None
    with pytest.raises(ConfigError, match="telegram-chats"):
        settings.require_chat_id()
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "8123456789")
    assert load_settings(TelegramSettings).require_chat_id() == 8123456789
    assert BOT_TOKEN not in repr(load_settings(TelegramSettings))


def test_notifier_service_list_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOTIFY_MONITORED_SERVICES", " ingestor, analysis ,,")
    assert load_settings(NotifierSettings).services == ["ingestor", "analysis"]


@pytest.mark.parametrize(
    "value", ["coingecko", "coingecko=abc", "coingecko=0", "=900", "okx=60,coingecko=-5"]
)
def test_malformed_source_windows_fail_at_load(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("NOTIFY_SOURCE_WINDOWS", value)
    with pytest.raises(ConfigError, match="NOTIFY_SOURCE_WINDOWS"):
        load_settings(NotifierSettings)


def test_source_windows_are_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOTIFY_SOURCE_WINDOWS", " coingecko=900 , okx.rest=300,")
    settings = load_settings(NotifierSettings)
    assert settings.source_window_overrides == {"coingecko": 900.0, "okx.rest": 300.0}


# --- M4-M11 settings (SPEC §B, wave 0) ---------------------------------------------------------------------

JETSTREAM_V1 = "wss://jetstream2.us-east.bsky.network/subscribe?wantedCollections=app.bsky.feed.post"


def test_intel_defaults() -> None:
    settings = load_settings(IntelSettings)
    assert settings.model_dump() == {
        "enabled": True,
        "feeds_file": Path("/app/config/feeds.yaml"),
        "aliases_file": Path("/app/config/asset_aliases.yaml"),
        "user_agent": "crypto-intel/1.0 (personal monitoring; contact via repository)",
        "request_timeout_s": 20.0,
        "max_feed_bytes": 2_000_000,
        "gdelt_enabled": True,
        "gdelt_interval_s": 900.0,
        "gdelt_min_gap_s": 6.0,
        "fng_enabled": True,
        "fng_url": "https://api.alternative.me/fng/",
        "jetstream_enabled": False,
        "jetstream_url": JETSTREAM_V1,
        "jetstream_duty_cycle": 1.0,
        "retention_days": 180,
        "llm_enabled": False,
        "user_exchanges": "ajaib,indodax",
    }
    assert settings.user_exchange_set == {"ajaib", "indodax"}


def test_llm_defaults_and_an_empty_key_means_no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "")
    assert load_settings(LlmSettings).model_dump() == {
        "api_key": None,
        "model": "gemini-3.5-flash-lite",
        "daily_budget": 300,
        "per_minute": 10,
        "timeout_s": 25.0,
        "batch_size": 25,
        "max_output_tokens": 2048,
    }


def test_llm_key_is_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", SECRET_VALUE)
    settings = load_settings(LlmSettings)
    assert settings.api_key is not None
    assert settings.api_key.get_secret_value() == SECRET_VALUE
    assert SECRET_VALUE not in repr(settings)


def test_ta_defaults() -> None:
    settings = load_settings(TaSettings)
    assert settings.model_dump() == {
        "enabled": True,
        "timeframes": "5m,15m,1h,4h",
        "regime_timeframes": "1h,4h,1d",
        "history_candles": 600,
        "regime_lookback_days": 90,
        "max_lag_s": 900.0,
        "catchup_interval_s": 60.0,
        "catchup_max_candles": 288,
    }
    assert settings.timeframe_list == (Timeframe.M5, Timeframe.M15, Timeframe.H1, Timeframe.H4)
    assert settings.regime_timeframe_list == (Timeframe.H1, Timeframe.H4, Timeframe.D1)


def test_research_defaults() -> None:
    assert load_settings(ResearchSettings).model_dump() == {
        "cache_dir": Path("/tmp/research"),  # noqa: S108
        "vision_base": "https://data.binance.vision",
        "train_months": 3,
        "test_months": 1,
        "oos_months": 4,
        "outcomes_enabled": True,
        "outcomes_interval_s": 300.0,
    }


def test_risk_defaults() -> None:
    settings = load_settings(RiskSettings)
    assert settings.model_dump() == {
        "enabled": True,
        "portfolios": "utama",
        "interval_s": 60.0,
        "price_max_age_s": 180.0,
        "ref_max_diff_pct": 1.5,
        "reminder_after_h": 24,
        "precision_horizon_h": 4,
    }
    assert settings.portfolio_list == ("utama",)


def test_universe_defaults() -> None:
    settings = load_settings(UniverseSettings)
    assert settings.model_dump() == {
        "enabled": False,
        "top_n": 20,
        "min_quote_volume_usd": 10_000_000.0,
        "max_spread_bps": 10.0,
        "min_listing_days": 30,
        "discovery_time_wib": "06:30",
        "reload_interval_s": 60.0,
        "file": Path("/app/config/universe.yaml"),
        "depth_for": "held,seed,user",
    }
    assert settings.depth_for_set == {"held", "seed", "user"}


def test_opportunity_defaults() -> None:
    settings = load_settings(OpportunitySettings)
    assert settings.model_dump() == {
        "enabled": True,
        "timeframes": "1h,4h",
        "expiry_candles": 4,
        "zone_atr": 0.5,
        "invalidation_atr": 0.25,
        "chase_atr": 0.5,
        "paper_notional_idr": Decimal("100000"),
    }
    assert settings.timeframe_list == (Timeframe.H1, Timeframe.H4)


def test_orchestrator_defaults_in_notifier_settings() -> None:
    settings = load_settings(NotifierSettings)
    fields = {
        "orchestrator_enabled": True,
        "quiet_hours_wib": "23-06",
        "p1_max_per_hour": 6,
        "p2_max_per_hour": 4,
        "digest_interval_s": 3600.0,
        "release_interval_s": 15.0,
        "settle_s": 15.0,
        "p1_correlation_s": 300.0,
        "p2_correlation_s": 3600.0,
        "push_kinds": "",
        "volume_to_digest": False,
        "portfolio_report_time_wib": "07:10",
        "holdings_cache_s": 60.0,
        "samples_days": 3,
    }
    assert settings.model_dump(include=set(fields)) == fields
    assert settings.quiet_window == (time(23, 0), time(6, 0))
    assert settings.push_kind_set == frozenset()
    assert settings.daily_report_hour_wib == 7  # report E keeps its time


def test_additions_to_ingestor_analysis_paper_and_bot_settings() -> None:
    ingestor = load_settings(IngestorSettings)
    assert (ingestor.repaired_events, ingestor.repaired_event_max_age_s) == (True, 7200.0)
    assert load_settings(AnalysisSettings).orchestrator_mode == "shadow"
    assert load_settings(PaperSettings).observe_time == "06:45"
    assert load_settings(BotSettings).nl_llm_fallback is False


def test_pushes_and_heavy_network_features_are_off_by_default() -> None:
    notifier = load_settings(NotifierSettings)
    assert notifier.push_kind_set == frozenset()  # every new kind is stored as shadow
    assert notifier.volume_to_digest is False
    assert load_settings(AnalysisSettings).orchestrator_mode == "shadow"
    intel = load_settings(IntelSettings)
    assert intel.jetstream_enabled is False
    assert intel.llm_enabled is False
    assert load_settings(UniverseSettings).enabled is False
    assert load_settings(BotSettings).nl_llm_fallback is False


@pytest.mark.parametrize(
    ("settings_cls", "env", "raw", "field", "expected"),
    [
        (IntelSettings, "INTEL_JETSTREAM_ENABLED", "true", "jetstream_enabled", True),
        (IntelSettings, "INTEL_FEEDS_FILE", "/srv/feeds.yaml", "feeds_file", Path("/srv/feeds.yaml")),
        (LlmSettings, "GEMINI_MODEL", "gemini-2.5-flash", "model", "gemini-2.5-flash"),
        (TaSettings, "TA_ENABLED", "false", "enabled", False),
        (ResearchSettings, "RESEARCH_CACHE_DIR", "/data/research", "cache_dir", Path("/data/research")),
        (RiskSettings, "RISK_INTERVAL_S", "30", "interval_s", 30.0),
        (UniverseSettings, "UNIVERSE_FILE", "/srv/universe.yaml", "file", Path("/srv/universe.yaml")),
        (
            OpportunitySettings,
            "OPPORTUNITY_PAPER_NOTIONAL_IDR",
            "250000.50",
            "paper_notional_idr",
            Decimal("250000.50"),
        ),
        (NotifierSettings, "NOTIFY_ORCHESTRATOR_ENABLED", "false", "orchestrator_enabled", False),
        (IngestorSettings, "INGEST_REPAIRED_EVENT_MAX_AGE_S", "600", "repaired_event_max_age_s", 600.0),
        (AnalysisSettings, "ALERT_ORCHESTRATOR_MODE", "on", "orchestrator_mode", "on"),
        (PaperSettings, "PAPER_OBSERVE_TIME", "06:50", "observe_time", "06:50"),
        (BotSettings, "BOT_NL_LLM_FALLBACK", "true", "nl_llm_fallback", True),
    ],
)
def test_environment_variable_names(
    monkeypatch: pytest.MonkeyPatch,
    settings_cls: type[BaseSettings],
    env: str,
    raw: str,
    field: str,
    expected: Any,
) -> None:
    monkeypatch.setenv(env, raw)
    assert getattr(load_settings(settings_cls), field) == expected


CLOCK_TIME_SETTINGS = [
    (NotifierSettings, "NOTIFY_PORTFOLIO_REPORT_TIME_WIB"),
    (UniverseSettings, "UNIVERSE_DISCOVERY_TIME_WIB"),
    (PaperSettings, "PAPER_OBSERVE_TIME"),
]


@pytest.mark.parametrize(("settings_cls", "env"), CLOCK_TIME_SETTINGS)
@pytest.mark.parametrize("value", ["7", "24:00", "07:60", "07-10", "ab:cd", "07:10:00"])
def test_malformed_clock_times_fail_at_load(
    monkeypatch: pytest.MonkeyPatch, settings_cls: type[BaseSettings], env: str, value: str
) -> None:
    monkeypatch.setenv(env, value)
    with pytest.raises(ConfigError, match=env):
        load_settings(settings_cls)


@pytest.mark.parametrize(("settings_cls", "env"), CLOCK_TIME_SETTINGS)
def test_clock_times_accept_hh_mm(
    monkeypatch: pytest.MonkeyPatch, settings_cls: type[BaseSettings], env: str
) -> None:
    monkeypatch.setenv(env, "23:59")
    assert "23:59" in load_settings(settings_cls).model_dump().values()


@pytest.mark.parametrize(
    ("value", "window"),
    [
        ("23-06", (time(23, 0), time(6, 0))),
        ("22:30-06:15", (time(22, 30), time(6, 15))),
        ("23 - 06:30", (time(23, 0), time(6, 30))),
        ("13-14", (time(13, 0), time(14, 0))),
    ],
)
def test_quiet_hours_are_parsed(
    monkeypatch: pytest.MonkeyPatch, value: str, window: tuple[time, time]
) -> None:
    monkeypatch.setenv("NOTIFY_QUIET_HOURS_WIB", value)
    assert load_settings(NotifierSettings).quiet_window == window


@pytest.mark.parametrize(
    "value", ["", "23", "23:06", "23-", "-06", "23-06-07", "24-06", "23:60-06", "23-23", "23:00-23", "ab-cd"]
)
def test_malformed_quiet_hours_fail_at_load(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("NOTIFY_QUIET_HOURS_WIB", value)
    with pytest.raises(ConfigError, match="NOTIFY_QUIET_HOURS_WIB"):
        load_settings(NotifierSettings)


def test_push_kinds_are_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOTIFY_PUSH_KINDS", " risk_level_changed , news_critical,,risk_level_changed")
    assert load_settings(NotifierSettings).push_kind_set == {
        NotificationKind.RISK_LEVEL_CHANGED,
        NotificationKind.NEWS_CRITICAL,
    }


@pytest.mark.parametrize(
    "value", ["risk_level_change", "RISK_LEVEL_CHANGED", "digest;news_critical", "digest,p9_catchup"]
)
def test_unknown_push_kinds_fail_at_load(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("NOTIFY_PUSH_KINDS", value)
    with pytest.raises(ConfigError, match="NOTIFY_PUSH_KINDS"):
        load_settings(NotifierSettings)


TIMEFRAME_SETTINGS = [
    (TaSettings, "TA_TIMEFRAMES", "timeframe_list"),
    (TaSettings, "TA_REGIME_TIMEFRAMES", "regime_timeframe_list"),
    (OpportunitySettings, "OPPORTUNITY_TIMEFRAMES", "timeframe_list"),
]


@pytest.mark.parametrize(("settings_cls", "env", "parsed"), TIMEFRAME_SETTINGS)
def test_timeframe_lists_are_parsed(
    monkeypatch: pytest.MonkeyPatch, settings_cls: type[BaseSettings], env: str, parsed: str
) -> None:
    monkeypatch.setenv(env, " 15m, 1h ,15m,")
    assert getattr(load_settings(settings_cls), parsed) == (Timeframe.M15, Timeframe.H1)


@pytest.mark.parametrize(("settings_cls", "env", "parsed"), TIMEFRAME_SETTINGS)
@pytest.mark.parametrize("value", ["", " , ", "2h", "1H", "15m,1hour"])
def test_bad_timeframe_lists_fail_at_load(
    monkeypatch: pytest.MonkeyPatch, settings_cls: type[BaseSettings], env: str, parsed: str, value: str
) -> None:
    monkeypatch.setenv(env, value)
    with pytest.raises(ConfigError, match=env):
        load_settings(settings_cls)


def test_risk_portfolios_are_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RISK_PORTFOLIOS", "utama, simulasi,utama")
    assert load_settings(RiskSettings).portfolio_list == ("utama", "simulasi")


@pytest.mark.parametrize("value", ["", ",", "Utama", "utama!", "utama simulasi"])
def test_bad_risk_portfolios_fail_at_load(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("RISK_PORTFOLIOS", value)
    with pytest.raises(ConfigError, match="RISK_PORTFOLIOS"):
        load_settings(RiskSettings)


def test_universe_depth_groups_are_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UNIVERSE_DEPTH_FOR", " held, universe")
    assert load_settings(UniverseSettings).depth_for_set == {"held", "universe"}
    monkeypatch.setenv("UNIVERSE_DEPTH_FOR", "")
    assert load_settings(UniverseSettings).depth_for_set == frozenset()


@pytest.mark.parametrize("value", ["holding", "held,paper", "HELD"])
def test_unknown_depth_groups_fail_at_load(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("UNIVERSE_DEPTH_FOR", value)
    with pytest.raises(ConfigError, match="UNIVERSE_DEPTH_FOR"):
        load_settings(UniverseSettings)


def test_user_exchanges_are_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INTEL_USER_EXCHANGES", " indodax ,ajaib,indodax")
    assert load_settings(IntelSettings).user_exchange_set == {"ajaib", "indodax"}
    monkeypatch.setenv("INTEL_USER_EXCHANGES", "")
    assert load_settings(IntelSettings).user_exchange_set == frozenset()


@pytest.mark.parametrize("value", ["Ajaib", "crypto.com", "ajaib indodax"])
def test_bad_user_exchanges_fail_at_load(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("INTEL_USER_EXCHANGES", value)
    with pytest.raises(ConfigError, match="INTEL_USER_EXCHANGES"):
        load_settings(IntelSettings)


@pytest.mark.parametrize(
    ("settings_cls", "env", "value"),
    [
        (IntelSettings, "INTEL_JETSTREAM_DUTY_CYCLE", "0"),
        (IntelSettings, "INTEL_JETSTREAM_DUTY_CYCLE", "1.5"),
        (IntelSettings, "INTEL_GDELT_MIN_GAP_S", "4"),
        (LlmSettings, "GEMINI_MODEL", "models/gemini?key=x"),
        (LlmSettings, "GEMINI_DAILY_BUDGET", "0"),
        (TaSettings, "TA_HISTORY_CANDLES", "499"),
        (ResearchSettings, "RESEARCH_OOS_MONTHS", "0"),
        (RiskSettings, "RISK_REF_MAX_DIFF_PCT", "0"),
        (UniverseSettings, "UNIVERSE_RELOAD_INTERVAL_S", "120"),
        (OpportunitySettings, "OPPORTUNITY_INVALIDATION_ATR", "0"),
        (OpportunitySettings, "OPPORTUNITY_PAPER_NOTIONAL_IDR", "0"),
        (NotifierSettings, "NOTIFY_P1_MAX_PER_HOUR", "0"),
        (AnalysisSettings, "ALERT_ORCHESTRATOR_MODE", "maybe"),
        (IngestorSettings, "INGEST_REPAIRED_EVENT_MAX_AGE_S", "0"),
    ],
)
def test_out_of_range_values_fail_at_load(
    monkeypatch: pytest.MonkeyPatch, settings_cls: type[BaseSettings], env: str, value: str
) -> None:
    monkeypatch.setenv(env, value)
    with pytest.raises(ConfigError, match=env):
        load_settings(settings_cls)

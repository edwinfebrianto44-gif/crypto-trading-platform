"""Configuration loaded from environment variables.

Settings are split by concern so each process only needs the secrets it uses: migrations need database
credentials but not the Redis password. Secrets have no defaults. A missing or invalid value raises
``ConfigError`` that names the environment variable and never includes its value.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from datetime import UTC, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

from app.market.timeframes import Timeframe
from app.notifier.messages import NotificationKind

AppEnv = Literal["development", "test", "production"]

MIN_PRODUCTION_SECRET_LENGTH = 16
_PLACEHOLDER_SECRETS = frozenset(
    {"change_me", "changeme", "change_me_in_production", "password", "secret", "postgres", "redis", "admin"}
)


class ConfigError(Exception):
    """Missing or invalid configuration. The message names variables but never their values."""


def _require_non_empty(value: SecretStr) -> SecretStr:
    if not value.get_secret_value():
        raise ValueError("must not be empty")
    return value


def _require_hh_mm(value: str) -> str:
    parse_hh_mm(value)
    return value


class RuntimeSettings(BaseSettings):
    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore", frozen=True)

    app_env: AppEnv = "development"
    service_name: str = Field(default="unknown", pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["json", "console"] = "json"
    # Container-local tmpfs path, written by a single process.
    heartbeat_file: Path = Path("/tmp/heartbeat")  # noqa: S108
    heartbeat_interval_s: float = Field(default=10.0, gt=0)
    watchdog_max_silence_s: float = Field(default=120.0, gt=0)
    shutdown_grace_s: float = Field(default=25.0, gt=0)
    watchlist_file: Path = Path("/app/config/watchlist.yaml")


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DB_", case_sensitive=False, extra="ignore", frozen=True)

    host: str = "timescaledb"
    port: int = Field(default=5432, ge=1, le=65535)
    name: str = "crypto_intel"
    user: str = "crypto_intel_app"
    password: SecretStr
    pool_size: int = Field(default=5, ge=1, le=50)
    max_overflow: int = Field(default=5, ge=0, le=50)

    _check_password = field_validator("password")(_require_non_empty)

    def url(self) -> URL:
        return URL.create(
            drivername="postgresql+asyncpg",
            username=self.user,
            password=self.password.get_secret_value(),
            host=self.host,
            port=self.port,
            database=self.name,
        )


class RedisSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="REDIS_", case_sensitive=False, extra="ignore", frozen=True)

    host: str = "redis"
    port: int = Field(default=6379, ge=1, le=65535)
    db: int = Field(default=0, ge=0, le=15)
    password: SecretStr

    _check_password = field_validator("password")(_require_non_empty)


_BOT_TOKEN_PATTERN = re.compile(r"\d{5,15}:[A-Za-z0-9_-]{30,64}")


class TelegramSettings(BaseSettings):
    # env_ignore_empty: "TELEGRAM_CHAT_ID=" in .env means "not set yet".
    model_config = SettingsConfigDict(
        env_prefix="TELEGRAM_", case_sensitive=False, extra="ignore", frozen=True, env_ignore_empty=True
    )

    bot_token: SecretStr
    chat_id: int | None = None
    api_base: str = "https://api.telegram.org"
    timeout_s: float = Field(default=20.0, gt=0, le=120)

    @field_validator("bot_token")
    @classmethod
    def _check_token(cls, value: SecretStr) -> SecretStr:
        if not _BOT_TOKEN_PATTERN.fullmatch(value.get_secret_value()):
            raise ValueError("must have the <bot id>:<secret> format issued by @BotFather")
        return value

    def require_chat_id(self) -> int:
        if self.chat_id is None:
            raise ConfigError(
                "TELEGRAM_CHAT_ID: not set. Send /start to the bot, run `python -m app.cli telegram-chats` "
                "to find the chat ID, and put it in .env"
            )
        return self.chat_id


class NotifierSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="NOTIFY_", case_sensitive=False, extra="ignore", frozen=True)

    monitored_services: str = "ingestor,analysis,bot,paper"
    # A heartbeat older than this counts as missing.
    alive_window_s: float = Field(default=45.0, gt=0)
    # A service must be missing this long before an alert is sent (routine restarts take ~10-20 s).
    service_down_after_s: float = Field(default=90.0, gt=0)
    health_check_interval_s: float = Field(default=15.0, gt=0)
    daily_report_hour_wib: int = Field(default=7, ge=0, le=23)
    # Messages that could not be delivered within this window are dropped as outdated.
    max_message_age_s: float = Field(default=3600.0, gt=0)
    startup_notice_cooldown_s: int = Field(default=600, ge=0)

    monitored_sources: str = "binance.ws,binance.book,binance.fx,indodax.rest,okx.rest,coingecko"
    # Sources polled less often than every two minutes need a longer window: "name=seconds,...".
    source_windows: str = "coingecko=900"
    # Closed 1m candles normally arrive every minute. Outages are measured from the last data received,
    # so the failure alert goes out about max(window, down_after) = 2.5 minutes after the last candle.
    source_alive_window_s: float = Field(default=150.0, gt=0)
    source_down_after_s: float = Field(default=150.0, gt=0)
    # A health check that starts this much later than scheduled means this process or the whole host was
    # paused (sleep, VM suspend). Outages are then measured from the resume, not from heartbeats seen before.
    resume_gap_s: float = Field(default=120.0, gt=0)
    database_probe_timeout_s: float = Field(default=5.0, gt=0)
    # Alert when the newest successful daily backup is older than this (daily schedule plus slack).
    backup_max_age_s: float = Field(default=26 * 3600.0, gt=0)
    backup_check_interval_s: float = Field(default=300.0, gt=0)
    # Folder with the encrypted weekly copies written by the backup service; empty: do not send them.
    backup_offsite_dir: str = ""

    # Notification orchestrator (M4, docs/upgrade/AGENT_DESIGN.md §10). Kill switch: false delivers the
    # existing kinds through the pre-M4 path and stores new kinds as suppressed.
    orchestrator_enabled: bool = True
    # WIB, "HH-HH" or "HH:MM-HH:MM"; the window may wrap midnight.
    quiet_hours_wib: str = "23-06"
    p1_max_per_hour: int = Field(default=6, ge=1, le=60)
    # P2 items rendered in full per digest; the rest get one line each.
    p2_max_per_hour: int = Field(default=4, ge=1, le=60)
    # Digests go out at HH:00 WIB from 06:00 to 22:00.
    digest_interval_s: float = Field(default=3600.0, ge=60)
    release_interval_s: float = Field(default=15.0, gt=0)
    # A P0/P1 group waits this long for siblings before it is sent as one message.
    settle_s: float = Field(default=15.0, ge=0)
    p1_correlation_s: float = Field(default=300.0, gt=0)
    p2_correlation_s: float = Field(default=3600.0, gt=0)
    # New kinds allowed to push, comma-separated; empty: every new kind is stored as shadow only.
    push_kinds: str = ""
    # True: volume anomalies are only counted in report C instead of being sent.
    volume_to_digest: bool = False
    portfolio_report_time_wib: str = "07:10"
    holdings_cache_s: float = Field(default=60.0, gt=0)
    # Look-back of /contoh.
    samples_days: int = Field(default=3, ge=1, le=90)

    @field_validator("source_windows")
    @classmethod
    def _source_windows_are_valid(cls, value: str) -> str:
        parse_source_windows(value)
        return value

    @field_validator("quiet_hours_wib")
    @classmethod
    def _quiet_hours_are_valid(cls, value: str) -> str:
        parse_quiet_window(value)
        return value

    @field_validator("push_kinds")
    @classmethod
    def _push_kinds_are_known(cls, value: str) -> str:
        parse_kinds(value)
        return value

    _check_report_time = field_validator("portfolio_report_time_wib")(_require_hh_mm)

    @property
    def services(self) -> list[str]:
        return [name.strip() for name in self.monitored_services.split(",") if name.strip()]

    @property
    def sources(self) -> list[str]:
        return [name.strip() for name in self.monitored_sources.split(",") if name.strip()]

    @property
    def source_window_overrides(self) -> dict[str, float]:
        return parse_source_windows(self.source_windows)

    @property
    def quiet_window(self) -> tuple[time, time]:
        return parse_quiet_window(self.quiet_hours_wib)

    @property
    def push_kind_set(self) -> frozenset[NotificationKind]:
        return parse_kinds(self.push_kinds)


class BotSettings(BaseSettings):
    """Telegram commands (service bot). Only the private chat in TELEGRAM_CHAT_ID is answered."""

    model_config = SettingsConfigDict(
        env_prefix="BOT_", case_sensitive=False, extra="ignore", frozen=True, env_ignore_empty=True
    )

    # Telegram user IDs allowed to send commands, comma-separated; empty: the owner of TELEGRAM_CHAT_ID.
    allowed_user_ids: str = ""
    # Long-polling wait; Telegram allows at most 50 seconds.
    poll_timeout_s: int = Field(default=50, ge=1, le=50)
    max_commands_per_min: int = Field(default=30, ge=1, le=600)
    max_text_chars: int = Field(default=1000, ge=10, le=4096)
    # A reply not delivered within this window is dropped (status "expired").
    reply_ttl_s: float = Field(default=900.0, ge=30)
    # After HTTP 409 (another poller or a webhook on this token) polling is retried after this long.
    conflict_retry_s: float = Field(default=300.0, ge=10)
    updates_retention_days: int = Field(default=90, ge=1)
    # Binance public market data (USDT/IDR for portfolio valuations); no API key.
    price_rest_base: str = "https://data-api.binance.vision"
    # M11: text the deterministic parser cannot read goes to Gemini; the result still needs the user's
    # confirmation. Off: deterministic parser only.
    nl_llm_fallback: bool = False

    @field_validator("allowed_user_ids")
    @classmethod
    def _ids_are_numbers(cls, value: str) -> str:
        parse_user_ids(value)
        return value

    def allowed_users(self, chat_id: int) -> frozenset[int]:
        return frozenset(parse_user_ids(self.allowed_user_ids) or [chat_id])


def parse_user_ids(value: str) -> list[int]:
    ids: list[int] = []
    for item in value.split(","):
        if not item.strip():
            continue
        if not item.strip().isdigit():
            raise ValueError(f"not a Telegram user ID: {item.strip()!r}")
        ids.append(int(item))
    return ids


def parse_source_windows(value: str) -> dict[str, float]:
    """Parse ``"name=seconds,..."``. Checked when the settings load, so a typo stops the service at start."""
    overrides: dict[str, float] = {}
    for position, item in enumerate(value.split(","), start=1):
        if not item.strip():
            continue
        name, separator, seconds = item.partition("=")
        try:
            window = float(seconds) if separator and name.strip() else 0.0
        except ValueError:
            window = 0.0
        if window <= 0:
            raise ValueError(f"item {position} must be name=seconds with seconds > 0")
        overrides[name.strip()] = window
    return overrides


_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
# Asset groups that can get deep order book snapshots (UNIVERSE_DEPTH_FOR): open positions of portfolio utama,
# config/watchlist.yaml, /watchlist entries, discovered universe.
DEPTH_GROUPS = ("held", "seed", "user", "universe")


def split_list(value: str) -> list[str]:
    """Items of a comma-separated setting, stripped, without empty items."""
    return [item.strip() for item in value.split(",") if item.strip()]


def parse_names(value: str, *, allowed: Collection[str] | None = None, min_items: int = 0) -> tuple[str, ...]:
    """Comma-separated lowercase names (repeats dropped). ``allowed`` limits the names to a fixed set."""
    names = tuple(dict.fromkeys(split_list(value)))
    if allowed is None:
        invalid = [name for name in names if not _NAME.fullmatch(name)]
        expected = "lowercase letters, digits and _"
    else:
        invalid = [name for name in names if name not in allowed]
        expected = f"one of {', '.join(allowed)}"
    if invalid:
        raise ValueError(f"invalid item(s) {', '.join(invalid)}: expected {expected}")
    if len(names) < min_items:
        raise ValueError(f"at least {min_items} item(s) required")
    return names


def parse_kinds(value: str) -> frozenset[NotificationKind]:
    """Comma-separated ``NotificationKind`` values (``NOTIFY_PUSH_KINDS``); may be empty."""
    names = parse_names(value)
    known = {kind.value for kind in NotificationKind}
    unknown = [name for name in names if name not in known]
    if unknown:
        raise ValueError(f"unknown notification kind(s): {', '.join(unknown)}")
    return frozenset(NotificationKind(name) for name in names)


def parse_timeframes(value: str) -> tuple[Timeframe, ...]:
    """Comma-separated candle timeframes such as ``"5m,15m,1h"``; at least one."""
    names = parse_names(value, allowed=[timeframe.value for timeframe in Timeframe], min_items=1)
    return tuple(Timeframe(name) for name in names)


def parse_hh_mm(value: str) -> time:
    """``"HH:MM"`` on a 24-hour clock."""
    hours, separator, minutes = value.partition(":")
    if not (separator and hours.isdigit() and minutes.isdigit() and int(hours) < 24 and int(minutes) < 60):
        raise ValueError("expected HH:MM")
    return time(int(hours), int(minutes))


def parse_quiet_window(value: str) -> tuple[time, time]:
    """``"HH-HH"`` or ``"HH:MM-HH:MM"`` as (start, end); a window with start > end wraps midnight."""
    start, _, end = (part.strip() for part in value.partition("-"))
    try:
        window = (_clock_bound(start), _clock_bound(end))
    except ValueError:
        raise ValueError("expected HH-HH or HH:MM-HH:MM, e.g. 23-06") from None
    if window[0] == window[1]:
        raise ValueError("start and end must differ")
    return window


def _clock_bound(text: str) -> time:
    return parse_hh_mm(text if ":" in text else f"{text}:00")


class IngestorSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="INGEST_", case_sensitive=False, extra="ignore", frozen=True)

    # Market-data-only Binance endpoints. api.binance.com is blocked on some networks.
    binance_rest_base: str = "https://data-api.binance.vision"
    binance_ws_base: str = "wss://data-stream.binance.vision"
    # Binance allows 6000 request weight per minute per IP; use at most 10% (the IP may be shared).
    rest_weight_per_minute: int = Field(default=600, ge=10, le=6000)
    sync_interval_s: float = Field(default=600.0, ge=30)
    # No message at all for this long means the connection is dead even if TCP is still open.
    stream_silence_s: float = Field(default=60.0, ge=10)
    # Binance closes connections after 24 hours; reconnect earlier on our own terms.
    max_connection_age_s: float = Field(default=82_800.0, ge=60)
    live_queue_size: int = Field(default=10_000, ge=100)
    # Order book: top-20 sample from the stream, and a deep REST snapshot for depth within +-1% / +-2%.
    book_sample_interval_s: float = Field(default=30.0, ge=5)
    book_max_age_s: float = Field(default=10.0, gt=0)
    depth_snapshot_interval_s: float = Field(default=300.0, ge=60)
    # IDR markets: Indodax OHLC history, polled. Its public API allows 180 requests per minute.
    indodax_rest_base: str = "https://indodax.com"
    indodax_requests_per_minute: int = Field(default=90, ge=10, le=180)
    indodax_poll_interval_s: float = Field(default=60.0, ge=30)
    # USDT/IDR candles from Binance (1m, 1h, 1d) for the simulated IDR prices of paper trading. The notifier
    # watches them as data source binance.fx; a host that turns this off should drop it from
    # NOTIFY_MONITORED_SOURCES.
    fx_enabled: bool = True
    # Cross-source price check: OKX ticker per pair, CoinGecko aggregate (keyless public API).
    okx_rest_base: str = "https://www.okx.com"
    coingecko_rest_base: str = "https://api.coingecko.com"
    crosscheck_interval_s: float = Field(default=30.0, ge=10)
    coingecko_interval_s: float = Field(default=300.0, ge=120)
    # R14: Binance candles stored by the REST sync are published on md.kline.closed with repaired=true when
    # they closed less than repaired_event_max_age_s ago.
    repaired_events: bool = True
    repaired_event_max_age_s: float = Field(default=7200.0, gt=0)


class AnalysisSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ALERT_", case_sensitive=False, extra="ignore", frozen=True)

    # Shadow mode (blueprint §7): store every market alert, push only HIGH and EXTREME. Turn off after the
    # thresholds have been calibrated from about two weeks of data.
    shadow_mode: bool = True
    max_push_per_hour: int = Field(default=6, ge=1, le=60)
    # Candles that closed longer ago than this (backlog after an outage) are not analysed for new alerts.
    stale_after_s: float = Field(default=900.0, ge=60)
    # A candidate whose confirming candle has not arrived this long after it was due is suppressed.
    confirm_grace_s: float = Field(default=600.0, ge=60)
    publish_interval_s: float = Field(default=5.0, gt=0)
    # M4b, market alerts through the orchestrator. off: legacy path only; shadow: legacy pushes plus one
    # shadow market_move request per confirmed alert; on: market_move only (after notify-replay and a
    # /contoh review).
    orchestrator_mode: Literal["off", "shadow", "on"] = "shadow"


class SignalSettings(BaseSettings):
    """Signal rule v1 in paper trading (docs/SIGNALS.md): every 4h close is evaluated and recorded only."""

    model_config = SettingsConfigDict(env_prefix="SIGNAL_", case_sensitive=False, extra="ignore", frozen=True)

    enabled: bool = True
    interval_s: float = Field(default=60.0, ge=10)
    history_candles: int = Field(default=500, ge=300, le=2000)


class NewsSettings(BaseSettings):
    # env_ignore_empty: "GEMINI_API_KEY=" means no key; the digest then lists headlines without a summary.
    model_config = SettingsConfigDict(
        env_prefix="NEWS_", case_sensitive=False, extra="ignore", frozen=True, env_ignore_empty=True
    )

    # Off since the paper trading run (docs/paper-trading/BLUEPRINT.md §11): news goes into the daily report
    # instead of a message every 15 minutes. While off, the service stays up and fetches nothing.
    digest_enabled: bool = False
    gemini_api_key: SecretStr | None = Field(default=None, validation_alias="GEMINI_API_KEY")
    gemini_model: str = "gemini-2.5-flash"
    poll_interval_s: float = Field(default=900.0, ge=60)
    max_items: int = Field(default=8, ge=1, le=20)
    request_timeout_s: float = Field(default=25.0, gt=0)


class PaperSettings(BaseSettings):
    """Paper trading validation (service paper, docs/paper-trading). Virtual money only; no exchange keys."""

    model_config = SettingsConfigDict(
        env_prefix="PAPER_", case_sensitive=False, extra="ignore", frozen=True, env_ignore_empty=True
    )

    interval_s: float = Field(default=30.0, ge=5, le=300)
    # Times in WIB (HH:MM). The daily check runs before the reports so a failure is known first.
    daily_check_time: str = "06:30"
    # Daily observation step (S7 risk snapshot, alert quality), stored before the daily report reads it.
    observe_time: str = "06:45"
    daily_report_time: str = "07:05"
    weekly_report_weekday: int = Field(default=6, ge=0, le=6)  # Monday = 0, Sunday = 6
    weekly_report_time: str = "19:00"
    # Trade messages between these WIB times wait until the end of the quiet period.
    quiet_start: str = "23:00"
    quiet_end: str = "06:00"
    # Asset selection (python -m app.cli paper-select), run on the production laptop.
    coingecko_base: str = "https://api.coingecko.com/api/v3"
    coingecko_api_key: SecretStr | None = None
    coingecko_pause_s: float = Field(default=15.0, ge=0)
    binance_base: str = "https://data-api.binance.vision"
    indodax_base: str = "https://indodax.com"

    @field_validator(
        "daily_check_time",
        "observe_time",
        "daily_report_time",
        "weekly_report_time",
        "quiet_start",
        "quiet_end",
    )
    @classmethod
    def _hh_mm(cls, value: str) -> str:
        hours, _, minutes = value.partition(":")
        if not (hours.isdigit() and minutes.isdigit() and int(hours) < 24 and int(minutes) < 60):
            raise ValueError("expected HH:MM")
        return value


class IntelSettings(BaseSettings):
    """News, Fear & Greed and Bluesky mentions (S6, M9, M10), run by service news. Stores data only; the
    legacy NEWS_* digest settings stay separate."""

    model_config = SettingsConfigDict(env_prefix="INTEL_", case_sensitive=False, extra="ignore", frozen=True)

    enabled: bool = True
    feeds_file: Path = Path("/app/config/feeds.yaml")
    aliases_file: Path = Path("/app/config/asset_aliases.yaml")
    # Some publishers (SEC) reject requests without a descriptive User-Agent.
    user_agent: str = Field(
        default="crypto-intel/1.0 (personal monitoring; contact via repository)", min_length=1
    )
    request_timeout_s: float = Field(default=20.0, gt=0, le=120)
    # Larger bodies are rejected.
    max_feed_bytes: int = Field(default=2_000_000, ge=10_000, le=20_000_000)
    gdelt_enabled: bool = True
    gdelt_interval_s: float = Field(default=900.0, ge=60)
    # GDELT answers 429 to callers faster than one request per 5 seconds.
    gdelt_min_gap_s: float = Field(default=6.0, ge=5)
    fng_enabled: bool = True
    fng_url: str = "https://api.alternative.me/fng/"
    # Off until its bandwidth (estimated 4-5 GB/day) has been measured on the production line (SPEC E3-6).
    jetstream_enabled: bool = False
    jetstream_url: str = (
        "wss://jetstream2.us-east.bsky.network/subscribe?wantedCollections=app.bsky.feed.post"
    )
    # Fraction of each hour connected to Jetstream (bandwidth control).
    jetstream_duty_cycle: float = Field(default=1.0, gt=0, le=1)
    retention_days: int = Field(default=180, ge=7)
    # Gemini batch classification (M9). Off until the budget and privacy tests pass and the key is rotated.
    llm_enabled: bool = False
    # News naming one of these exchanges touches the user (M9 routing), comma-separated.
    user_exchanges: str = "ajaib,indodax"

    @field_validator("user_exchanges")
    @classmethod
    def _exchanges_are_names(cls, value: str) -> str:
        parse_names(value)
        return value

    @property
    def user_exchange_set(self) -> frozenset[str]:
        return frozenset(parse_names(self.user_exchanges))


class LlmSettings(BaseSettings):
    """Gemini REST adapter (M9, M11), budgeted. Only public news text or the user's own message is sent."""

    # env_ignore_empty: "GEMINI_API_KEY=" means no key; the pipelines then run on rules only.
    model_config = SettingsConfigDict(
        env_prefix="GEMINI_", case_sensitive=False, extra="ignore", frozen=True, env_ignore_empty=True
    )

    api_key: SecretStr | None = None
    # An explicit model id: aliases silently resolve to other versions. Part of the request URL path.
    model: str = Field(default="gemini-3.5-flash-lite", pattern=r"^[a-z0-9][a-z0-9.-]{0,63}$")
    # Calls per UTC day (counted from llm_calls) and per minute.
    daily_budget: int = Field(default=300, ge=1, le=10_000)
    per_minute: int = Field(default=10, ge=1, le=60)
    timeout_s: float = Field(default=25.0, gt=0, le=120)
    # News items per batch request.
    batch_size: int = Field(default=25, ge=1, le=50)
    max_output_tokens: int = Field(default=2048, ge=64, le=65_536)


class TaSettings(BaseSettings):
    """Technical analysis engine in shadow (M5): writes ta_signals rows in service analysis, sends nothing."""

    model_config = SettingsConfigDict(env_prefix="TA_", case_sensitive=False, extra="ignore", frozen=True)

    enabled: bool = True
    # Pattern timeframes and regime timeframes, comma-separated.
    timeframes: str = "5m,15m,1h,4h"
    regime_timeframes: str = "1h,4h,1d"
    # Candles per series in memory; EMA200 needs 500 to be stable.
    history_candles: int = Field(default=600, ge=500, le=5000)
    regime_lookback_days: int = Field(default=90, ge=7, le=365)
    # Candles that closed longer ago than this are left to the catch-up loop.
    max_lag_s: float = Field(default=900.0, ge=60)
    catchup_interval_s: float = Field(default=60.0, ge=10)
    # Per series and catch-up pass (288 = one day of 5m candles).
    catchup_max_candles: int = Field(default=288, ge=1, le=10_000)

    @field_validator("timeframes", "regime_timeframes")
    @classmethod
    def _timeframes_are_known(cls, value: str) -> str:
        parse_timeframes(value)
        return value

    @property
    def timeframe_list(self) -> tuple[Timeframe, ...]:
        return parse_timeframes(self.timeframes)

    @property
    def regime_timeframe_list(self) -> tuple[Timeframe, ...]:
        return parse_timeframes(self.regime_timeframes)


class ResearchSettings(BaseSettings):
    """Validation and research CLI (M6): data.binance.vision history, event studies, live outcomes."""

    model_config = SettingsConfigDict(
        env_prefix="RESEARCH_", case_sensitive=False, extra="ignore", frozen=True
    )

    # Downloaded monthly files. Containers have a read-only root and a tmpfs /tmp; bind-mount a host folder
    # here to keep the cache on the laptop.
    cache_dir: Path = Path("/tmp/research")  # noqa: S108
    vision_base: str = "https://data.binance.vision"
    # Walk-forward: rolling train_months, then test_months; the last oos_months of a period are out-of-sample.
    train_months: int = Field(default=3, ge=1, le=24)
    test_months: int = Field(default=1, ge=1, le=12)
    oos_months: int = Field(default=4, ge=1, le=24)
    # Live outcomes of ta_signals rows (signal_outcomes), filled by service analysis.
    outcomes_enabled: bool = True
    outcomes_interval_s: float = Field(default=300.0, ge=30)


class RiskSettings(BaseSettings):
    """Risk agent for the real portfolio (M7). Records portfolio_alerts; pushes need NOTIFY_PUSH_KINDS."""

    model_config = SettingsConfigDict(env_prefix="RISK_", case_sensitive=False, extra="ignore", frozen=True)

    enabled: bool = True
    # Portfolio codes, comma-separated.
    portfolios: str = "utama"
    interval_s: float = Field(default=60.0, ge=10)
    # Data gate: the primary price must be fresher than this, and IDX and BUSD may differ by at most this.
    price_max_age_s: float = Field(default=180.0, gt=0)
    ref_max_diff_pct: float = Field(default=1.5, gt=0, le=100)
    # Reminder when HIGH or CRITICAL lasted this long without a decision note.
    reminder_after_h: int = Field(default=24, ge=1)
    # HIGH and CRITICAL alerts are checked against the price this many hours later.
    precision_horizon_h: int = Field(default=4, ge=1)

    @field_validator("portfolios")
    @classmethod
    def _portfolios_are_names(cls, value: str) -> str:
        parse_names(value, min_items=1)
        return value

    @property
    def portfolio_list(self) -> tuple[str, ...]:
        return parse_names(self.portfolios, min_items=1)


class UniverseSettings(BaseSettings):
    """Daily universe discovery and the dynamic watchlist (M8). Off until the paper run has ended."""

    model_config = SettingsConfigDict(
        env_prefix="UNIVERSE_", case_sensitive=False, extra="ignore", frozen=True
    )

    enabled: bool = False
    top_n: int = Field(default=20, ge=1, le=100)
    min_quote_volume_usd: float = Field(default=10_000_000.0, ge=0)
    max_spread_bps: float = Field(default=10.0, gt=0)
    min_listing_days: int = Field(default=30, ge=0)
    discovery_time_wib: str = "06:30"
    # Watchlist changes reach the ingestor and analysis within this time (M8: at most a minute).
    reload_interval_s: float = Field(default=60.0, ge=5, le=60)
    file: Path = Path("/app/config/universe.yaml")
    # Asset groups with deep order book snapshots (REST weight), comma-separated from DEPTH_GROUPS.
    depth_for: str = "held,seed,user"

    _check_discovery_time = field_validator("discovery_time_wib")(_require_hh_mm)

    @field_validator("depth_for")
    @classmethod
    def _depth_groups_are_known(cls, value: str) -> str:
        parse_names(value, allowed=DEPTH_GROUPS)
        return value

    @property
    def depth_for_set(self) -> frozenset[str]:
        return frozenset(parse_names(self.depth_for, allowed=DEPTH_GROUPS))


class OpportunitySettings(BaseSettings):
    """Opportunity scanner (M8): template A reports (shadow by default) and virtual paper trades."""

    model_config = SettingsConfigDict(
        env_prefix="OPPORTUNITY_", case_sensitive=False, extra="ignore", frozen=True
    )

    enabled: bool = True
    timeframes: str = "1h,4h"
    # A report is valid for this many candles of its timeframe.
    expiry_candles: int = Field(default=4, ge=1, le=48)
    # Distances in ATR14 of the setup timeframe: watch zone, invalidation below it, chase limit above close.
    zone_atr: float = Field(default=0.5, gt=0)
    invalidation_atr: float = Field(default=0.25, gt=0)
    chase_atr: float = Field(default=0.5, gt=0)
    # Notional of one virtual paper trade for grade A/B.
    paper_notional_idr: Decimal = Field(default=Decimal("100000"), gt=0)

    @field_validator("timeframes")
    @classmethod
    def _timeframes_are_known(cls, value: str) -> str:
        parse_timeframes(value)
        return value

    @property
    def timeframe_list(self) -> tuple[Timeframe, ...]:
        return parse_timeframes(self.timeframes)


class TradingSettings(BaseSettings):
    """Real orders on Indodax (docs/TRADING.md). Off unless TRADING_MODE is set; limits are in IDR."""

    model_config = SettingsConfigDict(
        env_prefix="TRADING_", case_sensitive=False, extra="ignore", frozen=True, env_ignore_empty=True
    )

    mode: Literal["off", "dry_run", "live"] = "off"
    # End of the 30-day paper run ptv-20261214 (gate H7: no order endpoint in use before that).
    live_not_before: datetime = datetime(2027, 1, 13, 12, 0, tzinfo=UTC)
    state_dir: Path = Path("/var/lib/crypto-intel/trading")
    assets: str = "BTC,ETH,BNB,XRP,SOL"
    max_order_idr: Decimal = Field(default=Decimal(25_000), gt=0)
    max_exposure_idr: Decimal = Field(default=Decimal(100_000), gt=0)
    max_daily_loss_idr: Decimal = Field(default=Decimal(10_000), gt=0)
    max_buys_per_day: int = Field(default=3, ge=1, le=100)
    max_slippage_pct: Decimal = Field(default=Decimal("0.3"), ge=0, le=5)
    max_spread_pct: Decimal = Field(default=Decimal("0.5"), gt=0, le=5)
    max_quote_age_s: float = Field(default=30.0, gt=0, le=300)
    fill_wait_s: float = Field(default=20.0, gt=0, le=300)
    poll_s: float = Field(default=2.0, gt=0, le=30)
    api_key: SecretStr | None = Field(default=None, validation_alias="INDODAX_API_KEY")
    api_secret: SecretStr | None = Field(default=None, validation_alias="INDODAX_API_SECRET")

    @field_validator("live_not_before")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("needs a time zone, for example 2027-01-13T12:00:00Z")
        return value

    @property
    def asset_list(self) -> tuple[str, ...]:
        return tuple(a.strip().upper() for a in self.assets.split(",") if a.strip())


def load_settings[S: BaseSettings](settings_cls: type[S], **overrides: Any) -> S:
    """Instantiate a settings class from the environment, converting validation errors to ``ConfigError``."""
    try:
        return settings_cls(**overrides)
    except ValidationError as exc:
        raise ConfigError(describe_validation_error(exc, settings_cls)) from None


def describe_validation_error(exc: ValidationError, settings_cls: type[BaseSettings]) -> str:
    prefix = str(settings_cls.model_config.get("env_prefix") or "")
    problems: list[str] = []
    for error in exc.errors(include_input=False, include_url=False, include_context=False):
        field = ".".join(str(part) for part in error["loc"])
        name = f"{prefix}{field}".upper() if field else settings_cls.__name__
        problems.append(f"{name}: {error['msg']}")
    return "; ".join(problems)


def ensure_strong_secrets(app_env: AppEnv, secrets: Mapping[str, SecretStr]) -> None:
    """In production, reject short or placeholder secrets. Other environments are not checked."""
    if app_env != "production":
        return
    weak = sorted(name for name, value in secrets.items() if _is_weak(value.get_secret_value()))
    if weak:
        raise ConfigError(
            f"weak secrets are not allowed in production: {', '.join(weak)} "
            f"(use at least {MIN_PRODUCTION_SECRET_LENGTH} characters and no placeholder values)"
        )


def _is_weak(value: str) -> bool:
    return len(value) < MIN_PRODUCTION_SECRET_LENGTH or value.lower() in _PLACEHOLDER_SECRETS

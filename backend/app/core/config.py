"""Configuration loaded from environment variables.

Settings are split by concern so each process only needs the secrets it uses: migrations need database
credentials but not the Redis password. Secrets have no defaults. A missing or invalid value raises
``ConfigError`` that names the environment variable and never includes its value.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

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

    @field_validator("source_windows")
    @classmethod
    def _source_windows_are_valid(cls, value: str) -> str:
        parse_source_windows(value)
        return value

    @property
    def services(self) -> list[str]:
        return [name.strip() for name in self.monitored_services.split(",") if name.strip()]

    @property
    def sources(self) -> list[str]:
        return [name.strip() for name in self.monitored_sources.split(",") if name.strip()]

    @property
    def source_window_overrides(self) -> dict[str, float]:
        return parse_source_windows(self.source_windows)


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
        "daily_check_time", "daily_report_time", "weekly_report_time", "quiet_start", "quiet_end"
    )
    @classmethod
    def _hh_mm(cls, value: str) -> str:
        hours, _, minutes = value.partition(":")
        if not (hours.isdigit() and minutes.isdigit() and int(hours) < 24 and int(minutes) < 60):
            raise ValueError("expected HH:MM")
        return value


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

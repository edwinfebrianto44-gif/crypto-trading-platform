from __future__ import annotations

import pytest
from pydantic import SecretStr

from app.core.config import (
    ConfigError,
    DatabaseSettings,
    NotifierSettings,
    RedisSettings,
    RuntimeSettings,
    TelegramSettings,
    ensure_strong_secrets,
    load_settings,
)

SECRET_VALUE = "s3cr3t-value-that-must-not-leak"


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

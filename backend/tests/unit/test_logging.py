from __future__ import annotations

import io
import json
import logging
from typing import Any

import pytest
import structlog

from app.core.logging import REDACTED, configure_logging, is_sensitive_key, redact_text, redact_value

TELEGRAM_TOKEN = "123456789:AAH4fakeTokenValue_abcdefghijklmnopqr"
GITHUB_TOKEN = "ghp_" + "a" * 36


@pytest.fixture
def log_stream() -> io.StringIO:
    stream = io.StringIO()
    configure_logging("DEBUG", "json", service="test", stream=stream, cache_loggers=False)
    return stream


def _lines(stream: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


@pytest.mark.parametrize(
    "key", ["password", "DB_PASSWORD", "redis_password", "telegram_bot_token", "api_key", "Authorization"]
)
def test_sensitive_keys(key: str) -> None:
    assert is_sensitive_key(key)


@pytest.mark.parametrize("key", ["token_bucket", "tokens", "event", "service", "passage"])
def test_non_sensitive_keys(key: str) -> None:
    assert not is_sensitive_key(key)


def test_value_patterns_are_redacted() -> None:
    text = (
        f"POST https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage "
        "postgresql://user:hunter2@db:5432/x "
        "Authorization: Bearer abcdefghijklmnop "
        f"remote https://{GITHUB_TOKEN}@github.com/x.git"
    )
    redacted = redact_text(text)
    for secret in (TELEGRAM_TOKEN, "hunter2", "abcdefghijklmnop", GITHUB_TOKEN):
        assert secret not in redacted
    assert "postgresql://user:[REDACTED]@db:5432/x" in redacted


def test_nested_structures_are_redacted() -> None:
    value = {"outer": {"password": "x", "list": [{"api_key": "y"}, f"token {TELEGRAM_TOKEN}"]}}
    assert redact_value(value) == {
        "outer": {"password": REDACTED, "list": [{"api_key": REDACTED}, f"token {REDACTED}"]}
    }


def test_structlog_output_is_json_and_redacted(log_stream: io.StringIO) -> None:
    structlog.get_logger("t").info(
        "sending", url=f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/x", password="p"
    )
    [line] = _lines(log_stream)
    assert line["event"] == "sending"
    assert line["service"] == "test"
    assert line["level"] == "info"
    assert line["password"] == REDACTED
    assert TELEGRAM_TOKEN not in json.dumps(line)


def test_stdlib_exception_traceback_is_redacted(log_stream: io.StringIO) -> None:
    try:
        raise RuntimeError(f"failed calling https://api.telegram.org/bot{TELEGRAM_TOKEN}/getMe")
    except RuntimeError:
        logging.getLogger("third.party").exception("library error")
    [line] = _lines(log_stream)
    assert line["logger"] == "third.party"
    assert "RuntimeError" in line["exception"]
    assert TELEGRAM_TOKEN not in json.dumps(line)


def test_structlog_exception_traceback_is_redacted(log_stream: io.StringIO) -> None:
    try:
        raise ValueError(f"dsn postgresql://app:{'pw' * 8}@db/x")
    except ValueError:
        structlog.get_logger("t").exception("boom")
    [line] = _lines(log_stream)
    assert "pw" * 8 not in line["exception"]


def test_noisy_third_party_loggers_are_quietened(log_stream: io.StringIO) -> None:
    logging.getLogger("httpx").info(f"HTTP Request: POST https://api.telegram.org/bot{TELEGRAM_TOKEN}/x")
    assert _lines(log_stream) == []

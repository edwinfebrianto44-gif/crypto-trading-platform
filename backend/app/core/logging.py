"""Structured JSON logging with secret redaction.

One pipeline serves structlog loggers and stdlib loggers (asyncpg, SQLAlchemy, Alembic, redis), so every
line on stdout is a JSON object and goes through the same redaction step. Redaction works on key names
(``password``, ``*_token``, ...) and on value patterns (Telegram bot tokens, credentials inside URLs,
Authorization headers, GitHub tokens), including formatted tracebacks.
"""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Mapping
from typing import Any, TextIO

import structlog
from structlog.types import EventDict, Processor, WrappedLogger

REDACTED = "[REDACTED]"
_MAX_DEPTH = 8

_SENSITIVE_KEYS = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "token",
        "access_token",
        "refresh_token",
        "api_key",
        "apikey",
        "api_secret",
        "authorization",
        "cookie",
        "set-cookie",
        "bot_token",
        "private_key",
        "dsn",
    }
)
_SENSITIVE_SUFFIXES = ("_password", "_passwd", "_secret", "_token", "_api_key", "_apikey", "_private_key")

_VALUE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Telegram bot token, also when embedded in https://api.telegram.org/bot<token>/sendMessage
    (re.compile(r"\d{6,12}:[A-Za-z0-9_-]{30,}"), REDACTED),
    # Credentials embedded in a URL: scheme://user:password@host
    (re.compile(r"(?P<prefix>[A-Za-z][A-Za-z0-9+.-]*://[^\s:/@]*:)[^\s@/]+(?=@)"), rf"\g<prefix>{REDACTED}"),
    # Authorization header values
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), rf"\1 {REDACTED}"),
    # GitHub tokens (ghp_, gho_, ghu_, ghs_, ghr_)
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"), REDACTED),
)

_NOISY_LOGGERS = ("asyncio", "httpx", "httpcore", "websockets")


def is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return lowered in _SENSITIVE_KEYS or lowered.endswith(_SENSITIVE_SUFFIXES)


def redact_text(text: str) -> str:
    for pattern, replacement in _VALUE_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def redact_value(value: Any, depth: int = 0) -> Any:
    """Return a copy of ``value`` with sensitive keys and secret-looking substrings replaced."""
    if depth > _MAX_DEPTH:
        return "[TRUNCATED]"
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        return {
            key: REDACTED if isinstance(key, str) and is_sensitive_key(key) else redact_value(item, depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_value(item, depth + 1) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_value(item, depth + 1) for item in value)
    return value


def redact_event(_logger: WrappedLogger, _method: str, event_dict: EventDict) -> EventDict:
    for key, value in list(event_dict.items()):
        if key.startswith("_"):
            # structlog internals such as _record and _from_structlog
            continue
        event_dict[key] = REDACTED if is_sensitive_key(key) else redact_value(value)
    return event_dict


def _copy_stdlib_exc_info(_logger: WrappedLogger, _method: str, event_dict: EventDict) -> EventDict:
    """Make tracebacks from stdlib loggers go through format_exc_info and redaction."""
    record = event_dict.get("_record")
    if isinstance(record, logging.LogRecord) and record.exc_info and "exc_info" not in event_dict:
        event_dict["exc_info"] = record.exc_info
    return event_dict


def configure_logging(
    level: str = "INFO",
    fmt: str = "json",
    *,
    service: str | None = None,
    stream: TextIO | None = None,
    cache_loggers: bool = True,
) -> None:
    shared: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        redact_event,
    ]
    renderer: Processor = (
        structlog.processors.JSONRenderer() if fmt == "json" else structlog.dev.ConsoleRenderer(colors=False)
    )
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=[_copy_stdlib_exc_info, *shared],
        processors=[structlog.stdlib.ProcessorFormatter.remove_processors_meta, renderer],
    )

    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(formatter)
    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(level)
    for name in _NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)

    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            *shared,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=cache_loggers,
    )
    structlog.contextvars.clear_contextvars()
    if service:
        structlog.contextvars.bind_contextvars(service=service)

"""
Crypto Trading Platform — Structured Logging

Uses structlog for structured, JSON-formatted logging in production.
Sensitive data is automatically filtered from log output.
"""

import logging
import sys
from typing import Any

import structlog

from app.core.config import get_settings

# Fields that must NEVER appear in logs
SENSITIVE_FIELDS = frozenset({
    "password",
    "api_secret",
    "api_key_encrypted",
    "api_secret_encrypted",
    "access_token",
    "refresh_token",
    "refresh_token_hash",
    "encryption_key",
    "jwt_secret_key",
    "secret",
    "two_fa_secret",
    "authorization",
})


def _filter_sensitive_data(
    logger: Any,
    method_name: str,
    event_dict: dict[str, Any],
) -> dict[str, Any]:
    """
    Structlog processor that redacts sensitive fields.
    Any field whose key matches SENSITIVE_FIELDS is replaced with '[REDACTED]'.
    """
    for key in list(event_dict.keys()):
        if key.lower() in SENSITIVE_FIELDS:
            event_dict[key] = "[REDACTED]"
        elif isinstance(event_dict[key], dict):
            for nested_key in list(event_dict[key].keys()):
                if nested_key.lower() in SENSITIVE_FIELDS:
                    event_dict[key][nested_key] = "[REDACTED]"
    return event_dict


def setup_logging() -> None:
    """Configure structured logging for the application."""
    settings = get_settings()

    # Determine log level
    log_level = getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO)

    # Shared processors
    shared_processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.filter_by_level,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.UnicodeDecoder(),
        _filter_sensitive_data,
    ]

    if settings.is_production:
        # JSON output in production
        shared_processors.append(structlog.processors.JSONRenderer())
    else:
        # Pretty console output in development
        shared_processors.append(structlog.dev.ConsoleRenderer(colors=True))

    structlog.configure(
        processors=shared_processors,
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    # Configure root logger
    root_logger = logging.getLogger()
    root_logger.setLevel(log_level)

    handler = logging.StreamHandler(sys.stdout)
    handler.setLevel(log_level)
    root_logger.addHandler(handler)

    # Suppress noisy loggers
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.engine").setLevel(
        logging.INFO if settings.DEBUG else logging.WARNING
    )


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """Get a named structured logger."""
    return structlog.get_logger(name)

"""Entry point: ``python -m app.services <ingestor|analysis|notifier>``."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Callable

from app.core.config import (
    AnalysisSettings,
    BotSettings,
    ConfigError,
    DatabaseSettings,
    IngestorSettings,
    IntelSettings,
    LlmSettings,
    NewsSettings,
    NotifierSettings,
    OpportunitySettings,
    PaperSettings,
    RedisSettings,
    ResearchSettings,
    RiskSettings,
    RuntimeSettings,
    SignalSettings,
    TaSettings,
    TelegramSettings,
    UniverseSettings,
    ensure_strong_secrets,
    load_settings,
)
from app.core.lifecycle import EXIT_CONFIG, Service, ServiceRuntime, ServiceSettings
from app.core.logging import configure_logging
from app.services.analysis import AnalysisService
from app.services.bot import BotService
from app.services.ingestor import IngestorService
from app.services.news import NewsService
from app.services.notifier import NotifierService
from app.services.paper import PaperService


def _notifier() -> Service:
    return NotifierService(load_settings(TelegramSettings), load_settings(NotifierSettings))


def _ingestor() -> Service:
    return IngestorService(load_settings(IngestorSettings), load_settings(UniverseSettings))


def _analysis() -> Service:
    # Every settings class is loaded here, so a configuration error stops the start (exit code 78).
    return AnalysisService(
        load_settings(AnalysisSettings),
        load_settings(SignalSettings),
        load_settings(TaSettings),
        research=load_settings(ResearchSettings),
        risk=load_settings(RiskSettings),
        opportunity=load_settings(OpportunitySettings),
        universe=load_settings(UniverseSettings),
    )


def _bot() -> Service:
    return BotService(
        load_settings(TelegramSettings),
        load_settings(BotSettings),
        load_settings(NotifierSettings),
        llm=load_settings(LlmSettings),
        universe=load_settings(UniverseSettings),
    )


SERVICES: dict[str, Callable[[], Service]] = {
    "ingestor": _ingestor,
    "analysis": _analysis,
    "notifier": _notifier,
    "news": lambda: NewsService(
        load_settings(NewsSettings), load_settings(IntelSettings), load_settings(LlmSettings)
    ),
    "paper": lambda: PaperService(load_settings(PaperSettings)),
    "bot": _bot,
}


def _config_failure(message: str) -> int:
    # Logging may not be configured yet, so emit one JSON line directly.
    print(json.dumps({"level": "critical", "event": "invalid configuration", "detail": message}), flush=True)
    return EXIT_CONFIG


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in SERVICES:
        return _config_failure(f"usage: python -m app.services <{'|'.join(sorted(SERVICES))}>")
    name = argv[0]
    try:
        runtime = load_settings(RuntimeSettings, service_name=name)
        db = load_settings(DatabaseSettings)
        redis = load_settings(RedisSettings)
        ensure_strong_secrets(runtime.app_env, {"DB_PASSWORD": db.password, "REDIS_PASSWORD": redis.password})
        service = SERVICES[name]()
    except ConfigError as exc:
        return _config_failure(str(exc))

    configure_logging(runtime.log_level, runtime.log_format, service=name)
    service_runtime = ServiceRuntime(service, ServiceSettings(runtime=runtime, db=db, redis=redis))
    return asyncio.run(service_runtime.run())


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

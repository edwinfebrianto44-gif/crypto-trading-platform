"""Loading of the intel configuration files named by ``IntelSettings`` (``INTEL_FEEDS_FILE``,
``INTEL_ALIASES_FILE``)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.schemas.feeds import AliasesFile, FeedsFile, load_aliases, load_feeds

if TYPE_CHECKING:
    from app.core.config import IntelSettings


@dataclass(frozen=True, slots=True)
class IntelConfig:
    feeds: FeedsFile
    aliases: AliasesFile


def load_intel_config(settings: IntelSettings) -> IntelConfig:
    """Both files, validated. Raises ``OSError`` for a missing file, ``pydantic.ValidationError`` for invalid
    content and ``ValueError`` when ``INTEL_USER_EXCHANGES`` names an exchange the aliases file lacks (M9
    routing would never match it)."""
    feeds = load_feeds(settings.feeds_file)
    aliases = load_aliases(settings.aliases_file)
    unknown = sorted(settings.user_exchange_set - set(aliases.exchanges))
    if unknown:
        raise ValueError(
            f"INTEL_USER_EXCHANGES names exchanges missing from {settings.aliases_file}: {', '.join(unknown)}"
        )
    return IntelConfig(feeds=feeds, aliases=aliases)

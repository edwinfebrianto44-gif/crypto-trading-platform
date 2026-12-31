"""News features per asset and hour, and the lock on everything that decides the result.

A reading counts from the moment it was stored (``ready_ms``), never from its publication time, so no feature
can use news before the observer really had it. All constants were fixed before the first item was collected.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

HOUR_MS: Final = 3_600_000
HALF_LIFE_H: Final = {"hours": 6.0, "one_day": 24.0, "few_days": 72.0, "weeks": 168.0, "unclear": 24.0}
FRESH_HALF_LIFE_H: Final = 6.0
NOVELTY: Final = {"new": 1.0, "follow_up": 0.5, "recap": 0.0}
MAX_AGE_H: Final = 24 * 14
SPECIFIC: Final = frozenset({"direct", "ecosystem"})
INDIRECT: Final = frozenset({"via_btc", "via_market"})
LLM_FEATURES: Final = ("langsung", "tidak langsung", "baru", "jumlah")
OTHER_FEATURES: Final = ("nada kata kunci", "jumlah berita", "Fear & Greed", "funding")
LOCKED: Final = ("analysis.py", "baseline.py", "baseline.json", "features.py", "evaluate.py")


@dataclass(frozen=True, slots=True)
class Effect:
    """One stored link of a reading. ``at_ms`` is the publication time, or the time it was first seen."""

    cluster: int
    asset: str
    link: str
    sign: int
    strength: int
    duration: str
    novelty: str
    event_type: str
    at_ms: int
    ready_ms: int


@dataclass(frozen=True, slots=True)
class Keyword:
    """The same news read by keyword rules only, for the comparison without an LLM."""

    cluster: int
    assets: tuple[str, ...]
    sign: int
    at_ms: int
    seen_ms: int


def first_of_cluster(effects: Iterable[Effect]) -> list[Effect]:
    """The first reading of a story per asset; later copies of the story add nothing."""
    seen: set[tuple[int, str]] = set()
    result = []
    for e in sorted(effects, key=lambda e: e.ready_ms):
        if e.link in SPECIFIC | INDIRECT and (e.cluster, e.asset) not in seen:
            seen.add((e.cluster, e.asset))
            result.append(e)
    return result


def _decay(age_ms: int, half_life_h: float) -> float:
    return float(0.5 ** (max(age_ms, 0) / HOUR_MS / half_life_h))


def _clip(x: float) -> float:
    return max(-3.0, min(3.0, x))


def llm_features(effects: Sequence[Effect], at_ms: int) -> list[float]:
    """``effects``: those of one asset, from ``first_of_cluster``. ``at_ms``: the decision time."""
    direct = indirect = fresh = 0.0
    count = 0
    for e in effects:
        age = at_ms - e.at_ms
        if e.ready_ms > at_ms or age > MAX_AGE_H * HOUR_MS:
            continue
        size = e.sign * e.strength / 3 * NOVELTY[e.novelty]
        lasting = size * _decay(age, HALF_LIFE_H[e.duration])
        if e.link in SPECIFIC:
            direct += lasting
        else:
            indirect += lasting
        fresh += size * _decay(age, FRESH_HALF_LIFE_H)
        count += age <= 24 * HOUR_MS
    return [_clip(direct), _clip(indirect), _clip(fresh), math.log1p(count)]


def keyword_features(news: Sequence[Keyword], asset: str, at_ms: int) -> tuple[float, float]:
    """Tone and number of the stories of the last days that name the asset or BTC."""
    tone, count = 0.0, 0
    seen: set[int] = set()
    for k in news:
        age = at_ms - k.at_ms
        if k.seen_ms > at_ms or age > 96 * HOUR_MS or k.cluster in seen:
            continue
        if asset in k.assets or "BTC" in k.assets:
            seen.add(k.cluster)
            tone += k.sign / 3 * _decay(age, 24.0)
            count += age <= 24 * HOUR_MS
    return _clip(tone), math.log1p(count)


def protocol_hash() -> str:
    """Hash of the prompt, links, baseline, features and evaluation code. Line endings do not matter."""
    digest = hashlib.sha256()
    for name in LOCKED:
        body = Path(__file__).with_name(name).read_bytes().replace(b"\r\n", b"\n")
        digest.update(name.encode() + b"\0" + body + b"\0")
    return digest.hexdigest()

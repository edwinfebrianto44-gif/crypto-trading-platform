"""The observer's own database. Observations are append-only: triggers refuse every change and deletion, so a
reading cannot be corrected after the market has moved."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Final

from app.observer.analysis import SIGN
from app.observer.features import HOUR_MS, Effect, Keyword

STATE_DIR: Final = Path.home() / ".local/state/crypto-observer"
DB_NAME: Final = "observer.sqlite3"
DAY_MS: Final = 24 * HOUR_MS
VALID_HOURS: Final = 20  # hours with data that make a day count
_OBSERVED: Final = ("items", "readings", "links", "snapshots", "ticks", "amendments")
_SCHEMA: Final = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY, url TEXT NOT NULL UNIQUE, source TEXT NOT NULL, tier TEXT NOT NULL,
    title TEXT NOT NULL, summary TEXT NOT NULL, published_ms INTEGER, seen_ms INTEGER NOT NULL,
    cluster INTEGER NOT NULL, stale INTEGER NOT NULL, rule_sentiment TEXT NOT NULL,
    rule_assets TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS items_seen ON items (seen_ms);
CREATE TABLE IF NOT EXISTS readings (
    item_id INTEGER PRIMARY KEY REFERENCES items (id), ready_ms INTEGER NOT NULL, call_id INTEGER NOT NULL,
    relevant INTEGER NOT NULL, event_type TEXT NOT NULL, novelty TEXT NOT NULL,
    market_direction TEXT NOT NULL, market_strength INTEGER NOT NULL, confidence_stated TEXT NOT NULL,
    reason TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS links (
    item_id INTEGER NOT NULL REFERENCES readings (item_id), asset TEXT NOT NULL, link TEXT NOT NULL,
    direction TEXT NOT NULL, strength INTEGER NOT NULL, duration TEXT NOT NULL, origin TEXT NOT NULL,
    PRIMARY KEY (item_id, asset));
CREATE TABLE IF NOT EXISTS snapshots (
    ts_ms INTEGER NOT NULL, name TEXT NOT NULL, value REAL NOT NULL, PRIMARY KEY (ts_ms, name));
CREATE TABLE IF NOT EXISTS ticks (
    ts_ms INTEGER PRIMARY KEY, feeds_ok INTEGER NOT NULL, feeds INTEGER NOT NULL, waiting INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS calls (
    id INTEGER PRIMARY KEY, at_ms INTEGER NOT NULL, status TEXT NOT NULL, model TEXT NOT NULL,
    items INTEGER NOT NULL, prompt_tokens INTEGER, output_tokens INTEGER, error TEXT);
CREATE TABLE IF NOT EXISTS attempts (item_id INTEGER NOT NULL, call_id INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS attempts_item ON attempts (item_id);
CREATE TABLE IF NOT EXISTS amendments (at_ms INTEGER PRIMARY KEY, note TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sent (key TEXT PRIMARY KEY, at_ms INTEGER NOT NULL);
"""


def open_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, isolation_level=None, timeout=30)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(_SCHEMA)
    for table in _OBSERVED:
        for action in ("UPDATE", "DELETE"):
            db.execute(
                f"CREATE TRIGGER IF NOT EXISTS {table}_no_{action.lower()} BEFORE {action} ON {table} "
                f"BEGIN SELECT RAISE(ABORT, 'observations are append-only'); END"
            )
    return db


def read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=30)


def valid_hours(db: sqlite3.Connection) -> set[int]:
    """Start of every hour in which most feeds answered and no news had waited long for a reading."""
    return {
        h * HOUR_MS
        for (h,) in db.execute(
            "SELECT DISTINCT ts_ms / ? FROM ticks WHERE feeds_ok * 10 >= feeds * 6 AND waiting = 0",
            (HOUR_MS,),
        )
    }


def valid_days(hours: set[int]) -> int:
    per_day: dict[int, int] = defaultdict(int)
    for hour in hours:
        per_day[hour // DAY_MS] += 1
    return sum(n >= VALID_HOURS for n in per_day.values())


def effects(db: sqlite3.Connection) -> list[Effect]:
    return [
        Effect(cluster, asset, link, SIGN[direction], strength, duration, novelty, event, at, ready)
        for cluster, asset, link, direction, strength, duration, novelty, event, at, ready in db.execute(
            "SELECT i.cluster, l.asset, l.link, l.direction, l.strength, l.duration, r.novelty, "
            "r.event_type, min(coalesce(i.published_ms, i.seen_ms), i.seen_ms), r.ready_ms FROM links l "
            "JOIN readings r ON r.item_id = l.item_id JOIN items i ON i.id = l.item_id "
            "WHERE r.relevant = 1 ORDER BY r.ready_ms, i.id"
        )
    ]


def keywords(db: sqlite3.Connection) -> list[Keyword]:
    return [
        Keyword(cluster, tuple(assets.split(",")) if assets else (), SIGN.get(tone, 0), at, seen)
        for cluster, assets, tone, at, seen in db.execute(
            "SELECT cluster, rule_assets, rule_sentiment, min(coalesce(published_ms, seen_ms), seen_ms), "
            "seen_ms FROM items WHERE stale = 0 ORDER BY seen_ms, id"
        )
    ]

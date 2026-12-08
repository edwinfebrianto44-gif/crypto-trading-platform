"""Liveness heartbeat.

The runtime writes a timestamp file that the Docker healthcheck reads, and a Redis hash that the health
monitor reads. The file is written only while every watched loop makes progress, so a stalled service
turns unhealthy even though its process is still alive.
"""

from __future__ import annotations

import os
from pathlib import Path

# Tolerate small clock adjustments where the file timestamp is slightly ahead of "now".
_MAX_CLOCK_SKEW_S = 5.0


def write_heartbeat_file(path: Path, timestamp: float) -> None:
    """Write atomically so the healthcheck never reads a half-written file."""
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(f"{timestamp:.3f}\n", encoding="ascii")
    os.replace(tmp, path)


def read_heartbeat_file(path: Path) -> float | None:
    try:
        return float(path.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None


def heartbeat_is_fresh(path: Path, max_age_s: float, now: float) -> bool:
    timestamp = read_heartbeat_file(path)
    if timestamp is None:
        return False
    age = now - timestamp
    return -_MAX_CLOCK_SKEW_S <= age <= max_age_s


def redis_heartbeat_key(service: str) -> str:
    return f"hb:{service}"

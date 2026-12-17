"""Attention vs price divergence and mention spikes (M10, SPEC §B.9).

- ``attention_without_price``: z >= 3 and |1h return| < 1 x ATR14(1h)% ("perhatian naik tanpa konfirmasi
  harga", waspada FOMO);
- ``price_without_attention``: |1h return| >= 2 x ATR14(1h)% and z < 1 ("gerak tanpa perhatian sosial").

The labels are the values of the ``community_metrics.divergence`` CHECK (migration 0019). These are labels for
reports and correlation only: the community never raises a P0/P1 on its own; the runner publishes
``community_spike`` (``is_spike``) as P3, which the orchestrator never pushes.
"""

from __future__ import annotations

import math

ATTENTION_WITHOUT_PRICE = "attention_without_price"
PRICE_WITHOUT_ATTENTION = "price_without_attention"
LABELS = (ATTENTION_WITHOUT_PRICE, PRICE_WITHOUT_ATTENTION)
SPIKE_Z = 3.0  # mention spike: community_spike, report C "lonjakan mention komunitas"
QUIET_Z = 1.0  # below: no social attention
CALM_MOVE_ATR = 1.0  # |1h return| below this many ATR14(1h): price did not confirm
BIG_MOVE_ATR = 2.0  # |1h return| at or above this many ATR14(1h): a large move


def is_spike(z: float | None) -> bool:
    """True for a mention spike (z >= 3); False when z is unknown (baseline not ready)."""
    return z is not None and _finite(z, "z") >= SPIKE_Z


def price_move_atr(ret_1h_pct: float | None, atr_pct_1h: float | None) -> float | None:
    """1h return in ATR14(1h) units, signed (``community_metrics.price_move_atr``); None when an input is
    missing or the ATR is 0. Raises ValueError for a negative ATR or a value that is not finite."""
    if ret_1h_pct is None or atr_pct_1h is None:
        return None
    ret, atr = _finite(ret_1h_pct, "ret_1h_pct"), _finite(atr_pct_1h, "atr_pct_1h")
    if atr < 0:
        raise ValueError(f"atr_pct_1h must not be negative, not {atr}")
    return None if atr == 0 else ret / atr


def divergence(z: float | None, ret_1h_pct: float | None, atr_pct_1h: float | None) -> str | None:
    """``attention_without_price``, ``price_without_attention`` or None (no divergence, an input unknown, or
    an ATR of 0). ``ret_1h_pct`` and ``atr_pct_1h`` are percentages (1.5 = 1.5%); the rules compare |return|
    with multiples of the ATR directly. Raises ValueError for a negative ATR or a value that is not finite."""
    if z is not None:
        _finite(z, "z")
    if ret_1h_pct is not None:
        _finite(ret_1h_pct, "ret_1h_pct")
    if atr_pct_1h is not None and _finite(atr_pct_1h, "atr_pct_1h") < 0:
        raise ValueError(f"atr_pct_1h must not be negative, not {atr_pct_1h}")
    if z is None or ret_1h_pct is None or atr_pct_1h is None or atr_pct_1h == 0:
        return None
    move = abs(ret_1h_pct)
    if z >= SPIKE_Z and move < CALM_MOVE_ATR * atr_pct_1h:
        return ATTENTION_WITHOUT_PRICE
    if z < QUIET_Z and move >= BIG_MOVE_ATR * atr_pct_1h:
        return PRICE_WITHOUT_ATTENTION
    return None


def _finite(value: float, what: str) -> float:
    if not math.isfinite(value):
        raise ValueError(f"{what} must be finite, not {value}")
    return value

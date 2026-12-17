"""Attention vs price divergence labels and spikes (M10)."""

from __future__ import annotations

import pytest

from app.intel.divergence import (
    ATTENTION_WITHOUT_PRICE,
    LABELS,
    PRICE_WITHOUT_ATTENTION,
    divergence,
    is_spike,
    price_move_atr,
)


@pytest.mark.parametrize(
    ("z", "ret", "atr", "expected"),
    [
        (3.0, 0.5, 1.0, ATTENTION_WITHOUT_PRICE),  # z >= 3, |return| < 1 ATR
        (4.2, -0.99, 1.0, ATTENTION_WITHOUT_PRICE),
        (3.0, 0.0, 0.8, ATTENTION_WITHOUT_PRICE),
        (2.99, 0.5, 1.0, None),
        (3.0, 1.0, 1.0, None),  # |return| = 1 ATR: price confirmed
        (5.0, -1.5, 1.0, None),
        (0.5, 2.0, 1.0, PRICE_WITHOUT_ATTENTION),  # |return| >= 2 ATR, z < 1
        (-1.0, -3.1, 1.5, PRICE_WITHOUT_ATTENTION),
        (1.0, 2.5, 1.0, None),  # z = 1: attention present
        (0.5, 1.99, 1.0, None),
        (2.0, 5.0, 1.0, None),  # big move with some attention
        (None, 5.0, 1.0, None),  # baseline not ready
        (4.0, None, 1.0, None),
        (4.0, 0.1, None, None),
        (4.0, 0.0, 0.0, None),  # ATR 0: undefined
        (0.0, 3.0, 0.0, None),
    ],
)
def test_divergence_labels(
    z: float | None, ret: float | None, atr: float | None, expected: str | None
) -> None:
    assert divergence(z, ret, atr) == expected
    assert expected is None or expected in LABELS


@pytest.mark.parametrize(
    ("z", "ret", "atr"),
    [(float("nan"), 1.0, 1.0), (1.0, float("inf"), 1.0), (1.0, 1.0, -0.5), (None, 1.0, float("nan"))],
)
def test_divergence_rejects_bad_numbers(z: float | None, ret: float, atr: float) -> None:
    with pytest.raises(ValueError, match=r"must be finite|must not be negative"):
        divergence(z, ret, atr)


def test_spike_and_move_in_atr_units() -> None:
    assert is_spike(3.0) is True
    assert is_spike(2.999) is False
    assert is_spike(None) is False
    assert price_move_atr(-3.0, 1.5) == pytest.approx(-2.0)
    assert price_move_atr(1.0, 0.0) is None
    assert price_move_atr(None, 1.0) is None
    with pytest.raises(ValueError, match="must not be negative"):
        price_move_atr(1.0, -1.0)
    with pytest.raises(ValueError, match="z must be finite"):
        is_spike(float("nan"))

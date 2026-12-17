"""Schema of config/universe.yaml (M8, app/schemas/universe.py)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.schemas.universe import UniverseFileSpec, load_universe_file

# Repository checkout (<repo>/config), else the test container layout (/app/config).
UNIVERSE_FILE = next(
    (
        p / "config" / "universe.yaml"
        for p in Path(__file__).resolve().parents[2:4]
        if (p / "config" / "universe.yaml").is_file()
    ),
    Path(__file__).resolve().parents[3] / "config" / "universe.yaml",
)
# SPEC §B.7 stable_or_pegged list and stock token example.
SPEC_STABLE = {
    "USDC",
    "FDUSD",
    "TUSD",
    "USDP",
    "USD1",
    "DAI",
    "EUR",
    "AEUR",
    "EURI",
    "PAXG",
    "XAUT",
    "PYUSD",
    "USDE",
}


def _spec(**overrides: Any) -> dict[str, Any]:
    return {"stable_or_pegged": ["USDC", "PAXG"], "stock_tokens": ["NVDAB"], **overrides}


def test_repository_file_is_valid_and_covers_spec_lists() -> None:
    spec = load_universe_file(UNIVERSE_FILE)
    assert spec.quote == "USDT"
    assert set(spec.stable_or_pegged) >= SPEC_STABLE
    assert "NVDAB" in spec.stock_tokens
    assert spec.leveraged_suffixes == ["UP", "DOWN", "BULL", "BEAR"]
    # Crypto bases that end like stock tokens or stablecoins stay out of the lists.
    assert not {"BNB", "ARB", "SHIB", "BTC", "ETH", "SOL", "JUP"} & (
        set(spec.stable_or_pegged) | set(spec.stock_tokens)
    )


def test_defaults() -> None:
    spec = UniverseFileSpec.model_validate(_spec())
    assert spec.quote == "USDT"
    assert spec.leveraged_suffixes == ["UP", "DOWN", "BULL", "BEAR"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"stable_or_pegged": []},
        {"stable_or_pegged": ["usdc"]},
        {"stable_or_pegged": ["USDC", "USDC"]},
        {"stock_tokens": ["NVDA-B"]},
        {"stock_tokens": ["USDC"]},  # in both lists
        {"leveraged_suffixes": []},
        {"leveraged_suffixes": ["U"]},
        {"leveraged_suffixes": ["UP", "UP"]},
        {"quote": "usdt"},
        {"min_quote_volume_usd": 1},  # thresholds are settings, not part of the file
    ],
)
def test_invalid_file(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        UniverseFileSpec.model_validate(_spec(**overrides))


def test_stock_tokens_are_required(tmp_path: Path) -> None:
    path = tmp_path / "universe.yaml"
    path.write_text("stable_or_pegged: [USDC]\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        load_universe_file(path)


def test_load_from_file(tmp_path: Path) -> None:
    path = tmp_path / "universe.yaml"
    path.write_text("quote: USDT\nstable_or_pegged: [USDC, U]\nstock_tokens: []\n", encoding="utf-8")
    spec = load_universe_file(path)
    assert spec.stable_or_pegged == ["USDC", "U"]
    assert spec.stock_tokens == []

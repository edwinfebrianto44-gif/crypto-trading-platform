"""Run configuration that is frozen before T0, and the hashes that prove it did not change.

Everything that decides a simulated trade is part of the configuration (assets, capital, costs, price
source, schedule, strategy parameters, benchmarks, metric and readiness definitions) or of the frozen
source files. The service refuses to decide or fill when either hash differs from the stored one
(docs/paper-trading/BLUEPRINT.md §3).
"""

from __future__ import annotations

import hashlib
import importlib
import json
from dataclasses import asdict, dataclass, field
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.paper.accounts import AJAIB_COSTS, Costs

CONFIG_VERSION = 1
UTAMA = "utama"
EQUAL_WEIGHT = "bh_ew5"
CASH = "kas"
# Benchmarks named by the brief (§7): buy-and-hold of each, with the run's whole capital.
BENCHMARK_ASSETS = ("BTC", "ETH", "SOL", "BNB", "XRP")
# Source files whose behaviour decides or prices a simulated trade.
FROZEN_MODULES = (
    "app.paper.config",
    "app.paper.accounts",
    "app.paper.prices",
    "app.paper.features",
    "app.paper.strategy",
    "app.paper.engine",
    "app.ta.indicators",
    "app.ta.structure",
    "app.ta.patterns",
    "app.ta.bars",
    "app.ta.paper",
)


@dataclass(frozen=True, slots=True)
class StrategyParams:
    """``risk_overlay_v1`` (BLUEPRINT §6). Textbook values, not tuned on our data."""

    name: str = "risk_overlay_v1"
    ema_fast: int = 20
    ema_slow: int = 50
    atr_period: int = 14
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9
    swing_left: int = 2
    swing_right: int = 2
    stop_atr_multiple: float = 3.0
    entry_min_volume_ratio: float = 1.0
    volume_lookback: int = 20
    min_hold_hours: int = 24
    reentry_cooldown_hours: int = 24
    max_entries_per_24h: int = 1
    risk_atr_buffer: float = 0.5


@dataclass(frozen=True, slots=True)
class Criteria:
    """Readiness thresholds of BLUEPRINT §10, frozen with the run."""

    min_candle_completeness_pct: float = 99.5
    min_daily_reports: int = 28
    min_decision_coverage_pct: float = 95.0
    max_single_outage_hours: float = 24.0
    max_drawdown_excess_pp: float = 2.0
    max_strategy_cost_pct: float = 1.0
    max_trades_per_sleeve: int = 4
    min_news_precision_pct: float = 70.0
    technical_sample_decisions: int = 20


@dataclass(frozen=True, slots=True)
class RunConfig:
    capital_idr: str = "500000.00"
    days: int = 30
    assets: tuple[str, ...] = ()
    decision_timeframe: str = "4h"
    # BUSD: open of the Binance <ASSET>USDT 1m candle x open of the USDTIDR 1m candle of the same minute.
    price_source: str = "BUSD"
    fill_rule: str = "open of the first 1m candle after the decision was processed"
    late_after_s: int = 900
    data_grace_s: int = 3600
    fill_timeout_s: int = 3600
    mark_max_age_s: int = 900
    costs: dict[str, str] = field(default_factory=lambda: _costs_dict(AJAIB_COSTS))
    strategy: StrategyParams = field(default_factory=StrategyParams)
    benchmark_assets: tuple[str, ...] = BENCHMARK_ASSETS
    criteria: Criteria = field(default_factory=Criteria)
    metrics_version: str = "metrics_v1"
    sharpe_periods_per_year: int = 365
    frozen_modules: tuple[str, ...] = FROZEN_MODULES
    version: int = CONFIG_VERSION

    @property
    def capital(self) -> Decimal:
        return Decimal(self.capital_idr)

    @property
    def period(self) -> timedelta:
        return timedelta(days=self.days)

    def cost_model(self) -> Costs:
        return Costs(
            fee=Decimal(self.costs["fee"]),
            slippage=Decimal(self.costs["slippage"]),
            sell_tax=Decimal(self.costs["sell_tax"]),
            name=self.costs["name"],
        )

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RunConfig:
        values = dict(data)
        values["assets"] = tuple(values.get("assets", ()))
        values["benchmark_assets"] = tuple(values.get("benchmark_assets", BENCHMARK_ASSETS))
        values["frozen_modules"] = tuple(values.get("frozen_modules", FROZEN_MODULES))
        values["strategy"] = StrategyParams(**values.get("strategy", {}))
        values["criteria"] = Criteria(**values.get("criteria", {}))
        values.pop("universe", None)  # selection result, stored next to the configuration
        return cls(**values)


def _costs_dict(costs: Costs) -> dict[str, str]:
    return {
        "name": costs.name,
        "fee": str(costs.fee),
        "slippage": str(costs.slippage),
        "sell_tax": str(costs.sell_tax),
    }


def canonical_json(data: Any) -> str:
    """Stable text for hashing: sorted keys, no spaces, ASCII."""
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def config_hash(config: RunConfig) -> str:
    return hashlib.sha256(canonical_json(config.as_dict()).encode()).hexdigest()


def code_hash(modules: tuple[str, ...] = FROZEN_MODULES) -> str:
    """SHA-256 over the source of the frozen modules (line endings normalised)."""
    digest = hashlib.sha256()
    for name in modules:
        module = importlib.import_module(name)
        path = Path(str(module.__file__))
        digest.update(f"{name}\n".encode())
        digest.update(path.read_bytes().replace(b"\r\n", b"\n"))
        digest.update(b"\n")
    return digest.hexdigest()

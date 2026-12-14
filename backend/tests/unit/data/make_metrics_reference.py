"""Regenerate metrics_reference.json for tests/unit/test_paper_metrics.py (not run by the test suite).

empyrical-reloaded and numpy are reference tools only: install them in a throwaway virtual environment,
never in the backend's requirements.

    python -m venv /tmp/metrics-reference
    /tmp/metrics-reference/bin/pip install empyrical-reloaded==0.7.3
    /tmp/metrics-reference/bin/python backend/tests/unit/data/make_metrics_reference.py

On Windows the interpreter is ``venv\\Scripts\\python.exe``. The return series are synthetic draws from fixed
seeds, so the fixture holds no market data. For each series the fixture stores:

- sharpe_ratio: ``empyrical.sharpe_ratio(returns, annualization=365)``, risk-free rate 0.
- max_drawdown: ``empyrical.max_drawdown(returns)``. empyrical reports it as a negative fraction and anchors
  the equity curve at 100 before the first return, so the starting capital is the first peak.
- sharpe_interval: the moving-block bootstrap of ``app.paper.metrics.sharpe_interval`` rebuilt here with the
  same ``random.Random`` draws, empyrical's Sharpe ratio for every resample and ``numpy.quantile`` (linear).
"""

from __future__ import annotations

import json
import math
import random
from importlib.metadata import version
from pathlib import Path

import empyrical
import numpy as np

SEED = 20261215
LENGTHS = (30, 60, 365)
DAILY_MEAN, DAILY_SD = 0.001, 0.03  # daily returns of a volatile crypto portfolio
ANNUALIZATION = 365
ANCHOR = 100  # empyrical's starting value for the equity curve behind max_drawdown
# The defaults of app.paper.metrics.sharpe_interval.
BLOCK, SAMPLES, BOOTSTRAP_SEED, LEVEL = 5, 2000, 20261219, 0.95


def returns_for(length: int) -> list[float]:
    rng = random.Random(SEED + length)
    return [round(rng.gauss(DAILY_MEAN, DAILY_SD), 8) for _ in range(length)]


def bootstrap_interval(returns: list[float]) -> list[float]:
    n = len(returns)
    array = np.asarray(returns, dtype=float)
    rng = random.Random(BOOTSTRAP_SEED)
    ratios = []
    for _ in range(SAMPLES):
        starts = [rng.randrange(n - BLOCK + 1) for _ in range(math.ceil(n / BLOCK))]
        resample = np.concatenate([array[start : start + BLOCK] for start in starts])[:n]
        if np.ptp(resample) == 0:
            raise RuntimeError("a resample without variation has no Sharpe ratio; pick other series")
        ratios.append(empyrical.sharpe_ratio(resample, annualization=ANNUALIZATION))
    lo, hi = np.quantile(np.asarray(ratios), [(1 - LEVEL) / 2, (1 + LEVEL) / 2])
    return [float(lo), float(hi)]


def drawdown_peak(array: np.ndarray) -> int:
    """Index of the peak of the deepest drawdown on the anchored curve (0 is the anchor); printed only."""
    curve = np.concatenate([[ANCHOR], ANCHOR * np.cumprod(1 + array)])
    trough = int(np.argmin(curve / np.maximum.accumulate(curve)))
    return int(np.argmax(curve[: trough + 1]))


def main() -> None:
    series = []
    for length in LENGTHS:
        returns = returns_for(length)
        array = np.asarray(returns, dtype=float)
        entry = {
            "name": f"d{length}",
            "returns": returns,
            "sharpe_ratio": float(empyrical.sharpe_ratio(array, annualization=ANNUALIZATION)),
            "max_drawdown": float(empyrical.max_drawdown(array)),
            "sharpe_interval": bootstrap_interval(returns),
        }
        series.append(entry)
        print(
            f"{entry['name']}: sharpe {entry['sharpe_ratio']:.6f}, max drawdown {entry['max_drawdown']:.6f} "
            f"from curve index {drawdown_peak(array)}, interval {entry['sharpe_interval']}"
        )
    payload = {
        "empyrical_reloaded": version("empyrical-reloaded"),
        "numpy": version("numpy"),
        "bottleneck": version("bottleneck"),
        "seed": SEED,
        "annualization": ANNUALIZATION,
        "drawdown_anchor": ANCHOR,
        "bootstrap": {"block": BLOCK, "samples": SAMPLES, "seed": BOOTSTRAP_SEED, "level": LEVEL},
        "series": series,
    }
    target = Path(__file__).with_name("metrics_reference.json")
    target.write_text(json.dumps(payload, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(
        f"wrote {target.name}: empyrical-reloaded {payload['empyrical_reloaded']}, numpy {payload['numpy']}"
    )


if __name__ == "__main__":
    main()

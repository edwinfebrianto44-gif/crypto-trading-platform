"""Regenerate es_repro_reference.json for tests/unit/test_research_es_repro.py (not run by the test suite).

Runs the original Phase 2 harness (docs/upgrade/evidence/phase2/runs/backtest/scripts/es_core.py, numpy) on
the recorded month BTCUSDT-15m-2026-11.zip with the reproduction's rules: harness engulfing and RSI14 < 35, no
signal in the first 200 candles, entry next open, exit close t+4, fee 0.1% and slippage 0.05% per side, every
signal counted; in-sample before 2026-11-16 (signal open time). Needs a throwaway venv with numpy, e.g.

    py -3.12 -m venv venv && venv\\Scripts\\pip install numpy==2.5.5
    venv\\Scripts\\python backend\\tests\\unit\\data\\research\\make_es_repro_reference.py
"""

from __future__ import annotations

import io
import json
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[4] / "docs/upgrade/evidence/phase2/runs/backtest/scripts"))
import es_core  # noqa: E402

ZIP = HERE / "BTCUSDT-15m-2026-11.zip"
SPLIT_MS = int(datetime(2026, 11, 16, tzinfo=UTC).timestamp() * 1000)
WARMUP = 200
HORIZON = 4
KEYS = ("n", "hits", "hit_rate", "wilson_lo", "wilson_hi", "mean_net", "median_net", "profit_factor")


def load() -> dict[str, np.ndarray]:
    """``es_core.load_klines`` for one zip outside the harness's data folder."""
    with zipfile.ZipFile(ZIP) as archive:
        text = archive.read(archive.namelist()[0]).decode()
    a = np.loadtxt(io.StringIO(text), delimiter=",", usecols=(0, 1, 2, 3, 4, 5), ndmin=2)
    t = a[:, 0].astype(np.int64)
    t = np.where(t > 10**14, t // 1000, t)
    return {"t": t, "o": a[:, 1], "h": a[:, 2], "l": a[:, 3], "c": a[:, 4], "v": a[:, 5]}


def summary(result: dict[str, np.ndarray]) -> dict[str, float]:
    full = es_core.summarize(result)
    return {key: (int(full[key]) if key in ("n", "hits") else float(full[key])) for key in KEYS}


def main() -> None:
    d = load()
    costs = es_core.Costs(0.001, 0.0005)
    rsi = es_core.rsi_wilder(d["c"], 14)
    sig = es_core.bullish_engulfing(d["o"], d["c"]) & (rsi < 35.0)
    sig[:WARMUP] = False
    idx = np.flatnonzero(sig)
    every = es_core.outcomes(d, idx, HORIZON, costs)
    payload = {
        "source": ZIP.name,
        "harness": "docs/upgrade/evidence/phase2/runs/backtest/scripts/es_core.py",
        "numpy": np.__version__,
        "split_ms": SPLIT_MS,
        "candles": len(d["c"]),
        "signals": idx.tolist(),
        "outcome_indices": every["idx"].tolist(),
        "net": every["net"].tolist(),
        "all": summary(every),
        "in_sample": summary(es_core.outcomes(d, idx[d["t"][idx] < SPLIT_MS], HORIZON, costs)),
        "out_of_sample": summary(es_core.outcomes(d, idx[d["t"][idx] >= SPLIT_MS], HORIZON, costs)),
        "baseline": summary(es_core.outcomes(d, np.arange(WARMUP, len(d["c"])), HORIZON, costs)),
    }
    (HERE / "es_repro_reference.json").write_text(json.dumps(payload, indent=1) + "\n", encoding="utf-8")
    print(f"wrote es_repro_reference.json: {len(idx)} signals, numpy {np.__version__}")


if __name__ == "__main__":
    main()

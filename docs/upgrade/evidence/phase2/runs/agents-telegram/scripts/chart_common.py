"""Shared helpers for the chart benchmarks: load 100 BTCUSDT 1h candles, EMA, S/R levels, peak RSS."""

from __future__ import annotations

import csv
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WIB = timedelta(hours=7)


def load() -> dict[str, list]:
    rows = list(csv.DictReader((ROOT / "data" / "btcusdt_1h_last100.csv").open()))
    return {
        "t": [datetime.fromtimestamp(int(r["open_time"]) / 1000, UTC) + WIB for r in rows],
        "o": [float(r["open"]) for r in rows],
        "h": [float(r["high"]) for r in rows],
        "l": [float(r["low"]) for r in rows],
        "c": [float(r["close"]) for r in rows],
        "v": [float(r["volume"]) for r in rows],
    }


def ema(values: list[float], n: int) -> list[float]:
    k, out, e = 2 / (n + 1), [], None
    for v in values:
        e = v if e is None else v * k + e * (1 - k)
        out.append(e)
    return out


def levels(d: dict[str, list]) -> tuple[float, float]:
    """Illustrative support/resistance: extremes of the last 48 candles."""
    return min(d["l"][-48:]), max(d["h"][-48:])


def peak_rss_mb() -> float | None:
    try:
        import resource  # Linux/macOS

        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024  # KiB -> MiB on Linux
    except ImportError:
        pass
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]

        pmc = PMC()
        pmc.cb = ctypes.sizeof(PMC)
        ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb)
        return pmc.PeakWorkingSetSize / 2**20
    return None


def out_dir() -> Path:
    p = Path(os.environ.get("CHART_OUT", ROOT / "evidence" / "charts"))
    p.mkdir(parents=True, exist_ok=True)
    return p

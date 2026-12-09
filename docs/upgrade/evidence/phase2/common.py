"""Shared helpers for the Phase 2 research scripts. Standard library only.

Large files (kline zips, venvs) live OUTSIDE the repo, by default in the sibling
folder ../ctp-research-tmp/ (override with RESEARCH_DATA_DIR / RESEARCH_VENV_DIR).
Small text results are written to ./results/ next to these scripts.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import time
import urllib.error
import urllib.request
import zipfile
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]  # docs/upgrade/evidence/phase2 -> repo root
SCRATCH = REPO.parent / "ctp-research-tmp"
DATA_DIR = Path(os.environ.get("RESEARCH_DATA_DIR") or SCRATCH / "data")
VENV_DIR = Path(os.environ.get("RESEARCH_VENV_DIR") or SCRATCH / "venvs")
RESULTS = Path(os.environ.get("RESEARCH_RESULTS_DIR") or HERE / "results")
UA = "crypto-trading-platform-research/1.0 (personal research; contact via GitHub edwinfebrianto44-gif)"
KLINES = "https://data.binance.vision/data/spot/monthly/klines"


def fetch(url: str, timeout: float = 60, headers: dict[str, str] | None = None) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def probe(url: str, timeout: float = 20, headers: dict[str, str] | None = None) -> dict[str, object]:
    """GET a URL and return status, latency and body (never raises)."""
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    start = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            return {"status": resp.status, "ms": int((time.monotonic() - start) * 1000), "body": body,
                    "ctype": resp.headers.get("Content-Type", "")}
    except urllib.error.HTTPError as exc:
        return {"status": exc.code, "ms": int((time.monotonic() - start) * 1000), "body": exc.read()[:2000],
                "ctype": exc.headers.get("Content-Type", "") if exc.headers else ""}
    except Exception as exc:
        return {"status": -1, "ms": int((time.monotonic() - start) * 1000),
                "body": f"{type(exc).__name__}: {exc}".encode()[:300], "ctype": ""}


def monthly_klines(symbol: str, interval: str, month: str) -> list[list[str]]:
    """Return SHA-256-verified CSV rows of one Binance spot monthly kline file (cached)."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    name = f"{symbol}-{interval}-{month}.zip"
    url = f"{KLINES}/{symbol}/{interval}/{name}"
    zpath, cpath = DATA_DIR / name, DATA_DIR / f"{name}.CHECKSUM"
    if not zpath.exists():
        zpath.write_bytes(fetch(url))
    if not cpath.exists():
        cpath.write_bytes(fetch(f"{url}.CHECKSUM"))
    expected = cpath.read_text().split()[0].lower()
    actual = hashlib.sha256(zpath.read_bytes()).hexdigest()
    if actual != expected:
        zpath.unlink()
        raise RuntimeError(f"SHA-256 mismatch for {name}: {actual} != {expected}")
    with zipfile.ZipFile(zpath) as zf:
        text = zf.read(zf.namelist()[0]).decode()
    return [row for row in csv.reader(io.StringIO(text)) if row and row[0].isdigit()]


def to_ms(ts: int) -> int:
    """Binance spot files use microseconds from 2025-01-01; normalise to milliseconds."""
    return ts // 1000 if ts > 10**14 else ts


def load_ohlcv(symbol: str, interval: str, months: list[str]) -> dict[str, list[float]]:
    """Columns: time_ms, open, high, low, close, volume, quote_volume, trades, taker_buy_quote."""
    out: dict[str, list[float]] = {
        k: [] for k in ("time_ms", "open", "high", "low", "close", "volume", "quote_volume", "trades",
                        "taker_buy_quote")
    }
    for month in months:
        for r in monthly_klines(symbol, interval, month):
            out["time_ms"].append(float(to_ms(int(r[0]))))
            for key, idx in (("open", 1), ("high", 2), ("low", 3), ("close", 4), ("volume", 5),
                             ("quote_volume", 7), ("trades", 8), ("taker_buy_quote", 10)):
                out[key].append(float(r[idx]))
    return out


def utc(ms: float) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d %H:%M")


def save_json(name: str, payload: object) -> Path:
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / name
    path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8", newline="\n")
    return path


def save_text(name: str, text: str) -> Path:
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / name
    path.write_text(text, encoding="utf-8", newline="\n")
    return path

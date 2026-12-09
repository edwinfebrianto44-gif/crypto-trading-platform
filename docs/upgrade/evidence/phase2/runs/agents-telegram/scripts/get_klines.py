"""Download BTCUSDT 1h klines for 2026-11 from data.binance.vision, verify SHA-256, keep the last 100 rows."""

from __future__ import annotations

import csv
import hashlib
import io
import urllib.request
import zipfile
from pathlib import Path

BASE = "https://data.binance.vision/data/spot/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-2026-11.zip"
DATA = Path(__file__).resolve().parent.parent / "data"
DATA.mkdir(exist_ok=True)

raw = urllib.request.urlopen(BASE, timeout=60).read()  # noqa: S310 - fixed https host
expected = urllib.request.urlopen(BASE + ".CHECKSUM", timeout=60).read().decode().split()[0]  # noqa: S310
actual = hashlib.sha256(raw).hexdigest()
print("zip bytes", len(raw), "sha256 ok" if actual == expected else f"SHA MISMATCH {actual} != {expected}")
(DATA / "BTCUSDT-1h-2026-11.zip").write_bytes(raw)
with zipfile.ZipFile(io.BytesIO(raw)) as zf:
    name = zf.namelist()[0]
    text = zf.read(name).decode()
rows = list(csv.reader(io.StringIO(text)))
if rows and not rows[0][0].isdigit():
    rows = rows[1:]
print("rows", len(rows), "first open_time", rows[0][0], "last", rows[-1][0])
last = rows[-100:]
with (DATA / "btcusdt_1h_last100.csv").open("w", newline="") as fh:
    w = csv.writer(fh)
    w.writerow(["open_time", "open", "high", "low", "close", "volume"])
    for r in last:
        ts = int(r[0])
        # Spot files from 2025 onward use microseconds; older ones milliseconds.
        ms = ts // 1000 if ts > 10**14 else ts
        w.writerow([ms, r[1], r[2], r[3], r[4], r[5]])
print("wrote", DATA / "btcusdt_1h_last100.csv", "timestamp unit:", "microseconds" if int(rows[0][0]) > 10**14 else "milliseconds")

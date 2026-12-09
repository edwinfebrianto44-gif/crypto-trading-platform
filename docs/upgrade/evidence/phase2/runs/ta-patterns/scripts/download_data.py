"""Download monthly klines from data.binance.vision, verify the published SHA-256 CHECKSUM, extract CSV.

Usage: python download_data.py SYMBOL INTERVAL YYYY-MM [SYMBOL INTERVAL YYYY-MM ...]
Writes data/<SYMBOL>-<INTERVAL>-<YYYY-MM>.csv and appends a line to outputs/checksums.txt.
"""
from __future__ import annotations

import hashlib
import io
import sys
import urllib.request
import zipfile
from pathlib import Path

BASE = "https://data.binance.vision/data/spot/monthly/klines"
ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
LOG = ROOT / "outputs" / "checksums.txt"


def get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "ctp-research/0.1"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def fetch(symbol: str, interval: str, month: str) -> None:
    name = f"{symbol}-{interval}-{month}"
    url = f"{BASE}/{symbol}/{interval}/{name}.zip"
    blob = get(url)
    published = get(url + ".CHECKSUM").decode().split()[0].lower()
    actual = hashlib.sha256(blob).hexdigest()
    status = "OK" if actual == published else "MISMATCH"
    (DATA / f"{name}.zip").write_bytes(blob)
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        inner = z.namelist()[0]
        csv = z.read(inner)
    (DATA / f"{name}.csv").write_bytes(csv)
    lines = csv.decode().strip().splitlines()
    line = f"{name}.zip sha256={actual} published={published} {status} bytes={len(blob)} rows={len(lines)} first={lines[0][:60]}"
    print(line)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")
    if status != "OK":
        raise SystemExit(f"checksum mismatch for {name}")


def main() -> None:
    DATA.mkdir(exist_ok=True)
    args = sys.argv[1:]
    for i in range(0, len(args), 3):
        fetch(*args[i : i + 3])


if __name__ == "__main__":
    main()

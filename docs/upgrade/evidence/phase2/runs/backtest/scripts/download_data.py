"""Download Binance spot klines from data.binance.vision, verify SHA-256 against .CHECKSUM, write a manifest.

Stdlib only. Output: data/<path as on server>, outputs/data_manifest.json, outputs/data_inspection.txt
Usage: python download_data.py
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sys
import time
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUT = ROOT / "outputs"
BASE = "https://data.binance.vision/"
S3 = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
TERMS = "Binance Vision Dataset Terms v1.0 (last updated 2026-08-26), CC BY-NC-SA 4.0"
NS = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}


def get(url: str, retries: int = 3) -> bytes:
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(url, timeout=60) as resp:
                return resp.read()
        except Exception as exc:  # noqa: BLE001
            if attempt == retries - 1:
                raise
            print(f"retry {url}: {exc}", file=sys.stderr)
            time.sleep(2 * (attempt + 1))
    raise RuntimeError("unreachable")


def s3_list(prefix: str) -> tuple[list[str], list[str]]:
    """Return (common prefixes, keys) under a prefix (handles pagination via marker)."""
    prefixes: list[str] = []
    keys: list[str] = []
    marker = ""
    while True:
        url = f"{S3}?delimiter=/&prefix={prefix}" + (f"&marker={marker}" if marker else "")
        root = ET.fromstring(get(url))
        prefixes += [p.text for p in root.findall("s3:CommonPrefixes/s3:Prefix", NS)]
        page_keys = [k.text for k in root.findall("s3:Contents/s3:Key", NS)]
        keys += page_keys
        truncated = root.findtext("s3:IsTruncated", default="false", namespaces=NS) == "true"
        if not truncated or not page_keys:
            break
        marker = page_keys[-1]
    return prefixes, keys


def download(path: str) -> dict:
    """Download zip + CHECKSUM, verify, store under data/. Returns manifest entry."""
    url = BASE + path
    target = DATA / path
    target.parent.mkdir(parents=True, exist_ok=True)
    checksum_text = get(url + ".CHECKSUM").decode().strip()
    expected = checksum_text.split()[0].lower()
    if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() == expected:
        blob = target.read_bytes()
    else:
        blob = get(url)
        target.write_bytes(blob)
    actual = hashlib.sha256(blob).hexdigest()
    (target.parent / (target.name + ".CHECKSUM")).write_text(checksum_text + "\n")
    return {
        "url": url,
        "bytes": len(blob),
        "sha256_expected": expected,
        "sha256_actual": actual,
        "verified": actual == expected,
        "downloaded_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "terms": TERMS,
    }


def inspect_zip(path: Path) -> dict:
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        raw = zf.read(names[0]).decode()
    rows = list(csv.reader(io.StringIO(raw)))
    header = None
    if rows and not re.fullmatch(r"\d+", rows[0][0]):
        header = rows[0]
        rows = rows[1:]
    open_times = [int(r[0]) for r in rows]
    digits = sorted({len(r[0]) for r in rows})
    unit = "us" if digits == [16] else "ms" if digits == [13] else f"mixed{digits}"
    scale = 1_000_000 if unit == "us" else 1000
    steps = sorted({b - a for a, b in zip(open_times, open_times[1:])})
    first = datetime.fromtimestamp(open_times[0] / scale, timezone.utc)
    last = datetime.fromtimestamp(open_times[-1] / scale, timezone.utc)
    return {
        "member": names[0],
        "header": header,
        "n_rows": len(rows),
        "n_cols": len(rows[0]),
        "ts_digits": digits,
        "ts_unit": unit,
        "first_open_utc": first.isoformat(),
        "last_open_utc": last.isoformat(),
        "distinct_steps": steps[:5],
        "n_distinct_steps": len(steps),
        "duplicates": len(open_times) - len(set(open_times)),
        "first_row": rows[0],
        "close_time_minus_open_time": int(rows[0][6]) - int(rows[0][0]),
    }


def months(start: str, end: str) -> list[str]:
    y, m = map(int, start.split("-"))
    ey, em = map(int, end.split("-"))
    out = []
    while (y, m) <= (ey, em):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def main() -> None:
    OUT.mkdir(exist_ok=True)
    lines: list[str] = []
    manifest: list[dict] = []

    # 1) Coverage: intervals for BTCUSDT, first/last month for 15m, LUNAUSDT (delisted) coverage.
    prefixes, _ = s3_list("data/spot/monthly/klines/BTCUSDT/")
    lines.append("BTCUSDT monthly kline intervals: " + ", ".join(p.rstrip("/").split("/")[-1] for p in prefixes))
    for sym, tf in (("BTCUSDT", "15m"), ("BTCUSDT", "1m"), ("LUNAUSDT", "1d"), ("LUNCUSDT", "1d"), ("FTTUSDT", "1d")):
        _, keys = s3_list(f"data/spot/monthly/klines/{sym}/{tf}/")
        zips = sorted(k for k in keys if k.endswith(".zip"))
        if zips:
            lines.append(f"{sym} {tf} monthly: {len(zips)} files, first={zips[0].split('/')[-1]} last={zips[-1].split('/')[-1]}")
        else:
            lines.append(f"{sym} {tf} monthly: none")
    _, keys = s3_list("data/spot/daily/klines/BTCUSDT/15m/")
    zips = sorted(k for k in keys if k.endswith(".zip"))
    lines.append(f"BTCUSDT 15m daily: {len(zips)} files, first={zips[0].split('/')[-1]} last={zips[-1].split('/')[-1]}")

    # 2) Downloads.
    paths: list[str] = []
    for mon in ["2024-12", "2025-01"] + months("2025-12", "2026-11"):
        paths.append(f"data/spot/monthly/klines/BTCUSDT/15m/BTCUSDT-15m-{mon}.zip")
    for sym in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"):
        for tf in ("1m", "5m", "15m", "1h"):
            for mon in months("2026-09", "2026-11"):
                p = f"data/spot/monthly/klines/{sym}/{tf}/{sym}-{tf}-{mon}.zip"
                if p not in paths:
                    paths.append(p)
    paths.append("data/spot/daily/klines/BTCUSDT/15m/BTCUSDT-15m-2026-12-08.zip")
    paths.append("data/spot/monthly/klines/LUNAUSDT/1d/LUNAUSDT-1d-2022-05.zip")

    for p in paths:
        try:
            entry = download(p)
        except Exception as exc:  # noqa: BLE001
            lines.append(f"FAILED {p}: {type(exc).__name__}: {exc}")
            continue
        entry.update(inspect_zip(DATA / p))
        manifest.append(entry)
        print(f"{'OK ' if entry['verified'] else 'BAD'} {p} rows={entry['n_rows']} unit={entry['ts_unit']}")
        sys.stdout.flush()

    (OUT / "data_manifest.json").write_text(json.dumps(manifest, indent=1))
    bad = [m["url"] for m in manifest if not m["verified"]]
    lines.append(f"downloaded={len(manifest)} verified={len(manifest) - len(bad)} bad={bad}")
    for m in manifest:
        if any(k in m["url"] for k in ("2024-12", "2025-01", "BTCUSDT-15m-2026-11", "2026-12-08", "LUNA")):
            lines.append(json.dumps({k: m[k] for k in ("url", "bytes", "sha256_actual", "verified", "member", "header",
                                                      "n_rows", "n_cols", "ts_digits", "ts_unit", "first_open_utc",
                                                      "last_open_utc", "distinct_steps", "duplicates",
                                                      "close_time_minus_open_time", "first_row")}))
    gaps = [(m["url"].split("/")[-1], m["n_rows"], m["distinct_steps"]) for m in manifest if m["n_distinct_steps"] > 1]
    lines.append(f"files with irregular steps (gaps): {gaps}")
    (OUT / "data_inspection.txt").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()

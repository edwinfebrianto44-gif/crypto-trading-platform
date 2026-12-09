"""Fetch PyPI JSON metadata for candidate packages (stdlib only).

Usage: python pypi_meta.py > ../outputs/pypi_meta.txt
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

PACKAGES = [
    "backtrader", "backtesting", "vectorbt", "freqtrade", "nautilus_trader", "quantstats",
    "bt", "lib-pybroker", "zipline-reloaded", "hftbacktest", "jesse", "lumibot", "quantstats-lumi",
    "empyrical-reloaded", "pyfolio-reloaded", "arch", "statsmodels", "scipy", "numpy", "pandas",
    "polars", "numba", "ffn", "qstrader", "skfolio", "backtrader-next", "backtrader2", "pip-audit",
    "vectorbtpro",
]


def fetch(name: str) -> dict | None:
    url = f"https://pypi.org/pypi/{name}/json"
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        print(f"## {name}: HTTP {exc.code}")
        return None
    except Exception as exc:  # noqa: BLE001
        print(f"## {name}: {type(exc).__name__}: {exc}")
        return None


def main() -> None:
    print(f"fetched_at_utc={datetime.now(timezone.utc).isoformat(timespec='seconds')}")
    for name in PACKAGES:
        data = fetch(name)
        if data is None:
            continue
        info = data["info"]
        version = info["version"]
        files = data.get("urls", [])
        upload = min((f["upload_time_iso_8601"] for f in files), default="?")
        # recent release dates
        rel = []
        for ver, fl in data.get("releases", {}).items():
            if fl:
                rel.append((min(f["upload_time_iso_8601"] for f in fl), ver))
        rel.sort(reverse=True)
        lic = info.get("license_expression") or (info.get("license") or "")[:80].replace("\n", " ")
        lic_cls = [c.split(" :: ")[-1] for c in info.get("classifiers", []) if c.startswith("License")]
        py_cls = [c.split(" :: ")[-1] for c in info.get("classifiers", []) if c.startswith("Programming Language :: Python :: 3.")]
        print(f"## {name} {version} uploaded={upload[:10]} requires_python={info.get('requires_python')}")
        print(f"   license={lic!r} classifiers={lic_cls} py={py_cls}")
        print(f"   recent={[(d[:10], v) for d, v in rel[:6]]} n_releases={len(rel)}")
        reqs = info.get("requires_dist") or []
        core = [r for r in reqs if "extra ==" not in r]
        print(f"   requires_dist(core)={core}")
        extras = sorted({r.split('extra ==')[-1].strip().strip('\"\'') for r in reqs if 'extra ==' in r})
        if extras:
            print(f"   extras={extras}")
        for f in files:
            print(f"   file {f['filename']} {f['size'] / 1e6:.2f}MB")
        urls = info.get("project_urls") or {}
        print(f"   home={info.get('home_page')} urls={urls}")
        sys.stdout.flush()


if __name__ == "__main__":
    main()

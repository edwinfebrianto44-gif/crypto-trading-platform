"""Fetch PyPI JSON metadata for TA candidates: latest version, upload date, requires_python,
license, project URLs, wheel tags for the latest release and total release count.
Output: outputs/pypi_meta.json and a compact text summary on stdout."""
from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

PKGS = sys.argv[1:] or [
    "TA-Lib", "pandas-ta", "pandas-ta-classic", "ta", "talipp", "stock-indicators",
    "tulipy", "finta", "hexital", "polars-talib", "polars-ta", "smartmoneyconcepts",
    "technical", "pandas-ta-openbb", "numpy", "pandas", "numba",
]
OUT = Path(__file__).resolve().parent.parent / "outputs"


def fetch(name: str) -> dict:
    url = f"https://pypi.org/pypi/{name}/json"
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return json.load(r)
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


def summarize(name: str, data: dict) -> dict:
    if "error" in data:
        return {"name": name, "error": data["error"]}
    info = data["info"]
    ver = info["version"]
    files = data.get("urls", [])
    uploads = sorted(f["upload_time_iso_8601"] for f in files) or [""]
    tags = sorted({f["filename"].split("-", 2)[-1] if f["packagetype"] == "bdist_wheel" else "sdist" for f in files})
    releases = data.get("releases", {})
    # last 6 release versions by upload date
    rel_dates = []
    for v, fl in releases.items():
        if fl:
            rel_dates.append((min(f["upload_time_iso_8601"] for f in fl)[:10], v, any(f.get("yanked") for f in fl)))
    rel_dates.sort()
    return {
        "name": info["name"],
        "version": ver,
        "uploaded": uploads[0][:10],
        "requires_python": info.get("requires_python"),
        "license": (info.get("license") or "")[:80],
        "license_expression": info.get("license_expression"),
        "classifiers_license": [c for c in info.get("classifiers", []) if c.startswith("License")],
        "requires_dist": info.get("requires_dist"),
        "project_urls": info.get("project_urls"),
        "home_page": info.get("home_page"),
        "author": info.get("author") or info.get("author_email"),
        "maintainer": info.get("maintainer") or info.get("maintainer_email"),
        "n_releases": len(rel_dates),
        "last_releases": rel_dates[-6:],
        "files_latest": [f["filename"] for f in files],
        "wheel_tags": tags,
        "yanked": info.get("yanked"),
        "summary": info.get("summary"),
    }


def main() -> None:
    OUT.mkdir(exist_ok=True)
    result = {}
    for p in PKGS:
        s = summarize(p, fetch(p))
        result[p] = s
        if "error" in s:
            print(f"{p}: {s['error']}")
            continue
        print(f"== {s['name']} {s['version']} ({s['uploaded']}) py={s['requires_python']} lic={s['license_expression'] or s['license'][:40]!r} {s['classifiers_license']}")
        print(f"   releases={s['n_releases']} last={s['last_releases'][-3:]}")
        print(f"   deps={s['requires_dist']}")
        print(f"   urls={s['project_urls'] or s['home_page']}")
        print(f"   files={len(s['files_latest'])} sample={[f for f in s['files_latest'] if 'manylinux' in f and 'cp312' in f][:3] or s['files_latest'][:3]}")
    name = "pypi_meta.json" if len(sys.argv) == 1 else "pypi_meta_extra.json"
    (OUT / name).write_text(json.dumps(result, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()

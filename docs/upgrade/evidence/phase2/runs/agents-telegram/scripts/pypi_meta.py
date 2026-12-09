"""Fetch PyPI metadata (version, upload date, requires_python, license, requires_dist) for candidates.

Writes evidence/pypi_meta.json and evidence/pypi_meta.md. Uses only the stdlib.
"""

from __future__ import annotations

import json
import sys
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "evidence"
OUT.mkdir(exist_ok=True)

# (name, version or None for latest)
PACKAGES = [
    ("langgraph", "1.3.0"),
    ("langgraph-checkpoint", None),
    ("langgraph-checkpoint-postgres", None),
    ("langgraph-checkpoint-redis", None),
    ("langgraph-checkpoint-sqlite", None),
    ("langgraph-prebuilt", None),
    ("langgraph-sdk", None),
    ("langchain-core", None),
    ("langchain-google-genai", None),
    ("langsmith", None),
    ("pydantic-ai", "2.80.0"),
    ("pydantic-ai-slim", "2.80.0"),
    ("pydantic-graph", None),
    ("google-genai", "3.8.0"),
    ("python-telegram-bot", "22.8"),
    ("aiogram", "3.34.0"),
    ("aiohttp", None),
    ("matplotlib", None),
    ("mplfinance", "0.12.10b0"),
    ("pandas", None),
    ("numpy", None),
    ("pillow", None),
    ("mcp", "2.3.0"),
    ("apscheduler", None),
    ("pip-audit", "2.10.1"),
    ("httpx", None),
    ("pydantic", None),
    ("websockets", None),
    ("redis", None),
]


def fetch(name: str, version: str | None) -> dict:
    url = f"https://pypi.org/pypi/{name}/{version}/json" if version else f"https://pypi.org/pypi/{name}/json"
    with urllib.request.urlopen(url, timeout=30) as resp:  # noqa: S310 - fixed https host
        data = json.load(resp)
    info = data["info"]
    files = data.get("urls", [])
    upload = min((f["upload_time_iso_8601"] for f in files), default=None)
    wheels = sorted({f["filename"].split("-")[-1].replace(".whl", "") for f in files if f["packagetype"] == "bdist_wheel"})
    # latest overall version (for "is a newer release available?")
    latest = None
    if version:
        with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/json", timeout=30) as resp:  # noqa: S310
            latest_data = json.load(resp)
        latest = latest_data["info"]["version"]
        rel = latest_data["releases"].get(latest_data["info"]["version"], [])
        latest_upload = min((f["upload_time_iso_8601"] for f in rel), default=None)
    else:
        latest = info["version"]
        latest_upload = upload
    classifiers = [c for c in info.get("classifiers") or [] if c.startswith(("License", "Development Status", "Programming Language :: Python :: 3.12"))]
    return {
        "name": info["name"],
        "version": info["version"],
        "upload_time": upload,
        "latest": latest,
        "latest_upload": latest_upload,
        "requires_python": info.get("requires_python"),
        "license": (info.get("license") or "")[:120],
        "license_expression": info.get("license_expression"),
        "classifiers": classifiers,
        "requires_dist": info.get("requires_dist") or [],
        "wheel_tags": wheels[:12],
        "home": info.get("home_page") or (info.get("project_urls") or {}),
    }


def main() -> int:
    results = []
    for name, version in PACKAGES:
        try:
            results.append(fetch(name, version))
        except Exception as exc:  # noqa: BLE001
            results.append({"name": name, "version": version, "error": f"{type(exc).__name__}: {exc}"})
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    (OUT / "pypi_meta.json").write_text(json.dumps({"fetched": stamp, "packages": results}, indent=2), encoding="utf-8")
    lines = [f"# PyPI metadata (fetched {stamp} from https://pypi.org/pypi/<name>/<version>/json)", ""]
    for r in results:
        if "error" in r:
            lines.append(f"## {r['name']} {r['version']}: ERROR {r['error']}")
            continue
        lines.append(f"## {r['name']} {r['version']} (uploaded {r['upload_time']}; latest {r['latest']} {r['latest_upload']})")
        lines.append(f"- requires_python: {r['requires_python']}")
        lines.append(f"- license: {r['license']!r} license_expression: {r['license_expression']!r}")
        lines.append(f"- classifiers: {r['classifiers']}")
        lines.append(f"- wheel tags: {r['wheel_tags']}")
        lines.append("- requires_dist:")
        for d in r["requires_dist"]:
            lines.append(f"  - {d}")
        lines.append("")
    (OUT / "pypi_meta.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())

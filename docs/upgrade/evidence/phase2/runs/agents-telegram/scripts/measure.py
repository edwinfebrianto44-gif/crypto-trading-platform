"""Measure installed size, distribution count, import time and pip-audit result for each venv.

Usage: python measure.py <venv-name> [...]
Writes evidence/measure_<name>.json and prints a one-line summary per venv (delta vs venv 'base').
"""

from __future__ import annotations

import json
import statistics
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EV = ROOT / "evidence"
IMPORTS = {
    "base": "import httpx, pydantic, redis.asyncio, sqlalchemy.ext.asyncio, structlog, asyncpg",
    "genai": "from google import genai; from google.genai import types",
    "pydai": "import pydantic_ai; from pydantic_ai.models.google import GoogleModel",
    "langgraph": "from langgraph.graph import StateGraph; from langgraph.checkpoint.memory import InMemorySaver; "
                 "from langgraph.types import interrupt, Command",
    "ptbnopin": "import telegram.ext",
    "aiogram": "import aiogram; from aiogram import Dispatcher; from aiogram.fsm.storage.memory import MemoryStorage",
    "mpl": "import matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot",
    "mplfinance": "import matplotlib; matplotlib.use('Agg'); import mplfinance",
    "pillow": "from PIL import Image, ImageDraw, ImageFont",
}


def site_packages(name: str) -> Path:
    return ROOT / "venvs" / name / "Lib" / "site-packages"


def dir_size(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def dists(path: Path) -> list[str]:
    out = []
    for d in path.glob("*.dist-info"):
        stem = d.name[: -len(".dist-info")]
        out.append(stem)
    return sorted(out)


def import_time(name: str, stmt: str, runs: int = 6) -> float:
    py = ROOT / "venvs" / name / "Scripts" / "python.exe"
    code = f"import time; t=time.perf_counter(); {stmt}; print(time.perf_counter()-t)"
    times = []
    for _ in range(runs):
        r = subprocess.run([str(py), "-c", code], capture_output=True, text=True, timeout=180, check=False)
        if r.returncode != 0:
            raise RuntimeError(f"{name}: import failed: {r.stderr[-800:]}")
        times.append(float(r.stdout.strip().splitlines()[-1]))
    return statistics.median(times[1:])  # drop the first (cold cache) run


def pip_audit(name: str) -> dict:
    exe = ROOT / "venvs" / "tools" / "Scripts" / "pip-audit.exe"
    r = subprocess.run([str(exe), "--path", str(site_packages(name)), "-f", "json", "--progress-spinner", "off"],
                       capture_output=True, text=True, timeout=600, check=False)
    try:
        data = json.loads(r.stdout)
    except json.JSONDecodeError:
        return {"error": (r.stderr or r.stdout)[-1500:], "returncode": r.returncode}
    deps = data.get("dependencies", [])
    vulns = [{"name": d["name"], "version": d.get("version"), "vulns": [v["id"] for v in d.get("vulns", [])]}
             for d in deps if d.get("vulns")]
    skipped = [{"name": d["name"], "reason": d.get("skip_reason")} for d in deps if d.get("skip_reason")]
    return {"audited": len(deps), "vulnerable": vulns, "skipped": skipped, "returncode": r.returncode}


def main() -> int:
    base_sp = site_packages("base")
    base_size = dir_size(base_sp)
    base_dists = set(dists(base_sp))
    for name in sys.argv[1:]:
        sp = site_packages(name)
        size = dir_size(sp)
        ds = dists(sp)
        extra = sorted(set(ds) - base_dists)
        try:
            it = import_time(name, IMPORTS[name])
        except RuntimeError as exc:
            print(f"{name}: {str(exc)[-300:]}")
            it = float("nan")
        audit = pip_audit(name)
        result = {
            "venv": name,
            "site_packages_bytes": size,
            "delta_vs_base_bytes": size - base_size if name != "base" else 0,
            "dist_count": len(ds),
            "new_dists_vs_base": extra,
            "new_dist_count": len(extra),
            "import_stmt": IMPORTS[name],
            "import_s_median": round(it, 3),
            "pip_audit": audit,
        }
        (EV / f"measure_{name}.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
        vul = audit.get("vulnerable") if "error" not in audit else audit
        print(f"{name}: size={size/1e6:.1f}MB delta={result['delta_vs_base_bytes']/1e6:.1f}MB dists={len(ds)} "
              f"new={len(extra)} import={it:.3f}s audit_audited={audit.get('audited')} vulnerable={vul}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Create one isolated venv per candidate group, then measure and audit it.

Usage:  python docs/upgrade/evidence/phase2/setup_venvs.py [name ...]
Venvs go to ../ctp-research-tmp/venvs (outside the repo). For every venv this records:
pip exit code (resolver conflicts), install time, site-packages size above an empty venv,
number of distributions, import time of the main module (best of 3) and pip-audit findings
(run with the project's own pip-audit against the frozen requirements).
Writes results/venvs.json and results/venvs.md.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from common import REPO, RESULTS, VENV_DIR, save_json, save_text

# Runtime pins of backend/requirements.txt at 67df851: candidates for the services are installed
# together with them so the resolver reports real conflicts.
PROJECT_PINS = [
    "sqlalchemy[asyncio]==2.1.10", "asyncpg==0.32.0", "redis==8.2.0", "pydantic==2.14.4",
    "pydantic-settings==2.16.4", "structlog==26.1.0", "pyyaml==6.0.4", "httpx==0.29.0", "websockets==17.4",
]
SPECS: dict[str, tuple[list[str], list[str]]] = {
    "empty": ([], []),
    "base": (PROJECT_PINS, ["pydantic", "httpx"]),
    "ta": (["numpy", "pandas", "TA-Lib==0.8.4", "ta==0.11.0", "talipp==2.7.0"], ["numpy", "talib", "pandas", "ta", "talipp"]),
    "pandasta": (["pandas-ta==0.4.71b0"], ["pandas_ta"]),
    "bt": (["numpy", "pandas", "backtesting==0.6.6", "backtrader==1.9.78.123"], ["backtesting", "backtrader"]),
    "vbt": (["vectorbt==1.2.2"], ["vectorbt"]),
    "md": (["ccxt==4.5.96", "yfinance==1.8.0"], ["ccxt", "yfinance"]),
    "news": (["feedparser==6.0.14", "trafilatura==2.4.0", "vaderSentiment==3.3.2"],
             ["feedparser", "trafilatura", "vaderSentiment.vaderSentiment"]),
    "langgraph": (["langgraph==1.3.0", *PROJECT_PINS], ["langgraph.graph"]),
    "genai": (["google-genai==3.8.0", *PROJECT_PINS], ["google.genai"]),
    "pydanticai": (["pydantic-ai-slim[google]==2.80.0", *PROJECT_PINS], ["pydantic_ai"]),
    "ptb": (["python-telegram-bot==22.8", *PROJECT_PINS], ["telegram.ext"]),
    "aiogram": (["aiogram==3.34.0", *PROJECT_PINS], ["aiogram"]),
    "chart": (["numpy", "matplotlib", "mplfinance==0.12.10b0"], ["matplotlib.pyplot", "mplfinance"]),
}
PIP_AUDIT = REPO / "backend" / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def vpython(name: str) -> Path:
    return VENV_DIR / name / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def site_size(name: str) -> int:
    root = VENV_DIR / name / ("Lib" if os.name == "nt" else "lib")
    return sum(p.stat().st_size for p in root.rglob("*") if p.is_file())


def run(cmd: list[str], timeout: int = 1500) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)


def install(name: str) -> dict[str, object]:
    packages, _ = SPECS[name]
    py = vpython(name)
    start = time.monotonic()
    if not py.exists():
        run([sys.executable, "-m", "venv", str(VENV_DIR / name)])
    proc = run([str(py), "-m", "pip", "install", "--disable-pip-version-check", "--no-input", *packages]) if packages else None
    elapsed = round(time.monotonic() - start, 1)
    result: dict[str, object] = {"packages": packages, "install_s": elapsed,
                                 "pip_exit": proc.returncode if proc else 0}
    if proc and proc.returncode != 0:
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-12:]
        result["pip_error"] = tail
    print(f"{name:11} pip_exit={result['pip_exit']} {elapsed}s", flush=True)
    return result


def measure(name: str, result: dict[str, object], empty_size: int) -> None:
    py = vpython(name)
    listing = run([str(py), "-m", "pip", "list", "--format=json", "--disable-pip-version-check"])
    dists = json.loads(listing.stdout or "[]")
    result["dists"] = len([d for d in dists if d["name"].lower() not in {"pip", "setuptools"}])
    result["versions"] = {d["name"]: d["version"] for d in dists}
    result["size_mb"] = round((site_size(name) - empty_size) / 1e6, 1)
    imports = {}
    for module in SPECS[name][1]:
        best = None
        for _ in range(3):
            code = f"import time;t=time.perf_counter();import {module};print(time.perf_counter()-t)"
            proc = run([str(py), "-c", code], timeout=300)
            if proc.returncode != 0:
                imports[module] = "ERROR: " + (proc.stderr.strip().splitlines() or ["?"])[-1][:200]
                break
            value = float(proc.stdout.strip().splitlines()[-1])
            best = value if best is None else min(best, value)
        else:
            imports[module] = round(best * 1000)  # type: ignore[operator]
    result["import_ms"] = imports
    freeze = run([str(py), "-m", "pip", "freeze", "--disable-pip-version-check"]).stdout
    req = VENV_DIR / f"{name}.freeze.txt"
    req.write_text(freeze, encoding="utf-8")
    if freeze.strip():
        audit = run([str(PIP_AUDIT), "-m", "pip_audit", "-r", str(req), "--no-deps", "--disable-pip",
                     "-f", "json", "--progress-spinner", "off"], timeout=600)
        try:
            report = json.loads(audit.stdout)
            vulns = [f"{d['name']} {d['version']}: {v['id']} (fix {','.join(v.get('fix_versions') or []) or '-'})"
                     for d in report.get("dependencies", []) for v in d.get("vulns", [])]
            result["pip_audit"] = vulns or "0 known vulnerabilities"
        except ValueError:
            result["pip_audit"] = "ERROR: " + (audit.stderr.strip().splitlines() or ["?"])[-1][:200]
    print(f"{name:11} dists={result['dists']} size={result['size_mb']}MB import={imports} audit={result.get('pip_audit')}",
          flush=True)


def main() -> None:
    names = sys.argv[1:] or list(SPECS)
    VENV_DIR.mkdir(parents=True, exist_ok=True)
    install("empty")
    empty_size = site_size("empty")
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = dict(zip(names, pool.map(install, names), strict=True))
    for name in names:
        if name != "empty":
            measure(name, results[name], empty_size)
    previous = {}
    out_json = RESULTS / "venvs.json"
    if out_json.exists():
        previous = json.loads(out_json.read_text(encoding="utf-8"))
    previous.update(results)
    save_json("venvs.json", previous)
    base = previous.get("base", {})
    lines = [
        "# Venv per kandidat: resolusi, ukuran, import, pip-audit",
        "",
        f"Python {sys.version.split()[0]} ({sys.platform}). Ukuran = site-packages dikurangi venv kosong.",
        "Grup yang memuat pin runtime proyek (`base`) menunjukkan konflik resolver dan tambahan di atas `base`.",
        "pip-audit memeriksa hasil `pip freeze` (pip/setuptools tidak termasuk). Import ms di Windows dengan",
        "antivirus aktif; angka Linux/Docker ada di runs/agents-telegram/evidence/docker_measure.txt.",
        "",
        "| Venv | Paket | pip exit | Distribusi | Ukuran MB | Tambahan vs base | Import ms | pip-audit |",
        "|---|---|---:|---:|---:|---|---|---|",
    ]
    for name, res in previous.items():
        if name == "empty":
            continue
        pinned = any(p in PROJECT_PINS for p in res.get("packages", [])) and name != "base"
        extra = ""
        if pinned and base and "dists" in res and res.get("pip_exit") == 0:
            extra = f"+{res['dists'] - base['dists']} dist, +{round(res['size_mb'] - base['size_mb'], 1)} MB"
        pkgs = ", ".join(p for p in res.get("packages", []) if p not in PROJECT_PINS) or "pin proyek"
        audit = res.get("pip_audit", "")
        audit_text = audit if isinstance(audit, str) else "; ".join(audit)
        lines.append(f"| {name} | {pkgs} | {res.get('pip_exit')} | {res.get('dists', '')} | {res.get('size_mb', '')} "
                     f"| {extra} | {res.get('import_ms', '')} | {audit_text} |")
        if res.get("pip_error"):
            lines.append(f"|  | pip error: `{' / '.join(res['pip_error'])[-400:]}` |  |  |  |  |  |  |")
    save_text("venvs.md", "\n".join(lines) + "\n")


if __name__ == "__main__":
    main()

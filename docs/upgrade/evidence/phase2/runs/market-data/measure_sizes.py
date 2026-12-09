"""Install-size and import-time measurement for a venv. Usage: python measure_sizes.py <venv_dir> <module> [<pkg>...]"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path


def dir_size(p: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(p):
        for f in files:
            try:
                total += (Path(root) / f).stat().st_size
            except OSError:
                pass
    return total


def main() -> None:
    venv = Path(sys.argv[1]).resolve()
    module = sys.argv[2]
    pkgs = sys.argv[3:]
    site = venv / "Lib" / "site-packages"
    entries = {}
    for child in site.iterdir():
        if child.is_dir() and not child.name.endswith((".dist-info", "__pycache__")):
            entries[child.name] = dir_size(child)
    pip_and_setuptools = sum(v for k, v in entries.items() if k.startswith(("pip", "setuptools", "_distutils")))
    out = {
        "venv": str(venv),
        "site_packages_total_MB": round(dir_size(site) / 1e6, 1),
        "site_packages_minus_pip_MB": round((dir_size(site) - pip_and_setuptools) / 1e6, 1),
        "largest_MB": {k: round(v / 1e6, 1) for k, v in sorted(entries.items(), key=lambda kv: -kv[1])[:10]},
        "selected_MB": {p: round(entries.get(p, 0) / 1e6, 1) for p in pkgs},
    }
    py = venv / "Scripts" / "python.exe"
    times = []
    for _ in range(3):
        t0 = time.perf_counter()
        subprocess.run([str(py), "-c", f"import {module}"], check=True)
        times.append(round(time.perf_counter() - t0, 2))
    out[f"cold_process_import_{module}_s_x3"] = times
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()

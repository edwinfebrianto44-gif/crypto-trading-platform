"""Install-size report per candidate venv: total site-packages size minus pip, plus per-distribution size from RECORD.
Run with any python: python size_report.py <venv_dir> [<venv_dir> ...]  -> prints JSON, appends to evidence/install_sizes.json
"""
import csv
import json
import os
import sys
from pathlib import Path

OUT = Path(__file__).parent / "evidence" / "install_sizes.json"


def dir_size(p: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(p):
        for f in files:
            try:
                total += (Path(root) / f).stat().st_size
            except OSError:
                pass
    return total


def site_packages(venv: Path) -> Path:
    win = venv / "Lib" / "site-packages"
    if win.exists():
        return win
    return next((venv / "lib").glob("python3*/site-packages"))


def dist_sizes(sp: Path) -> dict:
    res = {}
    for di in sp.glob("*.dist-info"):
        rec = di / "RECORD"
        name = di.name.rsplit("-", 1)[0]
        total = 0
        if rec.exists():
            with rec.open(encoding="utf-8", errors="replace") as f:
                for row in csv.reader(f):
                    if not row:
                        continue
                    fp = (sp / row[0]).resolve()
                    try:
                        total += fp.stat().st_size
                    except OSError:
                        pass
        res[name] = total
    return res


def main():
    data = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    for v in sys.argv[1:]:
        venv = Path(v)
        sp = site_packages(venv)
        total = dir_size(sp)
        ds = dist_sizes(sp)
        pip_size = sum(s for n, s in ds.items() if n.lower().startswith(("pip-", "pip")) and n.lower().split("-")[0] == "pip")
        mb = {n: round(s / 1e6, 2) for n, s in sorted(ds.items(), key=lambda x: -x[1])}
        entry = {"site_packages_total_mb": round(total / 1e6, 1), "excluding_pip_mb": round((total - pip_size) / 1e6, 1),
                 "dists": len(ds) - (1 if pip_size else 0), "top": dict(list(mb.items())[:12])}
        data[venv.name] = entry
        print(venv.name, json.dumps(entry))
    OUT.write_text(json.dumps(data, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()

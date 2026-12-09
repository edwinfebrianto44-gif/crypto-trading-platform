"""Installed size per distribution (sum of RECORD files) for a site-packages dir.
Usage: python pkg_sizes.py SITE_PACKAGES [DIST_TO_DETAIL ...]"""
import importlib.metadata as md
import sys
from pathlib import Path

sp = Path(sys.argv[1]).resolve()
detail = {d.lower() for d in sys.argv[2:]}
rows = []
for dist in md.distributions(path=[str(sp)]):
    total = 0
    files = []
    for f in dist.files or []:
        p = (sp / f).resolve()
        if p.exists() and p.is_file():
            s = p.stat().st_size
            total += s
            files.append((s, str(f)))
    rows.append((total, dist.metadata["Name"], dist.version, files))
rows.sort(reverse=True)
grand = sum(r[0] for r in rows)
print(f"site-packages {sp}: {grand / 1e6:.1f} MB in {len(rows)} distributions")
for total, name, ver, files in rows:
    print(f"  {total / 1e6:8.2f} MB  {name}=={ver}")
    if name.lower() in detail:
        for s, f in sorted(files, reverse=True)[:5]:
            print(f"             {s / 1e6:7.2f} MB {f}")

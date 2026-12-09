"""Summarise downloaded file sizes per interval from outputs/data_manifest.json."""
import json
from collections import defaultdict
from pathlib import Path

root = Path(__file__).resolve().parents[1]
m = json.load(open(root / "outputs" / "data_manifest.json"))
agg = defaultdict(list)
for e in m:
    parts = e["url"].split("/")
    kind, tf = parts[5], parts[-2]
    agg[(kind, tf)].append((e["bytes"], e["n_rows"]))
for (kind, tf), v in sorted(agg.items()):
    b = [x[0] for x in v]
    r = [x[1] for x in v]
    print(f"{kind:7s} {tf:4s} files={len(v):3d} zip_kB min={min(b)/1e3:.0f} max={max(b)/1e3:.0f} "
          f"mean={sum(b)/len(b)/1e3:.0f} rows/file~{sum(r)/len(r):.0f}")
print("verified", sum(e["verified"] for e in m), "of", len(m), "total_MB", round(sum(e["bytes"] for e in m) / 1e6, 1))

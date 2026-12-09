"""Run bench.py for each implementation in a fresh interpreter. Usage: python run_bench.py OUTFILE IMPL [IMPL ...]
Uses the current interpreter (sys.executable)."""
import json
import subprocess
import sys
from pathlib import Path

here = Path(__file__).resolve().parent
out = Path(sys.argv[1])
rows = []
for impl in sys.argv[2:]:
    r = subprocess.run([sys.executable, str(here / "bench.py"), impl, "5"], capture_output=True, text=True, cwd=here)
    line = (r.stdout.strip().splitlines() or [""])[-1]
    try:
        rows.append(json.loads(line))
        print(line)
    except json.JSONDecodeError:
        rows.append({"impl": impl, "error": (r.stderr or r.stdout)[-600:]})
        print(impl, "ERROR", (r.stderr or r.stdout)[-600:])
with out.open("a", encoding="utf-8") as f:
    for row in rows:
        f.write(json.dumps(row) + "\n")

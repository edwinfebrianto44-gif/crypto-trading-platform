"""Summarise pip-audit JSON outputs: audited packages and any vulnerabilities."""
import json
import sys
from pathlib import Path

for f in sys.argv[1:]:
    d = json.loads(Path(f).read_text(encoding="utf-8"))
    deps = d["dependencies"]
    print(f"== {Path(f).name}: {len(deps)} packages audited")
    print("   " + ", ".join(f"{x['name']}=={x.get('version')}" for x in deps))
    vul = [(x["name"], x.get("version"), sorted({v["id"] for v in x.get("vulns", [])})) for x in deps if x.get("vulns")]
    print("   vulnerable:", vul or "none")
    skipped = [x for x in deps if x.get("skip_reason")]
    if skipped:
        print("   skipped:", [(x["name"], x["skip_reason"]) for x in skipped])

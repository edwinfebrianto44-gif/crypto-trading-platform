"""Summarise pip-audit JSON output files given on the command line."""

from __future__ import annotations

import json
import sys

for path in sys.argv[1:]:
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    deps = data["dependencies"]
    vuln = [(d["name"], d.get("version"), sorted({v["id"] for v in d.get("vulns", [])})) for d in deps if d.get("vulns")]
    print(f"== {path}: {len(deps)} packages audited")
    print("   " + ", ".join(f"{d['name']}=={d.get('version')}" for d in deps))
    print(f"   vulnerable: {vuln if vuln else 'none'}")
    skipped = [(d["name"], d.get("skip_reason")) for d in deps if d.get("skip_reason")]
    if skipped:
        print(f"   skipped: {skipped}")

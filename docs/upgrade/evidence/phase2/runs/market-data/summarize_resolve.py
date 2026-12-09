"""Summarise a pip --dry-run --report JSON: resolved package list."""

from __future__ import annotations

import json
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    data = json.load(fh)
items = sorted((i["metadata"]["name"].lower(), i["metadata"]["version"]) for i in data["install"])
print(f"{len(items)} packages resolved without conflict:")
print(", ".join(f"{n}=={v}" for n, v in items))

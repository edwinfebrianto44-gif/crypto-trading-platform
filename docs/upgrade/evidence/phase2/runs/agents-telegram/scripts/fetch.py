"""Fetch public URLs (raw GitHub files, docs) to evidence/web/ and optionally grep lines.

Usage: python fetch.py <name> <url> [pattern ...]
"""

from __future__ import annotations

import re
import sys
import urllib.request
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "evidence" / "web"
OUT.mkdir(parents=True, exist_ok=True)


def main() -> int:
    name, url, *patterns = sys.argv[1:]
    req = urllib.request.Request(url, headers={"User-Agent": "ctp-research/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=40) as resp:  # noqa: S310 - public https URLs only
            body = resp.read().decode("utf-8", errors="replace")
            status = resp.status
    except Exception as exc:  # noqa: BLE001
        print(f"{name}: ERROR {type(exc).__name__}: {exc}")
        return 1
    (OUT / name).write_text(body, encoding="utf-8")
    print(f"{name}: HTTP {status}, {len(body)} chars -> evidence/web/{name}")
    for pat in patterns:
        rx = re.compile(pat, re.IGNORECASE)
        for i, line in enumerate(body.splitlines(), 1):
            if rx.search(line):
                print(f"  [{pat}] L{i}: {line.strip()[:240]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

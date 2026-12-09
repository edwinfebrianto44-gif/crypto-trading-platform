"""Download selected TA-Lib C sources (BSD-3-Clause) from GitHub raw for evidence, then print the
core pattern logic lines (TA_CANDLEAVERAGE comparisons) and the candle default settings table."""
from __future__ import annotations

import re
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DST = ROOT / "data" / "talib_src"
BASE = "https://raw.githubusercontent.com/TA-Lib/ta-lib/main/src"
FILES = [
    "ta_common/ta_global.c",
] + [f"ta_func/ta_CDL{n}.c" for n in (
    "HAMMER", "HANGINGMAN", "INVERTEDHAMMER", "SHOOTINGSTAR", "ENGULFING", "MORNINGSTAR", "EVENINGSTAR",
    "PIERCING", "DARKCLOUDCOVER", "3WHITESOLDIERS", "3BLACKCROWS", "DOJI", "SPINNINGTOP",
    "RISEFALL3METHODS", "HARAMI", "MATCHINGLOW",
)]


def main() -> None:
    DST.mkdir(parents=True, exist_ok=True)
    for rel in FILES:
        name = rel.split("/")[-1]
        path = DST / name
        if not path.exists():
            with urllib.request.urlopen(f"{BASE}/{rel}", timeout=60) as r:
                path.write_bytes(r.read())
        print(f"{name}: {path.stat().st_size} bytes")


if __name__ == "__main__":
    main()

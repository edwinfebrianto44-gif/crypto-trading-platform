"""Fetch TA-Lib ta_MACD.c / ta_EMA.c / ta_RSI.c / ta_ATR.c and print the seeding-related lines."""
import re
import urllib.request
from pathlib import Path

DST = Path(__file__).resolve().parent.parent / "data" / "talib_src"
BASE = "https://raw.githubusercontent.com/TA-Lib/ta-lib/main/src/ta_func/"
PATTERNS = {
    "ta_MACD.c": r"INT_EMA\(|startIdx-lookbackSignal|tempInteger|lookbackSignal\s*=|optInFastPeriod\s*=\s*12|fix",
    "ta_EMA.c": r"today = startIdx-lookbackTotal|prevMA = tempReal|TA_COMPATIBILITY|prevMA = inReal\[0\]",
    "ta_RSI.c": r"Wilder|prevGain /= |prevLoss /= |TA_COMPATIBILITY_METASTOCK|unstable",
    "ta_ATR.c": r"SMA|prevATR = |unstable|TRANGE",
}
for name, rx in PATTERNS.items():
    p = DST / name
    if not p.exists():
        with urllib.request.urlopen(BASE + name, timeout=60) as r:
            p.write_bytes(r.read())
    print(f"===== {name} ({p.stat().st_size} bytes)")
    r = re.compile(rx)
    shown = 0
    for i, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if r.search(line):
            print(f"{i:5d}: {line.strip()[:150]}")
            shown += 1
            if shown > 14:
                break

"""Print the first pattern-condition statement (outInteger[outIdx++] = ...) of each downloaded TA-Lib CDL file."""
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "data" / "talib_src"
for name in ("ta_CDLDOJI.c", "ta_CDLSPINNINGTOP.c", "ta_CDLSHOOTINGSTAR.c", "ta_CDLINVERTEDHAMMER.c",
             "ta_CDLPIERCING.c", "ta_CDLDARKCLOUDCOVER.c", "ta_CDLHARAMI.c", "ta_CDLMATCHINGLOW.c"):
    lines = (SRC / name).read_text(encoding="utf-8", errors="replace").splitlines()
    i = next(k for k, l in enumerate(lines) if "outInteger[outIdx++]" in l)
    print(f"===== {name}:{i + 1}")
    for l in lines[i : i + 9]:
        print("   " + l.strip()[:230])
        if l.strip().endswith(";") and "outInteger" not in l and ")" in l and l.strip().startswith("((") is False:
            pass

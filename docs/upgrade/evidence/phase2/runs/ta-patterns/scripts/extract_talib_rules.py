"""Print the first 'Must have' rule comment of every downloaded TA-Lib CDL source, plus the line
number and the settings it references (BodyLong, ShadowVeryShort, Near ...). Also report whether the
function body references any trend measure (e.g. a moving average) or only prior candles."""
from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "data" / "talib_src"
SETTINGS = ["BodyLong", "BodyVeryLong", "BodyShort", "BodyDoji", "ShadowLong", "ShadowVeryLong",
            "ShadowShort", "ShadowVeryShort", "Near", "Far", "Equal"]


def main() -> None:
    for path in sorted(SRC.glob("ta_CDL*.c")):
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        idx = next((i for i, l in enumerate(lines) if "Must have" in l or "Must be" in l), None)
        print(f"===== {path.name} (line {idx + 1 if idx is not None else '?'})")
        if idx is not None:
            block = []
            for l in lines[idx: idx + 16]:
                s = l.strip()
                if s.startswith("*/"):
                    break
                block.append(s.lstrip("* ").rstrip())
            print("   " + "\n   ".join(b for b in block if b))
        text = "\n".join(lines)
        # restrict to the main TA_CDLxxx function (first occurrence up to the streaming section)
        used = [s for s in SETTINGS if re.search(rf"\b{s}_avgPeriod\b|TA_{s}\b", text)]
        trend = bool(re.search(r"TA_MA\(|TA_EMA|TA_SMA|trend", text, re.I))
        print(f"   settings used: {used}; mentions 'trend'/MA: {trend}")
        m = re.search(r"penetration", text)
        if m:
            d = re.search(r"optInPenetration\s*=\s*([0-9.e+-]+)|default.*?([0-9.]+)", text)
            print("   has optInPenetration parameter")


if __name__ == "__main__":
    main()

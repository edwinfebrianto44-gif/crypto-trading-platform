"""Quote what the TA-Lib C source says about trend context and candle thresholds (stdlib only).

Usage:  python docs/upgrade/evidence/phase2/talib_source_check.py
Fetches files from raw.githubusercontent.com/TA-Lib/ta-lib (default branch) and writes
results/talib_source.md with the matching comment lines (short excerpts, with file links).
"""

from __future__ import annotations

import re

from common import probe, save_text

RAW = "https://raw.githubusercontent.com/TA-Lib/ta-lib/HEAD/src"
FILES = ["CDLHAMMER", "CDLHANGINGMAN", "CDLINVERTEDHAMMER", "CDLSHOOTINGSTAR", "CDLENGULFING", "CDLPIERCING",
         "CDLDARKCLOUDCOVER", "CDLMORNINGSTAR", "CDLEVENINGSTAR", "CDL3WHITESOLDIERS", "CDL3BLACKCROWS",
         "CDLDOJI", "CDLSPINNINGTOP", "CDLRISEFALL3METHODS", "CDLHARAMI"]


def main() -> None:
    lines = ["# TA-Lib C source: trend context & candle settings", "",
             "Kutipan baris komentar pendek dari source TA-Lib (BSD), diambil otomatis.", ""]
    for name in FILES:
        url = f"{RAW}/ta_func/ta_{name}.c"
        res = probe(url)
        if res["status"] != 200:
            lines.append(f"- `{name}`: HTTP {res['status']}")
            continue
        text = res["body"].decode("utf-8", "replace")  # type: ignore[union-attr]
        rows = text.splitlines()
        start = next((i for i, ln in enumerate(rows) if "Must have" in ln), None)
        rules = []
        if start is not None:
            for ln in rows[start + 1: start + 7]:
                stripped = ln.strip().lstrip("*").strip()
                if not stripped.startswith("-"):
                    break
                rules.append(stripped.lstrip("- ").strip())
        settings = sorted(set(re.findall(r"TA_CANDLEAVGPERIOD\(\s*(\w+)\s*\)", text)))
        trend_lines = [ln.strip() for ln in rows if re.search(r"trend", ln, re.I)]
        link = url.replace("raw.githubusercontent.com", "github.com").replace("/HEAD/", "/blob/HEAD/")
        lines.append(f"- [`ta_{name}.c`]({link}): syarat = {'; '.join(rules) or '?'} | candle settings = "
                     f"{', '.join(settings) or '-'} | baris yang menyebut 'trend': {len(trend_lines)}")
    for path in ("ta_common/ta_global.c", "ta_func/ta_utility.c", "ta_common/ta_global.h"):
        res = probe(f"{RAW}/{path}")
        if res["status"] == 200:
            text = res["body"].decode("utf-8", "replace")  # type: ignore[union-attr]
            found = [ln.strip() for ln in text.splitlines() if re.search(r"\{\s*TA_(Body|Shadow|Near|Far|Equal)", ln)]
            if found:
                lines += ["", f"Default candle settings (`src/{path}`):", ""]
                lines += [f"    {ln}" for ln in found]
                break
    save_text("talib_source.md", "\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()

"""Import each candidate, print version and a few API facts. Errors are printed, not raised."""
from __future__ import annotations

import importlib
import importlib.metadata as md
import time
import traceback

MODS = {
    "talib": "TA-Lib",
    "pandas_ta_classic": "pandas-ta-classic",
    "ta": "ta",
    "talipp": "talipp",
    "hexital": "hexital",
    "finta": "finta",
    "stock_indicators": "stock-indicators",
}

for mod, dist in MODS.items():
    t0 = time.perf_counter()
    try:
        m = importlib.import_module(mod)
        dt = (time.perf_counter() - t0) * 1000
        print(f"OK   {mod:18s} dist={dist} {md.version(dist)} import={dt:.0f} ms")
        if mod == "talib":
            fns = m.get_functions()
            print("     functions:", len(fns), "CDL:", len([f for f in fns if f.startswith("CDL")]), "C:", m.__ta_version__)
        if mod == "hexital":
            print("     exports:", [n for n in dir(m) if not n.startswith("_")][:80])
        if mod == "pandas_ta_classic":
            cats = getattr(m, "Category", {})
            print("     categories:", {k: len(v) for k, v in cats.items()} if isinstance(cats, dict) else type(cats))
            print("     candle names:", len(getattr(m, "CDL_PATTERN_NAMES", [])), getattr(m, "CDL_PATTERN_NAMES", [])[:5])
    except Exception as e:  # noqa: BLE001
        print(f"FAIL {mod:18s} dist={dist}: {type(e).__name__}: {str(e)[:300]}")
        tb = traceback.format_exc().strip().splitlines()
        print("     " + "\n     ".join(tb[-4:]))

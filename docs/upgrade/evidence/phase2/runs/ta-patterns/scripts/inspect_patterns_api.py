"""List the candlestick-pattern functions offered by pandas-ta-classic, hexital, talib and talipp."""
import inspect
import pkgutil

import pandas_ta_classic as ptc
import talib

print("== talib CDL functions")
print(sorted(f for f in talib.get_functions() if f.startswith("CDL")))

print("\n== pandas_ta_classic candles category:", ptc.Category.get("candles"))
mods = [m.name for m in pkgutil.iter_modules(ptc.candles.__path__)]
print("candles modules:", mods)
for name in ("CDL_PATTERN_NAMES", "ALL_PATTERNS"):
    for holder in (ptc, getattr(ptc, "candles", None)):
        if holder is not None and hasattr(holder, name):
            v = getattr(holder, name)
            print(f"{holder.__name__}.{name}: {len(v)} -> {list(v)[:70]}")
try:
    from pandas_ta_classic.candles import cdl_pattern as cp
    attrs = [a for a in dir(cp) if a.isupper()]
    print("cdl_pattern module upper attrs:", attrs)
    for a in attrs:
        v = getattr(cp, a)
        if isinstance(v, (list, tuple, dict)):
            print(f"  {a} ({len(v)}): {list(v)[:80]}")
    print("cdl_pattern signature:", inspect.signature(cp.cdl_pattern))
except Exception as e:  # noqa: BLE001
    print("cdl_pattern inspect failed:", e)

print("\n== hexital patterns / candlesticks / movement / analysis")
import hexital

for sub in ("patterns", "candlesticks", "movement", "analysis"):
    m = getattr(hexital, sub)
    names = [n for n in dir(m) if not n.startswith("_")]
    print(f"hexital.{sub}: {names}")
    for n in names:
        obj = getattr(m, n)
        if inspect.ismodule(obj) and obj.__name__.startswith("hexital"):
            inner = [x for x in dir(obj) if not x.startswith("_") and callable(getattr(obj, x))]
            print(f"   {obj.__name__}: {inner}")

print("\n== talipp indicators")
import talipp.indicators as ti

print([n for n in dir(ti) if not n.startswith("_")])

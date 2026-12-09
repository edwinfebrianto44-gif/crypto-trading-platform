"""Run in .venv-pta: compute indicators with the original pandas-ta 0.4.71b0 (native path, talib=False)
and save them to outputs/pta_values_<tag>.npz for indicators_compare.py. Also checks import time."""
from __future__ import annotations

import sys
import time

import numpy as np

import common
import libs_compute as lc

t0 = time.perf_counter()
import pandas_ta  # noqa: E402

print(f"pandas_ta {pandas_ta.version if hasattr(pandas_ta, 'version') else ''} import {1000 * (time.perf_counter() - t0):.0f} ms")
tag, names = sys.argv[1], sys.argv[2:]
d = common.load(*names)
t0 = time.perf_counter()
vals = lc.compute_pandas_ta_like(pandas_ta, d)
print(f"first compute {1000 * (time.perf_counter() - t0):.0f} ms (includes numba JIT if used)")
t0 = time.perf_counter()
vals = lc.compute_pandas_ta_like(pandas_ta, d)
print(f"second compute {1000 * (time.perf_counter() - t0):.0f} ms")
np.savez(common.OUT / f"pta_values_{tag}.npz", **vals)
print("saved", sorted(vals))

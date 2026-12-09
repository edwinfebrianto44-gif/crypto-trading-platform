import inspect

import hexital
from hexital import ATR, BBANDS, EMA, MACD, RSI, Candle, Hexital

for cls in (Candle, Hexital, EMA, RSI, MACD, ATR, BBANDS):
    try:
        print(cls.__name__, inspect.signature(cls))
    except Exception as e:  # noqa: BLE001
        print(cls.__name__, "sig?", e)
print("Hexital methods:", [m for m in dir(Hexital) if not m.startswith("_")])
print("EMA methods:", [m for m in dir(EMA) if not m.startswith("_")])
print("Candle methods:", [m for m in dir(Candle) if not m.startswith("_")])
print(inspect.getsource(hexital.analysis.patterns.hammer))
print(inspect.getsource(hexital.analysis.patterns.doji))
src = inspect.getsource(hexital.indicators)
print(src[:300])
from hexital.indicators import rsi as _rsi_mod  # noqa: E402
print(inspect.getsource(_rsi_mod)[:2500])

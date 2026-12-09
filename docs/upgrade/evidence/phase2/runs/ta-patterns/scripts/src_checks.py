"""Source checks on installed libraries (evidence for seeding / ddof / trend context differences).
Writes outputs/src_checks.txt"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SP = ROOT / ".venv" / "Lib" / "site-packages"
SPP = ROOT / ".venv-pta" / "Lib" / "site-packages"
CHECKS = [
    (SPP / "pandas_ta" / "volatility" / "bbands.py", r"stdev\(|ddof|talib"),
    (SPP / "pandas_ta" / "momentum" / "rsi.py", r"rma\(|ewm|min_periods|talib"),
    (SPP / "pandas_ta" / "overlap" / "rma.py", r"ewm\(|min_periods|alpha"),
    (SPP / "pandas_ta" / "overlap" / "ema.py", r"ewm\(|sma|presma|adjust"),
    (SPP / "pandas_ta" / "volatility" / "atr.py", r"rma|presma|prenan|talib|mamode"),
    (SP / "pandas_ta_classic" / "volatility" / "bbands.py", r"stdev\(|ddof|talib"),
    (SP / "pandas_ta_classic" / "overlap" / "rma.py", r"ewm\(|min_periods|alpha|sma"),
    (SP / "pandas_ta_classic" / "momentum" / "macd.py", r"ema\(|talib|fast|slow"),
    (SP / "pandas_ta_classic" / "candles" / "cdl_hammer.py", r"trend|prior|low\.shift|shift\(1\)|near"),
    (SP / "pandas_ta_classic" / "candles" / "cdl_inside.py", r"def |shift|high|low"),
    (SP / "ta" / "trend.py", r"ewm\(|adjust|min_periods"),
    (SP / "ta" / "momentum.py", r"ewm\(|com=|min_periods"),
    (SP / "ta" / "volatility.py", r"atr\[|std\(|ddof"),
    (SP / "finta" / "finta.py", r"def (EMA|RSI|ATR|BBANDS)|ewm\(|rolling\(.*\)\.(mean|std)\(|std\("),
    (SP / "talipp" / "indicators" / "ATR.py", r"def |tr|len\(|period"),
    (SP / "talipp" / "indicators" / "StdDev.py", r"def |sqrt|/ "),
    (SP / "hexital" / "analysis" / "patterns.py", r"def |prev|trend|candle_"),
]

out = []
for path, rx in CHECKS:
    out.append(f"===== {path.relative_to(ROOT)}")
    if not path.exists():
        out.append("   (missing)")
        continue
    r = re.compile(rx)
    for i, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if r.search(line):
            out.append(f"{i:5d}: {line.rstrip()[:150]}")
text = "\n".join(out)
(ROOT / "outputs" / "src_checks.txt").write_text(text, encoding="utf-8")
print(text)

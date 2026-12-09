# Venv per kandidat: resolusi, ukuran, import, pip-audit

Python 3.12.10 (win32). Ukuran = site-packages dikurangi venv kosong.
Grup yang memuat pin runtime proyek (`base`) menunjukkan konflik resolver dan tambahan di atas `base`.
pip-audit memeriksa hasil `pip freeze` (pip/setuptools tidak termasuk). Import ms di Windows dengan
antivirus aktif; angka Linux/Docker ada di runs/agents-telegram/evidence/docker_measure.txt.

| Venv | Paket | pip exit | Distribusi | Ukuran MB | Tambahan vs base | Import ms | pip-audit |
|---|---|---:|---:|---:|---|---|---|
| base | pin proyek | 0 | 20 | 47.5 |  | {'pydantic': 451, 'httpx': 298} | 0 known vulnerabilities |
| ta | numpy, pandas, TA-Lib==0.8.4, ta==0.11.0, talipp==2.7.0 | 0 | 7 | 164.3 |  | {'numpy': 216, 'talib': 1191, 'pandas': 905, 'ta': 1097, 'talipp': 1} | 0 known vulnerabilities |
| pandasta | pandas-ta==0.4.71b0 | 0 | 9 | 248.0 |  | {'pandas_ta': 2178} | 0 known vulnerabilities |
| bt | numpy, pandas, backtesting==0.6.6, backtrader==1.9.78.123 | 0 | 15 | 190.9 |  | {'backtesting': 1879, 'backtrader': 237} | 0 known vulnerabilities |
| vbt | vectorbt==1.2.2 | 0 | 67 | 664.5 |  | {'vectorbt': 3064} | 0 known vulnerabilities |
| md | ccxt==4.5.96, yfinance==1.8.0 | 1 | 0 | -0.0 |  | {'ccxt': "ERROR: ModuleNotFoundError: No module named 'ccxt'", 'yfinance': "ERROR: ModuleNotFoundError: No module named 'yfinance'"} |  |
|  | pip error: `ERROR: Cannot install ccxt, ccxt==4.5.96 and yfinance because these package versions have conflicting dependencies. / ERROR: ResolutionImpossible: for help visit https://pip.pypa.io/en/latest/topics/dependency-resolution/#dealing-with-dependency-conflicts` |  |  |  |  |  |  |
| news | feedparser==6.0.14, trafilatura==2.4.0, vaderSentiment==3.3.2 | 0 | 18 | 22.3 |  | {'feedparser': 193, 'trafilatura': 535, 'vaderSentiment.vaderSentiment': 64} | 0 known vulnerabilities |
| langgraph | langgraph==1.3.0 | 0 | 45 | 75.1 | +25 dist, +27.6 MB | {'langgraph.graph': 4104} | 0 known vulnerabilities |
| genai | google-genai==3.8.0 | 0 | 36 | 83.7 | +16 dist, +36.2 MB | {'google.genai': 1530} | 0 known vulnerabilities |
| pydanticai | pydantic-ai-slim[google]==2.80.0 | 0 | 42 | 112.2 | +22 dist, +64.7 MB | {'pydantic_ai': 5382} | 0 known vulnerabilities |
| ptb | python-telegram-bot==22.8 | 1 | 0 | -0.0 |  | {'telegram.ext': "ERROR: ModuleNotFoundError: No module named 'telegram'"} |  |
|  | pip error: `ERROR: Cannot install httpx==0.29.0 and python-telegram-bot==22.8 because these package versions have conflicting dependencies. / ERROR: ResolutionImpossible: for help visit https://pip.pypa.io/en/latest/topics/dependency-resolution/#dealing-with-dependency-conflicts` |  |  |  |  |  |  |
| aiogram | aiogram==3.34.0 | 0 | 31 | 60.1 | +11 dist, +12.6 MB | {'aiogram': 12718} | 0 known vulnerabilities |
| chart | numpy, matplotlib, mplfinance==0.12.10b0 | 0 | 13 | 201.7 |  | {'matplotlib.pyplot': 889, 'mplfinance': "ERROR: ModuleNotFoundError: No module named 'six'"} | 0 known vulnerabilities |

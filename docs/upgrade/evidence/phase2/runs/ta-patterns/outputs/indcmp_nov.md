# Indicator comparison vs TA-Lib 0.8.4 — nov (720 bars, median close 64930.71)

TA-Lib first valid index: {'RSI14': 14, 'MACD': 33, 'MACDs': 33, 'MACDh': 33, 'EMA20': 19, 'EMA50': 49, 'EMA200': 199, 'ATR14': 14, 'BBU': 19, 'BBM': 19, 'BBL': 19}

Cell = max_all / max_250 / conv (bar index from which |diff| <= tol stays true; tol RSI 0.01, price-scaled 1e-6*median close)

| Library | RSI14 | MACD | MACDs | MACDh | EMA20 | EMA50 | EMA200 | ATR14 | BBU | BBM | BBL |
|---|---|---|---|---|---|---|---|---|---|---|---|
| own-numpy | 3.55e-14 / 3.55e-14 / 14 | 2.91e-11 / 2.91e-11 / 33 | 3.39e-11 / 1.57e-11 / 33 | 2.09e-11 / 2.09e-11 / 33 | 1.46e-11 / 1.46e-11 / 19 | 1.46e-11 / 7.28e-12 / 49 | 7.28e-11 / 7.28e-11 / 199 | 4.55e-13 / 4.55e-13 / 14 | 2.44e-09 / 2.44e-09 / 19 | 5.82e-11 / 5.82e-11 / 19 | 2.50e-09 / 2.50e-09 / 19 |
| own-purepy | 3.55e-14 / 3.55e-14 / 14 | 2.91e-11 / 2.91e-11 / 33 | 2.06e-11 / 1.57e-11 / 33 | 2.09e-11 / 2.09e-11 / 33 | 1.46e-11 / 1.46e-11 / 19 | 1.46e-11 / 7.28e-12 / 49 | 7.28e-11 / 7.28e-11 / 199 | 4.55e-13 / 4.55e-13 / 14 | 2.44e-09 / 2.44e-09 / 19 | 5.82e-11 / 5.82e-11 / 19 | 2.50e-09 / 2.50e-09 / 19 |
| pandas-ta-classic | 4.97e-14 / 4.97e-14 / 14 | 9.87 / 4.37e-11 / 64 | 21.09 / 2.97e-11 / 71 | 11.22 / 2.42e-11 / 69 | 4.37e-11 / 2.91e-11 / 19 | 1.16e-10 / 9.46e-11 / 49 | 3.49e-10 / 3.49e-10 / 199 | 5.68e-13 / 5.68e-13 / 14 | 2.44e-09 / 2.44e-09 / 19 | 5.82e-11 / 5.82e-11 / 19 | 2.50e-09 / 2.50e-09 / 19 |
| ta | 5.52 / 7.46e-08 / 79 | 8.848 / 9.34e-08 / 73 | 11 / 1.37e-07 / 75 | 3.516 / 4.40e-08 / 64 | 17.43 / 1.60e-09 / 75 | 169.4 / 0.05453 / 246 | 412.4 / 247.7 / never | 0.4267 / 1.08e-08 / 40 | 3.67e-08 / 3.67e-08 / 19 | 5.82e-11 / 5.82e-11 / 19 | 3.68e-08 / 3.68e-08 / 19 |
| talipp | 3.91e-14 / 3.55e-14 / 14 | 9.87 / 4.37e-11 / 64 | 21.09 / 2.97e-11 / 71 | 11.22 / 2.42e-11 / 69 | 4.37e-11 / 2.91e-11 / 19 | 1.16e-10 / 9.46e-11 / 49 | 3.49e-10 / 3.49e-10 / 199 | 0.4267 / 1.08e-08 / 40 | 2.50e-09 / 2.50e-09 / 19 | 7.28e-11 / 6.55e-11 / 19 | 2.43e-09 / 2.43e-09 / 19 |
| hexital | 3.91e-14 / 3.55e-14 / 14 | 9.87 / 4.37e-11 / 64 | 21.09 / 2.97e-11 / 71 | 11.22 / 2.42e-11 / 69 | 4.37e-11 / 2.91e-11 / 19 | 1.16e-10 / 9.46e-11 / 49 | 3.49e-10 / 3.49e-10 / 199 | 4.55e-13 / 4.55e-13 / 14 | 2.06e-08 / 2.06e-08 / 19 | 7.28e-11 / 6.55e-11 / 19 | 2.06e-08 / 2.06e-08 / 19 |
| finta | 5.52 / 7.46e-08 / 79 | 23.35 / 1.52e-05 / 118 | 32.42 / 2.17e-05 / 123 | 9.296 / 6.51e-06 / 125 | 19.89 / 4.86e-08 / 104 | 174.5 / 0.2044 / 283 | 561.4 / 420.2 / never | 259.6 / 232.2 / never | 107.2 / 91.9 / never | 5.82e-11 / 5.82e-11 / 19 | 107.2 / 91.9 / never |
| own-numpy (MACD textbook) | n/a | 9.87 / 2.91e-11 / 64 | 21.09 / 1.57e-11 / 71 | 11.22 / 2.09e-11 / 69 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| pandas-ta 0.4.71b0 | 3.714 / 1.25e-08 / 75 | 9.87 / 4.37e-11 / 64 | 21.09 / 2.97e-11 / 71 | 11.22 / 2.42e-11 / 69 | 4.37e-11 / 2.91e-11 / 19 | 1.16e-10 / 9.46e-11 / 49 | 3.49e-10 / 3.49e-10 / 199 | 0.4267 / 1.08e-08 / 40 | 107.2 / 91.9 / never | 5.82e-11 / 5.82e-11 / 19 | 107.2 / 91.9 / never |

First valid index per library:

- own-numpy: RSI14=14, MACD=33, MACDs=33, MACDh=33, EMA20=19, EMA50=49, EMA200=199, ATR14=14, BBU=19, BBM=19, BBL=19
- own-purepy: RSI14=14, MACD=33, MACDs=33, MACDh=33, EMA20=19, EMA50=49, EMA200=199, ATR14=14, BBU=19, BBM=19, BBL=19
- pandas-ta-classic: RSI14=14, MACD=25, MACDs=33, MACDh=33, EMA20=19, EMA50=49, EMA200=199, ATR14=14, BBU=19, BBM=19, BBL=19
- ta: RSI14=13, MACD=25, MACDs=33, MACDh=33, EMA20=19, EMA50=49, EMA200=199, ATR14=13, BBU=19, BBM=19, BBL=19
- talipp: RSI14=14, MACD=33, MACDs=33, MACDh=33, EMA20=19, EMA50=49, EMA200=199, ATR14=13, BBU=19, BBM=19, BBL=19
- hexital: RSI14=14, MACD=33, MACDs=33, MACDh=33, EMA20=19, EMA50=49, EMA200=199, ATR14=14, BBU=19, BBM=19, BBL=19
- finta: RSI14=1, MACD=0, MACDs=0, MACDh=0, EMA20=0, EMA50=0, EMA200=0, ATR14=13, BBU=19, BBM=19, BBL=19
- own-numpy (MACD textbook): MACD=25, MACDs=33, MACDh=33
- pandas-ta 0.4.71b0: RSI14=1, MACD=25, MACDs=33, MACDh=33, EMA20=19, EMA50=49, EMA200=199, ATR14=13, BBU=19, BBM=19, BBL=19

Errors: {}
Compute time ms (one series, incl. import on first call): {'own-numpy': 42.0, 'own-purepy': 8.6, 'pandas-ta-classic': 396.3, 'ta': 60.2, 'talipp': 432.1, 'hexital': 903.7, 'finta': 47.1, 'own-numpy (MACD textbook)': 1.3}
- hexital _raw_macd_example: {'MACD': -201.6456697495596, 'signal': -233.9333123825489, 'histogram': 32.287642632989304}
- hexital _raw_bb_example: {'BBM': 59272.48350000007, 'BBL': 58097.363831906274, 'BBU': 60447.60316809386}
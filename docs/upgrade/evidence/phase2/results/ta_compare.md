# Perbandingan indikator & pola (Phase 2)

TA-Lib 0.8.4 (C 0.8.4 (Dec  5 2026 00:18:13)), numpy 2.5.5, pandas 3.1.2, ta 0.11.0, talipp 2.7.0.

## 1. Indikator vs TA-Lib (BTCUSDT 1h, 2026-08..2026-11, 2928 candle)

Selisih absolut maksimum. Kolom 'semua' = semua indeks yang terdefinisi di kedua sisi; 'setelah warm-up' = indeks >= 300. Harga BTC ~1e5, jadi 1e-6 setara noise floating point.

| Indikator | Rentang nilai | own numpy (semua) | own numpy (warm-up) | ta (semua) | ta (warm-up) | talipp (semua) | talipp (warm-up) |
|---|---|---:|---:|---:|---:|---:|---:|
| RSI14 | 9.188..92.02 | 4.26e-14 | 4.26e-14 | 8.19e+00 | 1.96e-09 | 4.26e-14 | 3.55e-14 |
| EMA20 | 5.851e+04..8.634e+04 | 1.46e-11 | 1.46e-11 | 6.41e+01 | 5.82e-11 | 5.82e-11 | 5.82e-11 |
| EMA50 | 5.946e+04..8.576e+04 | 1.46e-11 | 1.46e-11 | 4.53e+01 | 1.98e-03 | 1.46e-10 | 1.46e-10 |
| EMA200 | 6.036e+04..8.498e+04 | 2.91e-11 | 2.91e-11 | 1.75e+02 | 6.39e+01 | 4.66e-10 | 4.66e-10 |
| MACD | -1318..1899 | 2.91e-11 | 2.91e-11 | 3.51e+01 | 3.12e-08 | 9.04e+00 | 8.73e-11 |
| MACDsig | -1094..1690 | 2.45e-11 | 2.45e-11 | 6.03e+01 | 4.58e-08 | 1.93e+01 | 5.21e-11 |
| ATR14 | 61.22..1041 | 4.55e-13 | 4.55e-13 | 2.87e+00 | 1.79e-09 | 2.87e+00 | 1.79e-09 |
| BBup | 5.959e+04..8.854e+04 | 1.06e-09 | 1.06e-09 | 1.20e-07 | 1.20e-07 | 1.12e-09 | 1.12e-09 |
| BBlow | 5.573e+04..8.59e+04 | 1.32e-09 | 1.32e-09 | 1.21e-07 | 1.21e-07 | 1.35e-09 | 1.35e-09 |

## 2. Warm-up: selisih nilai di candle terakhir bila riwayat dipotong menjadi W candle

Selisih maksimum terhadap hitungan dengan riwayat penuh, diambil dari 200 titik akhir berbeda. RSI dalam poin RSI; EMA/MACD/ATR dalam persen harga.

| W (candle) | RSI14 (poin) | EMA200 (% harga) | MACD (% harga) | ATR14 (% harga) |
|---:|---:|---:|---:|---:|
| 30 | 12 | n/a | n/a | 0.13 |
| 50 | 3.4 | n/a | 0.19 | 0.03 |
| 100 | 0.088 | n/a | 0.0041 | 0.00071 |
| 150 | 0.0039 | n/a | 8.6e-05 | 1.7e-05 |
| 200 | 8.5e-05 | 1.5 | 1.9e-06 | 4.2e-07 |
| 300 | 5.2e-08 | 0.42 | 5.3e-10 | 2e-10 |
| 500 | 2.8e-14 | 0.087 | 0 | 1.9e-16 |
| 800 | 0 | 0.0013 | 0 | 0 |

## 3. Pola candlestick: cakupan TA-Lib dan jumlah kemunculan

Data 15m 2026-09..2026-11, 5 aset x 8736 candle = 43.680 candle. 'own' = definisi sendiri di `indicators_np.py`.

| Pola wajib | Fungsi TA-Lib | Kemunculan TA-Lib | Kemunculan own | Per 1000 candle |
|---|---|---:|---:|---:|
| Bullish Engulfing | CDLENGULFING | 4005 | 4005 | 91.7 |
| Hammer | CDLHAMMER | 1430 | - | 32.7 |
| Inverted Hammer | CDLINVERTEDHAMMER | 214 | - | 4.9 |
| Morning Star | CDLMORNINGSTAR | 97 | - | 2.2 |
| Piercing Line | CDLPIERCING | 4 | - | 0.1 |
| Three White Soldiers | CDL3WHITESOLDIERS | 26 | - | 0.6 |
| Tweezer Bottom | tidak ada | - | 1882 | 43.1 |
| Bearish Engulfing | CDLENGULFING | 4039 | 3915 | 92.5 |
| Shooting Star | CDLSHOOTINGSTAR | 260 | - | 6.0 |
| Hanging Man | CDLHANGINGMAN | 554 | - | 12.7 |
| Evening Star | CDLEVENINGSTAR | 107 | - | 2.4 |
| Dark Cloud Cover | CDLDARKCLOUDCOVER | 5 | - | 0.1 |
| Three Black Crows | CDL3BLACKCROWS | 4 | - | 0.1 |
| Tweezer Top | tidak ada | - | 1823 | 41.7 |
| Doji | CDLDOJI | 6106 | - | 139.8 |
| Spinning Top | CDLSPINNINGTOP | 8671 | - | 198.5 |
| Inside Bar | tidak ada | - | 6403 | 146.6 |
| Outside Bar | tidak ada | - | 4002 | 91.6 |
| Rising Three Methods | CDLRISEFALL3METHODS | 7 | - | 0.2 |
| Falling Three Methods | CDLRISEFALL3METHODS | 10 | - | 0.2 |

### Konteks tren: Hammer vs Hanging Man vs Engulfing (TA-Lib, data yang sama)

Tren sebelumnya = return 10 candle sebelum pola. Jika TA-Lib menerapkan syarat tren, Hammer seharusnya 100% di tren turun dan Hanging Man 100% di tren naik.

| Pola | n | di tren turun | di tren naik | candle yang juga ditandai pola lawan |
|---|---:|---:|---:|---:|
| Hammer | 1430 | 54% | 46% | 12 |
| Hanging Man | 554 | 42% | 58% | 12 |
| Bullish Engulfing | 4000 | 57% | 43% | - |
| Bearish Engulfing | 4034 | 44% | 55% | - |

## 4. Kecepatan: 40 seri (5 aset x 8 jendela) x 500 candle, satu putaran penuh

Waktu terbaik dari 5 putaran di PC dev (Windows, Python 3.12). Laptop Z480 (CPU 2012) diperkirakan 3-5x lebih lambat (belum diukur).

| Cara | Waktu ms | Puncak memori Python MB |
|---|---:|---:|
| TA-Lib: 8 indikator + 14 fungsi CDL | 6.5 | 0.0 |
| numpy sendiri: 7 indikator + 6 pola | 108.7 | 0.2 |
| ta (pandas): 7 indikator | 569.8 | 0.1 |
| talipp: tambah 1 candle baru ke 7 indikator | 5.7 | - |

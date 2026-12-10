# Laporan Riset GitHub, Library & Sumber Data (Phase 2)

Tanggal: 9 Desember 2026 · Basis kode: `67df851` (belum ada perubahan kode) · Status: selesai, menunggu review

Laporan ini menjawab satu pertanyaan per kebutuhan upgrade: pakai library/sumber apa, dan kenapa.
Setiap keputusan bersandar pada uji nyata (instal, pip-audit, smoke test, angka terukur), bukan pada
jumlah stars. Bukti ada di [`evidence/`](evidence/) dan [`evidence/phase2/`](evidence/phase2/README.md).

## Ringkasan keputusan

| Area | Keputusan | Alasan utama |
|---|---|---|
| LLM | Gemini Developer API, model `gemini-3.5-flash-lite` (id eksplisit), klien httpx sendiri. LLM hanya cadangan | key terbukti jalan di endpoint ini; Vertex AI mati di project; `gemini-3.8-flash` kena 503/timeout |
| Data pasar | Tetap konektor httpx sendiri (Binance, Indodax, OKX, CoinGecko). ccxt hanya referensi | konektor sudah ada dan teruji; ccxt menambah 97 MB dan stack HTTP kedua (aiohttp) |
| Kurs IDR | Intraday: Binance `USDTIDR`, ditambah Indodax `usdtidr` di laptop. Harian: JISDOR BI, cadangan Frankfurter | Binance punya pasangan IDR sejak 2025-11-29; JISDOR adalah kurs acuan resmi |
| Discovery aset | Volume 24 jam Binance/Indodax + CoinGecko (sudah ada); cadangan CoinLore | gratis tanpa key; CoinCap v3 dan CoinMarketCap wajib key |
| Indikator & pola | Implementasi numpy sendiri di runtime; TA-Lib 0.8.4 hanya di test sebagai pembanding | numpy sendiri identik dengan TA-Lib (selisih ≤ 1,3e-9); TA-Lib tidak punya 4 pola wajib dan tidak memakai konteks tren |
| Backtest & paper trading | Modul event study + paper trading numpy sendiri | hasilnya sama dengan backtesting.py dan vectorbt pada uji yang sama, tanpa beban AGPL/Commons Clause |
| Berita | RSS lewat feedparser + sumber resmi (Fed, SEC, CFTC, BLS, ECB, BI/OJK) + GDELT DOC API lewat httpx | gratis, tanpa key; konfirmasi independen bisa dihitung per publisher |
| Komunitas | Fear & Greed + Bluesky Jetstream (pakai `websockets` yang sudah ada). Reddit, X, channel Telegram tidak dipakai dulu | Reddit memblokir akses tanpa login sejak akhir Mei 2026; X berbayar |
| Sentimen | Aturan kata kunci deterministik + Gemini Flash-Lite batch untuk berita publik; tanpa model transformer lokal | Gemini 27/30 cocok dengan label referensi; VADER 12/30; FinBERT berlisensi non-komersial |
| Telegram inbound | Perluas `TelegramClient` httpx yang sudah ada (long polling `getUpdates`) | python-telegram-bot 22.8 butuh `httpx<0.29` (bentrok pin); aiogram menambah aiohttp dan import 7–13 s |
| Orkestrasi agen | Modul Python biasa, state di PostgreSQL, satu Notification Orchestrator. LangGraph tidak dipakai sekarang | alur pendek dan deterministik; LangGraph +25 distribusi, import 2,3–4,1 s |
| Grafik | Opsional, fase belakangan: Pillow | `mplfinance 0.12.10b0` gagal import (butuh `six`); matplotlib menambah 232 MB ke image |
| MCP & Skills | Tidak dipakai di runtime. Opsional untuk dev: GitHub MCP resmi mode read-only | server referensi Postgres/GitHub/SQLite sudah diarsipkan; risiko prompt injection |

Dependensi runtime baru yang diusulkan hanya dua: `numpy` dan `feedparser`. TA-Lib masuk
`requirements-dev.txt`. Rinciannya di [§10](#10-dependensi-yang-diusulkan-untuk-phase-5).

## 1. Metode dan batasan

- Fakta GitHub dan PyPI diambil 2026-12-09 10:10 WIB oleh
  [`github_metrics.py`](evidence/github_metrics.py) → [`github_metrics.md`](evidence/github_metrics.md).
  Stars dan forks hanya indikator popularitas.
- Setiap kandidat dipasang di venv terpisah bersama pin runtime proyek (`httpx==0.29.0`,
  `pydantic==2.14.4`, `websockets==17.4`, dan lain-lain) supaya konflik resolver terlihat.
  Hasil: [`results/venvs.md`](evidence/phase2/results/venvs.md). pip-audit 2.10.1 tidak menemukan
  kerentanan pada paket kandidat. Yang rentan hanya `pip 25.0.1` sendiri (PYSEC-2026-1795, -1796,
  -196, -2875, -2876, -3721; sebagian sudah diperbaiki di pip 26.1 dan 26.2). Versi pip itu bawaan
  Python 3.12.16 dan ikut terpasang di image `python:3.12.16-slim-bookworm`.
- Data historis: kline spot Binance bulanan dari data.binance.vision, dicek SHA-256
  ([`datasets.md`](evidence/phase2/results/datasets.md)). File sejak 2025 memakai timestamp
  mikrodetik (16 digit), bukan milidetik.
- Jaringan PC dev memakai filter Fortinet yang memblokir host exchange dan banyak situs berita
  (tampak sebagai `CERTIFICATE_VERIFY_FAILED`). Untuk host seperti itu laporan menulis "diblokir di PC
  dev, belum diuji". Semua host itu perlu dicek ulang dari laptop produksi di Phase 6.
- Sebagian bukti dihasilkan lima sub-agent riset otomatis yang berhenti sebelum menulis ringkasan.
  Hasil ukurnya disalin ke [`evidence/phase2/runs/`](evidence/phase2/runs/README.md). Bagian yang
  tumpang tindih dengan skrip saya (indikator, pola, ukuran venv) menghasilkan angka yang konsisten.
- Angka waktu diukur di PC dev (Windows, 12 thread). Laptop Lenovo Z480 (CPU 2012, 2 core/4 thread,
  tanpa AVX2) belum diukur; anggap 3–5× lebih lambat sampai ada angka nyata.

## 2. LLM: Gemini

Key disimpan di `.env` (git-ignored) dan diuji dengan [`probe_gemini.py`](evidence/probe_gemini.py).
Key dikirim lewat header, tidak pernah dicetak.

| Uji | Hasil |
|---|---|
| Gemini Developer API (`generativelanguage.googleapis.com`), daftar model | HTTP 200, 50 model mendukung `generateContent` |
| Vertex AI express (`aiplatform.googleapis.com`) | HTTP 403 `SERVICE_DISABLED` (API belum diaktifkan di project). Tidak dipakai |
| `gemini-2.5-flash-lite` | HTTP 404: tidak tersedia untuk pengguna baru |
| `gemini-2.5-flash`, `gemini-flash-lite-latest` | HTTP 200, tetapi `modelVersion` yang menjawab `gemini-3.5-flash-lite`. Alias bisa dialihkan diam-diam, jadi pakai id eksplisit |
| `gemini-3.5-flash-lite`, ekstraksi JSON (4 kalimat Indonesia) | 4/4 intent benar, 625–1.235 ms. "25rb" → 25000, "52jt" → 52.000.000, angka yang tidak disebut → `null`. Simbol tidak dinormalisasi ("eth") |
| `gemini-3.5-flash-lite`, 30 judul berita dalam 1 request | 27/30 cocok dengan label referensi, 30/30 relevansi, 2.391 ms, 644 token input ([`gemini_headlines.md`](evidence/phase2/results/gemini_headlines.md)) |
| `gemini-3.8-flash` | `thinkingLevel=minimal` ditolak (400); dengan `low`: timeout 25 s, lalu 503 "high demand" |
| `gemini-3-flash-preview` | HTTP 200 tetapi teks kosong: token "thinking" menghabiskan batas 32 token output |

Fakta dari sumber luar:

- Google tidak lagi menerbitkan angka kuota free tier
  ([dev.to, Sep 2026](https://dev.to/romeroyang/geminis-free-tier-measured-20-requests-a-day-and-google-no-longer-publishes-the-number-4gf2)).
  Pengukuran komunitas: Flash-Lite sekitar 15 RPM / 500 RPD, Flash sekitar 5 RPM / 20 RPD
  ([aifreeapi](https://aifreeapi.com/en/posts/gemini-25-pro-free-api-limits)). Ada laporan reset
  kuota harian yang meleset pada 2 Nov 2026
  ([forum Google](https://discuss.ai.google.dev/t/free-tier-daily-quota-not-reset-at-midnight-pacific-on-2-nov-2026-429-limit-500-after-one-request-gemini-3-5-flash-lite/197849)).
- Pada free tier ("Unpaid Services"), prompt dan jawaban boleh dipakai Google untuk memperbaiki
  produk dan bisa dibaca peninjau manusia
  ([Gemini API Additional Terms](https://ai.google.dev/gemini-api/terms),
  [ringkasan redact.dev](https://redact.dev/blog/gemini-api-terms-2025)).
- Sejak 19 Juni 2026 Gemini API menolak key yang tidak dibatasi
  ([forum Google](https://discuss.ai.google.dev/t/migrate-from-gemini-3-pro-preview-to-gemini-3-1-pro-preview-before-march-9-2026/127062/5)).
- Interactions API berstatus GA sejak Juni 2026 dan disarankan untuk proyek baru; `generateContent`
  disebut legacy tetapi tetap didukung penuh ([dokumentasi](https://ai.google.dev/gemini-api/docs/interactions)).

Keputusan dan aturan pakai:

1. Endpoint Gemini Developer API, model `gemini-3.5-flash-lite`, `temperature=0`,
   `responseSchema` JSON, `thinkingLevel=minimal`, batas output cukup besar (≥ 1.024 token).
2. Klien httpx sendiri di belakang satu adapter, memakai rate limiter dan circuit breaker yang sudah
   ada di `app/core/resilience`. 429/503 di-retry dengan backoff; 400 dan `finishReason=MAX_TOKENS`
   dianggap gagal permanen (sudah diuji offline di
   [`smoke_rest_gemini.txt`](evidence/phase2/runs/agents-telegram/evidence/smoke_rest_gemini.txt)).
3. Anggaran harian dihitung sendiri: maksimal 300 request/hari dan 10/menit, di bawah angka komunitas.
   Saat anggaran habis, sistem tetap jalan dengan jalur deterministik.
4. Privasi: isi portofolio tidak dikirim ke Gemini. Parser perintah dan kalimat Indonesia yang umum
   bersifat deterministik. Fallback LLM untuk kalimat bebas mati secara default (perlu opt-in di
   `.env`), dan yang dikirim hanya teks pesan itu, tanpa konteks portofolio. Berita publik boleh
   dikirim.
5. Saat rotasi key, batasi key ke Generative Language API saja.

## 3. Data pasar, exchange, kurs IDR, biaya Ajaib

### 3.1 Kandidat library

| Kandidat | Versi (tanggal) | Aktivitas | Lisensi | Py3.12 / ukuran | pip-audit | Smoke test | Keputusan |
|---|---|---|---|---|---|---|---|
| [ccxt](https://github.com/ccxt/ccxt) | 4.5.96 (2026-12-04) | push 2026-12-08, 573 PR terbuka | MIT | wheel murni; 97 MB (ccxt 72,5 MB) + aiohttp, cryptography, coincurve; tidak bentrok dengan pin proyek | bersih | Binance lewat `data-api.binance.vision`: `load_markets` 2,3 s, 3.763 market; ticker, order book, OHLCV jalan; `ccxt.pro` `watch_ticker` 3 update dalam 5,4 s. Indodax diuji offline (mock) | REFERENSI SAJA |
| [yfinance](https://github.com/ranaroussi/yfinance) | 1.8.0 (2026-11-03) | push 2026-12-03 | Apache-2.0 (data tunduk syarat Yahoo) | wheel murni; tidak bisa dipasang bersama ccxt 4.5.96 (resolver gagal) | bersih | `IDR=X` 1m hanya 10 baris per hari, 5m 143 baris per 5 hari | TOLAK |
| [fawazahmed0/exchange-api](https://github.com/fawazahmed0/exchange-api) | CDN harian | push 2026-10-01 | CC0-1.0 | HTTP | - | USD/IDR 18.392,66 (2026-12-08) | PAKAI SEBAGIAN (cadangan harian) |
| [Frankfurter](https://github.com/lineofflight/frankfurter) | API publik | push 2026-12-04 | MIT (kode), data ECB | HTTP | - | 18.398 (2026-12-08) | PAKAI SEBAGIAN (cadangan harian) |

- **ccxt**: Indodax didukung lewat endpoint publik `/api/pairs`, `/api/ticker/{pair}`,
  `/api/ticker_all`, `/api/depth/{pair}`, `/api/trades/{pair}` dan `/tradingview/history_v2`
  (OHLCV) ([output](evidence/phase2/runs/market-data/ccxt_indodax_offline_output.json)). Nilainya
  untuk proyek ini kecil: konektor sendiri sudah memakai endpoint yang sama, sudah async lewat httpx,
  dan sudah teruji. ccxt baru layak dipertimbangkan kalau nanti perlu lebih dari tiga exchange baru.
  Metadata ccxt untuk Indodax (taker 0,3%, maker 0%) bisa dipakai sebagai acuan awal, belum dicek ke
  halaman biaya resmi Indodax.
- **yfinance**: scraper tidak resmi atas Yahoo, datanya untuk penggunaan pribadi, dan kurs intraday
  dari sumber lain lebih rapat. Tidak dipakai.

### 3.2 Kurs USD/IDR dan USDT/IDR

Diukur 2026-12-09 sekitar 10:50–11:05 WIB
([`fx_sources_output.json`](evidence/phase2/runs/market-data/fx_sources_output.json),
[`binance_idr_probe_output.json`](evidence/phase2/runs/market-data/binance_idr_probe_output.json)):

| Sumber | Jenis | Nilai | Waktu sumber | Status di PC dev |
|---|---|---:|---|---|
| Binance `USDTIDR` (book ticker; mid) | pasar kripto, live | 18.414,5; 18.416,5 | 11:01 WIB; 10:52 WIB | jalan (`data-api.binance.vision`) |
| Binance silang `BTCIDR ÷ BTCUSDT` (juga ETH, SOL, XRP) | pasar kripto, live | 18.414,9–18.417,2 | 10:52 WIB | jalan |
| Indodax `usdtidr` | pasar kripto Indonesia, live | - | - | diblokir di PC dev, belum diuji |
| JISDOR Bank Indonesia | kurs acuan resmi, harian | 18.380 | 8 Des 2026 | jalan (HTML) |
| Frankfurter (ECB) | referensi, harian | 18.398 | 8 Des 2026 | jalan |
| fawazahmed0 USD / USDT | agregat, harian | 18.392,7 / 18.409,2 | 8 / 7 Des 2026 | jalan |
| open.er-api.com | agregat, harian | 18.370,0 | 9 Des 00:02 UTC | jalan |
| floatrates | agregat, harian | 18.358,3 | 8 Des 23:59 GMT | jalan |
| Yahoo `IDR=X` | forex, intraday jarang | 18.311,0 | 9 Des 03:33 UTC | jalan |

- Binance punya pasar spot IDR (BTC, ETH, BNB, XRP, SOL, USDT, USDC) dengan riwayat harian sejak
  2025-11-29 (376 hari). Ini memberi kurs USDT/IDR live dari sumber yang sama dengan harga USDT.
- USDT/IDR dan USD/IDR memang berbeda. USDT adalah token di pasar kripto, harganya mengikuti
  permintaan lokal, dan pagi itu sekitar 0,2% di atas JISDOR. Untuk membandingkan harga Indodax (IDR)
  dengan Binance (USDT), kurs yang benar adalah USDT/IDR. Untuk laporan akuntansi harian, pakai
  JISDOR dan tampilkan keduanya.

### 3.3 Discovery aset dan market cap

- Binance (`exchangeInfo` + `ticker/24hr` lewat `data-api.binance.vision`, bobot 20 + 100 per menit):
  3.723 simbol spot, 1.388 berstatus `TRADING`, 536 pasangan USDT aktif. Setelah membuang 16 stablecoin
  atau aset berpatok (USDC, FDUSD, EUR, PAXG, XAUT, ...) tersisa 519. Yang volumenya ≥ US$1 juta per
  24 jam: 141; ≥ US$10 juta: 32; ≥ US$100 juta: 3
  ([output](evidence/phase2/runs/market-data/binance_discovery_output.json)).
  Daftar teratas memuat token saham (`NVDABUSDT`), jadi filter "crypto only" wajib ada.
- Indodax: dokumentasi resmi menyebut batas API publik 180 request/menit
  ([btcid/indodax-official-api-docs](https://github.com/btcid/indodax-official-api-docs/blob/master/Public-RestAPI.md)).
  Host diblokir di PC dev.
- Market cap:
  - CoinGecko: tanpa key sekitar 30 panggilan/menit dan berubah-ubah. Paket Demo gratis (10.000
    kredit/bulan, 100/menit, wajib atribusi) perlu daftar
    ([docs](https://docs.coingecko.com/docs/errors-and-rate-limits),
    [ringkasan paket](https://apis.io/plans/coingecko/coingecko-plans-pricing/)).
    Diblokir di PC dev.
  - CoinLore: jalan tanpa key (100 aset teratas).
  - alternative.me (endpoint ticker): jalan (194 aset).
  - CoinPaprika: diblokir di PC dev.
  - CoinCap v2: sudah mati (DNS gagal). v3 menjawab 401 tanpa key
    ([CoinCap](https://splash.coincap.io/pricing)).
  - CoinMarketCap: 401 "API key missing".

### 3.4 Ajaib Kripto: biaya, API, ekspor

- Aplikasi "Ajaib Kripto" (`coin.ajaib.co.id`) dijalankan PT Kagum Teknologi Indonesia, terdaftar dan
  diawasi OJK untuk aset kripto. Menurut listing Play Store (diperbarui 2 Des 2026), aplikasi memuat
  741+ aset dan perpetual futures sampai 25×
  ([Play Store](https://play.google.com/store/apps/details?id=coin.ajaib.co.id)).
- Ajaib punya dokumentasi "Ajaib Coin Exchange Open API": market info (time, exchange-info, depth,
  price), wallet, spot trading, dan WebSocket untuk depth, trades, dan kline
  ([apis.io](https://apis.io/providers/ajaib/), [GitBook](https://ajaib.gitbook.io/)). Endpoint publiknya
  menjawab 403 halaman Cloudflare dari PC dev, jadi belum diuji. Kalau dari laptop bisa diakses, ini
  sumber harga paling relevan karena pengguna bertransaksi di Ajaib. API trading tidak boleh dipakai
  (proyek informasional).
- Biaya trading Ajaib Kripto: belum terverifikasi. Tidak ada halaman biaya resmi yang bisa diakses
  dari sini. Rancangan Phase 4 harus memperlakukan fee sebagai input per transaksi (dari rincian order
  di aplikasi) dan sebagai parameter default yang bisa diubah.
- Ekspor riwayat transaksi (CSV/PDF) dari Ajaib: belum terverifikasi.
- Pajak: [PMK 50/2025](https://jdih.kemenkeu.go.id/dok/pmk-50-tahun-2025), berlaku 1 Agustus 2025.
  Pasal 12 (dicek langsung di PDF JDIH): PPh Pasal 22 final 0,21% dari nilai transaksi aset kripto,
  dipungut penyelenggara (exchange). Pembelian tidak dikenai PPh
  ([panduan pajak Pluang](https://pluang.com/en/panduan-pelaporan-pajak)). PPN atas penyerahan aset
  kripto tidak lagi berlaku ([CryptoSlate](https://cryptoslate.com/crypto-laws/indonesia-pmk-50-2025-crypto-asset-vat-treatment/)).
  Pasal 5 PMK mengatur PPN 12% × DPP nilai lain untuk jasa tertentu. Tarif 1% untuk platform luar
  negeri yang tidak ditunjuk hanya muncul di ringkasan sekunder
  ([substack](https://nishkandar.substack.com/p/indonesias-crypto-tax-reset-what)); belum dicek di
  teks PMK.

**Konsekuensi untuk trading cepat:** satu putaran beli-jual menanggung fee dua sisi, spread, slippage,
dan PPh 0,21% saat jual. Laporan peluang wajib menampilkan titik impas setelah semua biaya itu.

## 4. Indikator teknikal, pola candlestick, support/resistance

### 4.1 Kandidat

| Kandidat | Versi (tanggal) | Aktivitas | Lisensi | Py3.12 / ukuran | pip-audit | Smoke test | Keputusan |
|---|---|---|---|---|---|---|---|
| Implementasi numpy sendiri ([`indicators_np.py`](evidence/phase2/indicators_np.py)) | - | - | milik proyek | numpy 2.5.5 | bersih | identik dengan TA-Lib sejak nilai pertama | PAKAI |
| [TA-Lib](https://github.com/TA-Lib/ta-lib-python) (wrapper + C) | 0.8.4 (2026-12-05) | push 2026-12-05/08, 7 PR | BSD-2 (wrapper), BSD-3 (C) | wheel manylinux cp312 membawa library C; di image slim tanpa gcc dan tanpa libta tetap jalan; `talib` 37 MB | bersih | 250 fungsi, 61 pola CDL | PAKAI SEBAGIAN (test oracle) |
| [pandas-ta](https://pypi.org/project/pandas-ta/) | 0.4.71b0 (2025-09-14) | repo GitHub 404 | MIT | menarik numba + llvmlite, memaksa numpy 2.2.6; venv 248 MB | bersih | Bollinger beda permanen sampai 107 USD | TOLAK |
| [pandas-ta-classic](https://github.com/xgboosted/pandas-ta-classic) | 0.9.0 (2026-10-28) | fork komunitas | MIT | butuh pandas | - | sama dengan TA-Lib setelah warm-up; `cdl_inside` cocok dengan definisi kita | REFERENSI SAJA |
| [ta](https://github.com/bukosabino/ta) | 0.11.0 (2023-11-02) | push 2026-03-18, rilis terakhir 2023 | MIT | butuh pandas | bersih | EMA200 masih beda 64 USD setelah 300 candle | TOLAK |
| [talipp](https://github.com/nardew/talipp) | 2.7.0 (2025-09-09) | push 2025-09-09 | MIT | murni, 0,4 MB | bersih | sama dengan TA-Lib setelah warm-up; tambah 1 candle ke 40 seri 5,7 ms | REFERENSI SAJA |
| [hexital](https://pypi.org/project/hexital/) | 4.1.0 (2026-08-27) | - | MIT | murni | - | sama dengan TA-Lib setelah warm-up | REFERENSI SAJA |
| [stock-indicators](https://github.com/facioquo/stock-indicators-python) | 1.3.5 (2025-06-02) | push 2026-12-02 | Apache-2.0 | butuh runtime .NET (pythonnet) | - | - | TOLAK |
| [tulipy](https://github.com/cirla/tulipy) | 0.4.0 (2019) | mati sejak 2019 | LGPL-3.0 | hanya sdist, perlu compiler | - | - | TOLAK |
| [finta](https://github.com/peerchemist/finta) | 1.3 (2021) | diarsipkan | LGPL-3.0 | murni | - | ATR dan Bollinger tidak pernah sama dengan TA-Lib | TOLAK |

- **pandas-ta**: pemiliknya memindahkan proyek dari GitHub per 1 Mei 2025 ke situs sendiri
  ([kutipan di issue pandas-ta-classic](https://github.com/xgboosted/pandas-ta-classic/issues/30)).
  PyPI hanya memuat rilis beta lama. Risiko rantai pasok dan perawatan terlalu besar.
- **TA-Lib** dipakai sebagai pembanding di test, bukan di runtime. Polanya tidak memakai konteks tren
  dan empat pola wajib tidak ada. Dengan definisi sendiri, ambang setiap pola bisa ditulis apa adanya
  di pesan Telegram dan dikunci per `detector_version`.

### 4.2 Ketepatan angka

BTCUSDT 1h, Agustus–November 2026, 2.928 candle. Selisih absolut maksimum terhadap TA-Lib
([`ta_compare.md`](evidence/phase2/results/ta_compare.md); perbandingan 9 library di
[`indcmp_octnov.md`](evidence/phase2/runs/ta-patterns/outputs/indcmp_octnov.md)):

| Indikator | numpy sendiri | ta (semua / setelah 300 candle) | talipp (semua / setelah 300) |
|---|---:|---:|---:|
| RSI14 | 4,3e-14 | 8,19 / 2,0e-9 | 4,3e-14 / 3,6e-14 |
| EMA20 | 1,5e-11 | 64,1 / 5,8e-11 | 5,8e-11 |
| EMA200 | 2,9e-11 | 175 / **63,9** | 4,7e-10 |
| MACD (12,26,9) | 2,9e-11 | 35,1 / 3,1e-8 | 9,04 / 8,7e-11 |
| ATR14 | 4,6e-13 | 2,87 / 1,8e-9 | 2,87 / 1,8e-9 |
| Bollinger atas (20, 2) | 1,1e-9 | 1,2e-7 | 1,1e-9 |

Perbedaan awal muncul dari cara "seed" (EMA dimulai dari SMA atau dari nilai pertama; Wilder untuk
RSI/ATR). Implementasi sendiri mengikuti konvensi TA-Lib, termasuk seed EMA cepat MACD di indeks
EMA lambat.

### 4.3 Warm-up yang dibutuhkan

Selisih nilai candle terakhir bila riwayat dipotong menjadi W candle (maksimum dari 200 titik):

| W | RSI14 (poin) | EMA200 (% harga) | MACD (% harga) | ATR14 (% harga) |
|---:|---:|---:|---:|---:|
| 50 | 3,4 | - | 0,19 | 0,03 |
| 100 | 0,088 | - | 0,0041 | 0,0007 |
| 150 | 0,0039 | - | 0,00009 | 0,00002 |
| 200 | 0,00009 | 1,5 | 0,000002 | 0,0000004 |
| 500 | 0 | 0,087 | 0 | 0 |
| 800 | 0 | 0,0013 | 0 | 0 |

Aturan untuk Phase 4: indikator berbasis RSI/MACD/ATR baru dipakai setelah ≥ 150 candle, EMA200
setelah ≥ 500 candle. Di bawah itu nilai ditandai "belum stabil" dan tidak boleh memicu peringatan.

### 4.4 Pola candlestick: cakupan, frekuensi, konteks tren

Data 15m September–November 2026, 5 aset, 43.680 candle:

| Pola wajib | Fungsi TA-Lib | Kemunculan | per 1.000 candle |
|---|---|---:|---:|
| Bullish / Bearish Engulfing | `CDLENGULFING` (±) | 4.005 / 4.039 | 91,7 / 92,5 |
| Hammer / Hanging Man | `CDLHAMMER` / `CDLHANGINGMAN` | 1.430 / 554 | 32,7 / 12,7 |
| Inverted Hammer / Shooting Star | `CDLINVERTEDHAMMER` / `CDLSHOOTINGSTAR` | 214 / 260 | 4,9 / 6,0 |
| Morning Star / Evening Star | `CDLMORNINGSTAR` / `CDLEVENINGSTAR` | 97 / 107 | 2,2 / 2,4 |
| Piercing Line / Dark Cloud Cover | `CDLPIERCING` / `CDLDARKCLOUDCOVER` | 4 / 5 | 0,1 / 0,1 |
| Three White Soldiers / Three Black Crows | `CDL3WHITESOLDIERS` / `CDL3BLACKCROWS` | 26 / 4 | 0,6 / 0,1 |
| Rising / Falling Three Methods | `CDLRISEFALL3METHODS` (±) | 7 / 10 | 0,2 / 0,2 |
| Doji / Spinning Top | `CDLDOJI` / `CDLSPINNINGTOP` | 6.106 / 8.671 | 139,8 / 198,5 |
| Tweezer Bottom / Top | tidak ada (definisi sendiri) | 1.882 / 1.823 | 43,1 / 41,7 |
| Inside Bar / Outside Bar | tidak ada (kerabat berbasis body: `CDLHARAMI`, `CDLENGULFING`) | 6.403 / 4.002 | 146,6 / 91,6 |

Temuan:

1. TA-Lib mencakup 16 dari 20 pola wajib lewat 14 fungsi. Tweezer Top/Bottom, Inside Bar, dan Outside
   Bar harus ditulis sendiri.
2. TA-Lib tidak memeriksa tren. Source C hanya memeriksa bentuk dan posisi terhadap candle sebelumnya;
   tidak ada satu baris pun yang menyebut "trend"
   ([`talib_source.md`](evidence/phase2/results/talib_source.md)). Datanya cocok: Hammer muncul 54% di
   tren turun dan 46% di tren naik, Hanging Man 42%/58%, dan 12 candle ditandai Hammer sekaligus
   Hanging Man. Filter kemiringan EMA20 (dalam satuan ATR) memangkas Hammer BTCUSDT 1h dari 42 menjadi
   28 ([`patterns_crossval.md`](evidence/phase2/runs/ta-patterns/outputs/patterns_crossval.md)).
3. Bentuk mentah terlalu sering muncul untuk dijadikan sinyal. Engulfing menandai sekitar 9% candle 15m,
   Doji/Spinning Top 14–20%. Tanpa konteks (S/R, tren, volume, RSI, ATR, konfirmasi timeframe lebih
   tinggi), pola hanya noise.
4. Implementasi numpy sub-agent untuk Doji, Spinning Top, Hammer, Hanging Man, Shooting Star, Inverted
   Hammer, dan lainnya menghasilkan kemunculan identik dengan TA-Lib (0 beda) pada 6 dataset. Strategi
   test: bentuk dasar wajib sama dengan TA-Lib, lalu filter tambahan diuji terpisah.

### 4.5 Kecepatan

40 seri (5 aset × 8 jendela) × 500 candle, satu putaran hitung ulang penuh:

| Cara | Waktu |
|---|---:|
| TA-Lib: 8 indikator + 14 fungsi pola | 6,5 ms |
| numpy sendiri: 7 indikator + 6 pola | 109 ms |
| ta (pandas): 7 indikator | 570 ms |
| talipp: tambah 1 candle baru ke 7 indikator di 40 seri | 5,7 ms |

Hitung ulang penuh setiap candle close cukup murah bahkan bila laptop 5× lebih lambat (sekitar 0,5 s
per menit untuk 40 seri). pandas tidak dibutuhkan.

### 4.6 Support/resistance dan regime

Tidak ada library khusus yang layak. Rancangan (diuji di Phase 6):

- Swing high/low gaya fractal 5 candle, dikelompokkan bila jaraknya < 0,25×ATR. Kekuatan level dari
  jumlah sentuhan dan umur.
- Pivot klasik dari candle harian sebelumnya.
- Profil volume dari volume candle per bin harga (opsional).
- Regime: ADX(14) dan kemiringan EMA untuk tren; ATR% dan persentil volatilitas realisasi untuk
  volatilitas. ADX diuji terhadap `talib.ADX`.

## 5. Backtest, paper trading, validasi statistik

### 5.1 Kandidat

| Kandidat | Versi (tanggal) | Aktivitas | Lisensi | Py3.12 / ukuran | pip-audit | Smoke test | Keputusan |
|---|---|---|---|---|---|---|---|
| Event study + paper trading numpy sendiri | - | - | milik proyek | numpy | bersih | dasar semua angka §5.2 | PAKAI |
| [backtesting.py](https://github.com/kernc/backtesting.py) | 0.6.6 (2026-07-22) | push 2026-08-05 | **AGPL-3.0** | venv 181 MB (pandas, bokeh) | bersih | 11 trade sama persis dengan numpy; harga entry beda ≤ 1,5e-11 | REFERENSI SAJA (di luar repo) |
| [vectorbt](https://github.com/polakowo/vectorbt) | 1.2.2 (2026-11-28) | push 2026-11-28 | Apache-2.0 + **Commons Clause** | 67 distribusi, 665 MB, numba | bersih | 11 trade sama; return beda ≤ 0,0033 poin persen | REFERENSI SAJA (di luar repo) |
| [backtrader](https://github.com/mementum/backtrader) | 1.9.78.123 (2023-04-19) | push terakhir 2024-08-19 | GPL-3.0 | murni | bersih | jalan di Python 3.12 | TOLAK |
| [freqtrade](https://github.com/freqtrade/freqtrade) | 2026.11 | push 2026-12-08 | GPL-3.0 | WSL: 54 menit instal, 82 paket, 693 MB | hanya pip | - | REFERENSI SAJA (desain dry-run, lookahead-analysis, recursive-analysis) |
| [nautilus_trader](https://github.com/nautechsystems/nautilus_trader) | 1.231.0 (2026-08-02) | push 2026-12-09 | LGPL-3.0 | WSL: 910 MB | hanya pip | - | TOLAK |
| [quantstats](https://github.com/ranaroussi/quantstats) | 0.0.86 (2026-09-27) | push 2026-11-02 | Apache-2.0 | venv 354 MB | hanya pip | jalan | REFERENSI SAJA (definisi metrik) |

Lisensi, dengan asumsi repo bisa jadi publik:

- **AGPL-3.0 (backtesting.py)**: bila diimpor oleh kode proyek, seluruh proyek yang didistribusikan
  atau dijalankan sebagai layanan jaringan wajib ikut AGPL.
- **GPL-3.0 (backtrader, freqtrade)**: bila diimpor, distribusi proyek wajib GPL.
- **LGPL-3.0 (nautilus_trader, python-telegram-bot)**: boleh diimpor dari kode non-LGPL. Perubahan
  pada library itu sendiri wajib dibuka.
- **Commons Clause (vectorbt)**: bukan lisensi open source OSI; melarang menjual perangkat lunaknya
  ([vectorbt.dev](https://vectorbt.dev/terms/license/)).
- Memakai alat-alat ini hanya sebagai skrip riset terpisah di luar repo, tanpa didistribusikan, tidak
  memicu kewajiban di atas. Kode proyek tidak boleh mengimpornya.

### 5.2 Hasil event study (bukti bahwa biaya menentukan segalanya)

Sinyal: Bullish Engulfing + RSI14 < 35, BTCUSDT 15m, Desember 2025–November 2026 (35.040 candle, tanpa
celah). Masuk di open candle berikutnya, keluar setelah 4 candle. Sinyal yang berdekatan ikut dihitung
semua (boleh tumpang tindih; koreksi 10 Des 2026, harness `part_a` tidak menyaring tumpang tindih). Biaya
0,1% fee + 0,05% slippage per sisi, lebih rendah dari asumsi biaya Ajaib
([`es_validation.txt`](evidence/phase2/runs/backtest/outputs/es_validation.txt)):

| Periode | n | Hit rate bersih (Wilson 95%) | Rata-rata bersih | Rata-rata kotor |
|---|---:|---|---:|---:|
| 12 bulan | 126 | 19,0% (13,1–26,8%) | −0,337% | −0,037% |
| In-sample (Des–Jul) | 87 | 17,2% (10,7–26,5%) | −0,379% | −0,080% |
| Out-of-sample (Agu–Nov) | 39 | 23,1% (12,6–38,3%) | −0,242% | +0,057% |
| Pembanding: semua candle, tanpa biaya | 34.836 | 49,8% | −0,004% | −0,004% |

- Tanpa biaya pun pola ini tidak punya keunggulan: hit rate kotor 46,8%, di bawah pembanding 49,8%.
- Biaya pulang-pergi sekitar 0,3%, jauh di atas gerak rata-rata 4 candle. Untuk trading cepat, biaya
  harus dihitung sebelum peluang apa pun dilaporkan.

### 5.3 Jebakan, dengan angka

- **Optimisme walk-forward**: memilih 1 dari 20 konfigurasi di 3 bulan lalu mengujinya di bulan
  berikutnya menghasilkan rata-rata out-of-sample −0,41%. Beberapa pilihan terbaik in-sample (+0,07%)
  jatuh ke −0,90% out-of-sample.
- **Uji berganda**: 400 sinyal acak menghasilkan 16 temuan palsu pada p < 0,05 (harapannya sekitar
  20). Setelah koreksi Benjamini–Hochberg q = 0,05: 0. Untuk 400 uji pola nyata: 50 lolos p < 0,05
  in-sample, 3 lolos BH, dan 0 dari yang lolos BH terulang out-of-sample. 46 uji punya n < 30.
- **Ukuran sampel**: membedakan hit rate 55% dari 50% (α = 0,05, power 80%) butuh 783 sampel.
- **Lookahead**: sinyal baru diketahui saat candle tutup. Entry di open candle sinyal itu curang. Entry
  di close tanpa jeda terlalu optimis. Yang dipakai: open candle berikutnya + slippage.
- **Survivorship**: discovery aset memakai daftar hari ini. Backtest lintas aset wajib memakai daftar
  aset pada tanggal uji, termasuk yang sudah delisting.

### 5.4 Aturan klaim dan paper trading

1. Tidak ada klaim akurasi kecuali n ≥ 100 di out-of-sample, lolos koreksi BH, dan biaya sudah dihitung.
   Di bawah itu, tulis "belum cukup bukti".
2. "Confidence" di laporan = kualitas bukti (ukuran sampel, konsistensi IS/OOS, jumlah konfirmasi
   independen), bukan peluang profit.
3. Simpan per sinyal: `detector_version`, hash parameter, dataset + checksum, n, hit rate + interval
   Wilson, rata-rata/median bersih, MAE/MFE, profit factor, periode IS/OOS.
4. Paper trading: fill virtual di open candle berikutnya + fee + slippage, ledger append-only, tidak
   pernah memanggil API order. Simulasi ulang dari ledger sama persis dengan hitungan batch (selisih 0).
   Transaksi manual pengguna dibandingkan dengan fill virtual sebagai "shortfall" dalam bps (contoh run:
   12 bps) ([`paper_sim.txt`](evidence/phase2/runs/backtest/outputs/paper_sim.txt)).

## 6. Berita, makro/geopolitik, komunitas, sentimen

### 6.1 Kandidat

| Kandidat | Versi (tanggal) | Aktivitas | Lisensi/terms | Ukuran | pip-audit | Smoke test | Keputusan |
|---|---|---|---|---|---|---|---|
| [feedparser](https://github.com/kurtmckee/feedparser) | 6.0.14 (2026-07-30) | push 2026-11-02 | BSD-2-Clause (GitHub menampilkan NOASSERTION) + `feedparser-sgmllib` PSF-2.0 | 0,5 MB | bersih | 34 feed berhasil diparse; zona waktu terbaca di 32 | PAKAI |
| [trafilatura](https://github.com/adbar/trafilatura) | 2.4.0 (2026-11-23) | push 2026-12-07 | Apache-2.0 | 20 MB (lxml, dateparser) | bersih | 1 artikel diekstrak dalam 157 ms | REFERENSI SAJA |
| [newspaper4k](https://github.com/AndyTheFactory/newspaper4k) | 0.9.6.1 | 137 issue+PR terbuka | MIT | 39 MB | bersih | artikel yang sama 3,8 s, import 15,9 s | TOLAK |
| GDELT DOC 2.0 API ([gdeltdoc](https://github.com/alex9smith/gdelt-doc-api) 1.12.0) | API | wrapper push 2025-04 | API gratis; wrapper MIT | wrapper menarik pandas (131 MB) | bersih | koneksi di-reset di PC dev | PAKAI SEBAGIAN (API lewat httpx, tanpa wrapper) |
| [atproto](https://github.com/MarshalX/atproto) / Jetstream | 0.0.75 (2026-11-14) | push 2026-12-06 | MIT / Apache-2.0 | 41 MB | bersih | API publik jalan; Jetstream 5 menit stabil | PAKAI SEBAGIAN (Jetstream lewat `websockets`) |
| Reddit ([asyncpraw](https://github.com/praw-dev/asyncpraw) 8.0.3) | - | aktif | OAuth wajib | 7 MB | bersih | gagal tanpa `client_id` | TOLAK (sekarang) |
| [Telethon](https://github.com/LonamiWebs/Telethon) | 1.46.0 | GitHub diarsipkan Feb 2026, pindah ke Codeberg | MIT | 15 MB | bersih | butuh `api_id`/`api_hash` + login nomor HP | TOLAK |
| pytrends | - | - | tidak resmi | 140 MB (pandas) | bersih | Google menjawab 429 | TOLAK |
| [vaderSentiment](https://github.com/cjhutto/vaderSentiment) | 3.3.2 (2020) | rilis terakhir 2020 | MIT | 3 MB | bersih | 12/30 cocok; judul Indonesia semua bernilai 0 | TOLAK |
| FinBERT ([ProsusAI/finbert](https://huggingface.co/ProsusAI/finbert)) | model HF | - | **CC BY-NC-SA 4.0** (non-komersial) | bobot 438 MB + torch | - | 17/30 cocok; 100 judul 10,8 s (2 thread) | TOLAK |
| CryptoBERT ([ElKulako/cryptobert](https://huggingface.co/ElKulako/cryptobert)) | model HF | - | MIT | 499 MB; int8 ONNX 126 MB | - | 10/30 cocok; ONNX int8 100 judul 0,96 s | TOLAK |
| Indonesian RoBERTa sentiment (w11wo) | model HF | 2023 | MIT | 499 MB; int8 126 MB | - | ONNX int8 100 judul 1,04 s | REFERENSI SAJA |
| Gemini 3.5 Flash-Lite (batch, JSON schema) | API | - | free tier, data boleh dipakai Google | 0 | - | 27/30 cocok, 30 judul per request, 2,4 s | PAKAI SEBAGIAN (berita publik saja) |

Catatan:

- **Reddit**: sejak akhir Mei 2026, URL `.json` tanpa login menjawab 403. RSS disebut sebagai
  permukaan berikutnya yang akan ditutup
  ([dev.to](https://dev.to/tonywangca/why-reddit-blocked-unauthenticated-json-in-2026-and-how-to-still-get-reddit-data-58b9)).
  API OAuth gratis dibatasi 100 query/menit per client ID dan perlu pendaftaran aplikasi
  ([activepieces](https://www.activepieces.com/blog/reddit-api-access-in-2026-how-to-get-started)).
  Bisa ditambahkan nanti bila pengguna mau mendaftar.
- **X/Twitter**: hanya berbayar. Mirror tidak resmi tidak andal. Tidak dipakai.
- **GDELT**: minta maksimal 1 request per 5 detik
  ([dev.to](https://dev.to/dedicated_crest/a-free-google-alerts-alternative-monitoring-global-news-with-the-gdelt-doc-api-51fh)),
  mode artikel maksimal 250 hasil, cakupan 3 bulan. Cukup untuk konfirmasi silang dan pencarian
  geopolitik/regulasi.
- **CryptoPanic**: API perlu token dari pendaftaran
  ([dev.to](https://dev.to/tigusigalpa/stop-plumbing-crypto-news-apis-by-hand-introducing-cryptopanic-go-j08)).
  Status free tier Desember 2026 belum terverifikasi.
- **Bluesky Jetstream** selama 310 detik: sekitar 2.070 post/menit secara global, tetapi hanya 5,8 per
  menit yang menyebut BTC/ETH/crypto (BTC 3,1/menit)
  ([`jetstream_result_300s.json`](evidence/phase2/runs/news-community/evidence/jetstream_result_300s.json)).
  Sinyalnya tipis. Pakai untuk lonjakan perhatian, bukan untuk skor sentimen.
- **Model lokal**: torch CPU + transformers menambah RAM sekitar 500 MB per model. Akurasinya di judul
  kripto rendah (33–57%), lisensi FinBERT non-komersial, dan laptop Z480 tidak punya AVX2. Tidak layak.
- Label referensi 30 judul dibuat oleh sub-agent (sebuah LLM), bukan manusia. Angka kecocokan bersifat
  indikatif dan bisa menguntungkan model LLM. Phase 6 perlu set label buatan pengguna.

### 6.2 Uji feed (PC dev)

Bisa diakses dari PC dev ([`feeds_result.md`](evidence/phase2/runs/news-community/evidence/feeds_result.md),
[`feeds_result2.md`](evidence/phase2/runs/news-community/evidence/feeds_result2.md)). Kolom "umur" =
umur item terbaru saat diuji:

| Kelompok | Sumber yang jalan (latensi, umur item terbaru) |
|---|---|
| Kripto (EN) | CoinDesk via FeedBurner (306 ms, 118 menit), CryptoBriefing (306 ms, 12 menit), NewsBTC (96 ms, 35 menit), Protos, DL News, rekt.news (insiden/exploit) |
| Resmi AS | Fed press_all/monetary/speeches, SEC press & litigation, CFTC general & enforcement, BLS latest & CPI, US Treasury |
| Resmi internasional | ECB press, BIS press |
| Makro (EN) | CNBC top (171 ms, 2 menit), CNBC economy, Bloomberg markets, WSJ markets, MarketWatch, FT, BBC business, Al Jazeera |
| Indonesia | CNBC Indonesia market/news/semua (umur 3–17 menit), Antara ekonomi & finansial |
| Agregator | Google News RSS EN/ID (umur 18–21 menit). robots.txt melarang crawler umum; hanya untuk penemuan, bukan sumber utama |

Diblokir di PC dev, belum diuji: CoinDesk RSS utama, Cointelegraph (termasuk Indonesia), The Block,
Decrypt, Bitcoin Magazine, CryptoSlate, Blockworks, The Defiant, BeInCrypto (termasuk Indonesia),
Bitcoin.com, Bitcoinist, U.Today, blog Ethereum Foundation, Blockchainmedia.id, Kontan, status page
Kraken/Coinbase, pengumuman Binance/Indodax. Bisnis.com dan Coinvestasi menjawab 403. Feed OFAC 404.

### 6.3 Kategori berita → sumber

| Kategori | Utama | Cadangan / konfirmasi |
|---|---|---|
| Fed, suku bunga, inflasi, USD | Fed press/monetary, BLS CPI, kalender FOMC resmi | CNBC economy, Bloomberg/WSJ RSS, GDELT |
| Bank sentral lain, BI | ECB, BIS, siaran pers BI | CNBC Indonesia, Antara |
| Saham, ekonomi global | CNBC, MarketWatch, FT, BBC | GDELT |
| Politik, geopolitik, sanksi | Al Jazeera, BBC, US Treasury | GDELT (kata kunci sanksi/perang/tarif) |
| Regulasi & penegakan (AS, Indonesia) | SEC, CFTC, OJK | DL News, Protos, CNBC Indonesia |
| ETF, adopsi | CoinDesk FeedBurner, CryptoBriefing | GDELT, Google News RSS |
| Exchange: gangguan, insolvensi | pengumuman Binance/Indodax (cek dari laptop) | DL News, Protos |
| Exploit/hack | rekt.news | DL News, The Block (laptop) |
| Token unlock, whale | belum ada sumber gratis yang terverifikasi | data on-chain: di luar cakupan sekarang |

### 6.4 Dedupe dan konfirmasi independen

- Kanonisasi URL (buang parameter `utm_*`, `ref`, fragmen; ikuti redirect FeedBurner/Google News),
  hash judul yang dinormalisasi, lalu kemiripan judul (Jaccard token ≥ 0,6 dalam jendela 6 jam).
- "Terkonfirmasi" = satu sumber resmi (regulator, bank sentral, exchange terkait) ATAU minimal dua
  publisher berbeda pemilik yang tidak saling mengutip. Hanya berita terkonfirmasi yang boleh menjadi
  P0/P1.
- Waktu terbit diambil dari feed (zona waktu terbaca di 32 dari 34 feed yang jalan) dan dibandingkan
  dengan waktu harga mulai bergerak. Korelasi waktu dicatat sebagai korelasi, bukan sebab.

## 7. Kerangka agen, SDK Gemini, Telegram, grafik

### 7.1 Kandidat

Ukuran image Docker diukur dari `python:3.12.16-slim-bookworm` (185 MB). Image dengan pin proyek saja:
288 MB, import 1,75 s
([`docker_build_sizes.txt`](evidence/phase2/runs/agents-telegram/evidence/docker_build_sizes.txt),
[`docker_measure.txt`](evidence/phase2/runs/agents-telegram/evidence/docker_measure.txt)).

| Kandidat | Versi (tanggal) | Lisensi | Konflik pin | Tambahan image / import (Linux) | pip-audit | Smoke test offline | Keputusan |
|---|---|---|---|---|---|---|---|
| Klien httpx sendiri (Telegram + Gemini) | - | milik proyek | - | 0 MB | - | long polling, offset aman saat crash, 409, allowlist, tombol Konfirmasi/Batal; REST Gemini dengan retry 429/503 | PAKAI |
| [python-telegram-bot](https://github.com/python-telegram-bot/python-telegram-bot) | 22.8 (2026-06-12) | LGPL-3.0-only (PyPI; repo memuat teks GPL + LGPL) | **ya**: butuh `httpx>=0.27,<0.29` | +10 MB / 1,05 s (dengan httpx 0.28.1) | - | jalan setelah httpx diturunkan | TOLAK |
| [aiogram](https://github.com/aiogram/aiogram) | 3.34.0 (2026-11-22) | MIT | tidak | +32 MB / 7,2 s (Windows 12,7 s) | bersih | jalan | TOLAK |
| [LangGraph](https://github.com/langchain-ai/langgraph) | 1.3.0 (2026-12-08) | MIT | tidak | +74 MB, +25 distribusi / 2,3 s | bersih | `interrupt()` + resume untuk konfirmasi jalan | TOLAK (sekarang) |
| [pydantic-ai-slim[google]](https://github.com/pydantic/pydantic-ai) | 2.80.0 (2026-12-09) | MIT | tidak, tetapi menarik google-genai 2.34 dan `httpx2` | +100 MB / 3,5 s | bersih | `TestModel`/`FunctionModel` jalan | TOLAK |
| [google-genai](https://github.com/googleapis/python-genai) | 3.8.0 (2026-12-08) | Apache-2.0 | tidak | +60 MB, +16 distribusi / 1,8 s | bersih | `response_schema`, `client.aio`, retry jalan dengan transport mock | REFERENSI SAJA |
| [matplotlib](https://matplotlib.org) | 3.11.2 | PSF-style | tidak | +232 MB / 1,6 s; render 0,4 s | bersih | PNG headless (Agg) jalan; perlu `MPLCONFIGDIR` yang bisa ditulis | TOLAK (terlalu berat) |
| [mplfinance](https://github.com/matplotlib/mplfinance) | 0.12.10b0 (2023-08-02) | BSD-style | tidak | +340 MB | bersih | **gagal import**: `No module named 'six'` (terulang di Windows dan Linux) | TOLAK |
| [Pillow](https://github.com/python-pillow/Pillow) | 13.0.0 | MIT-CMU | tidak | +30 MB / 0,2 s; render 0,07 s, PNG 21 KB, RSS 26 MB | - | candlestick PNG digambar sendiri | PAKAI SEBAGIAN (opsional, nanti) |

### 7.2 Alasan

- **Telegram inbound** cukup memperluas `app/notifier/telegram.py` dengan `getUpdates` long polling.
  Smoke test sub-agent menunjukkan bagian sulitnya bisa diuji tanpa framework: offset disimpan
  setelah handler sukses (update tidak hilang atau dobel saat crash), HTTP 409 bila ada poller lain,
  pesan dari user di luar allowlist dibuang tanpa balasan, dan `callback_query` untuk tombol
  Konfirmasi/Batal ([`smoke_own_httpx.txt`](evidence/phase2/runs/agents-telegram/evidence/smoke_own_httpx.txt)).
  python-telegram-bot memaksa downgrade httpx; aiogram membawa aiohttp dan dispatcher sendiri.
- **LangGraph** menawarkan graf state, checkpoint, dan human-in-the-loop. Di proyek ini semua state
  penting (transaksi, konfirmasi tertunda, posisi) sudah harus ada di PostgreSQL, alurnya pendek, dan
  mayoritas deterministik. Checkpointer LangGraph akan menjadi sumber state kedua. Delapan "agen" di
  prompt cukup menjadi modul Python dengan antarmuka jelas, berkomunikasi lewat Redis Streams seperti
  sekarang. Evaluasi ulang hanya bila nanti ada penalaran LLM multi-langkah.
- **google-genai** bagus, tetapi proyek hanya butuh satu endpoint dengan JSON schema. Klien sendiri
  memakai rate limiter/circuit breaker yang sudah ada dan memberi kontrol penuh atas anggaran.
  `httpx2` adalah klien HTTP generasi baru dari tim pydantic
  ([pydantic/httpx2](https://github.com/pydantic/httpx2)); ekosistem mulai bergeser ke sana, tapi
  proyek tetap di httpx 0.29.
- **Grafik** tidak wajib di prompt (template Telegram berbasis teks). Kalau nanti dibutuhkan, Pillow
  cukup.
- Penjadwal: tidak perlu APScheduler. Loop asyncio dan watchdog di `ServiceRuntime` sudah cukup.

## 8. MCP servers dan Skills

- **Runtime**: tidak ada MCP server di backend. Layanan memanggil API langsung, dan menambah lapisan
  tool-calling hanya menambah permukaan serangan.
- **Server referensi MCP**: GitHub, PostgreSQL, SQLite, Redis, dan sembilan server lain sudah dipindah ke
  `servers-archived` (tanpa commit sejak 28 Mei 2025). Repo resmi tinggal menyimpan tujuh server
  contoh, dan README-nya menyebut server itu bukan untuk produksi
  ([servers-archived](https://github.com/modelcontextprotocol/servers-archived),
  [startdebugging](https://startdebugging.net/2026/08/migrate-off-archived-mcp-reference-servers/),
  [ainfluencer](https://ainfluencer.com/best-mcp-servers/)).
- **Untuk pengembangan (opsional)**: server MCP GitHub resmi dalam mode read-only. Untuk database,
  hanya server yang benar-benar read-only dengan role PostgreSQL khusus `SELECT`. Risiko utamanya
  prompt injection: tabel berita akan berisi teks dari internet, dan teks itu bisa dibaca agen sebagai
  instruksi. Jangan pernah memberi akses tulis, token produksi, atau MCP Telegram.
- **Agent Skills**: format terbuka berupa folder dengan `SKILL.md`. Format ini sudah diserahkan ke
  Agentic AI Foundation (Linux Foundation) pada Oktober 2026 dan didukung banyak alat, termasuk Kiro
  ([agentskills.io](https://agentskills.io/home), [productbuilder](https://www.productbuilder.net/learn/agent-skills),
  [devtoollab](https://devtoollab.com/blog/agent-skills-open-standard-guide)). Untuk proyek ini
  manfaatnya kecil. Prosedur tes/migrasi/deploy lebih cocok ditulis sebagai steering Kiro
  (`.kiro/steering/`) atau di `docs/`. Skill di [anthropics/skills](https://github.com/anthropics/skills)
  tidak relevan, dan lisensinya per skill (tidak ada lisensi tingkat repo).

## 9. Ringkasan lisensi

| Lisensi | Komponen | Dampak |
|---|---|---|
| MIT / BSD / Apache-2.0 / PSF | numpy, feedparser, TA-Lib, ccxt, google-genai, LangGraph, aiogram, Pillow, atproto | aman diimpor; simpan notice |
| LGPL-3.0 | python-telegram-bot, nautilus_trader, tulipy, finta | boleh diimpor; perubahan pada library wajib dibuka |
| GPL-3.0 | backtrader, freqtrade | jangan diimpor oleh kode proyek |
| AGPL-3.0 | backtesting.py | jangan diimpor oleh kode proyek |
| Apache-2.0 + Commons Clause | vectorbt | bukan open source; jangan diimpor |
| CC BY-NC-SA 4.0 (model) | FinBERT | non-komersial; tidak dipakai |
| Syarat layanan data | Yahoo, Google News, Reddit, Gemini free tier, CoinGecko (atribusi) | ikuti syarat; Gemini free tier: jangan kirim data pribadi |

## 10. Dependensi yang diusulkan untuk Phase 5

| Paket | Tujuan | Tambahan |
|---|---|---|
| `numpy` (runtime) | indikator, pola, event study, paper trading | sekitar 66 MB di Linux (numpy + numpy.libs) |
| `feedparser` (runtime) | RSS/Atom | 0,5 MB |
| `TA-Lib==0.8.4` (dev/test) | pembanding angka indikator dan bentuk pola | 37 MB, hanya di image test |
| `Pillow` (runtime, opsional, nanti) | grafik PNG sederhana | sekitar 30 MB |

Tidak ditambahkan: ccxt, yfinance, pandas, pandas-ta, ta, talipp, backtesting.py, vectorbt, backtrader,
freqtrade, LangGraph, pydantic-ai, google-genai, python-telegram-bot, aiogram, matplotlib, mplfinance,
trafilatura, newspaper4k, torch/transformers.

Catatan image: `pip 25.0.1` di image dasar punya kerentanan yang diketahui. Phase 3 perlu mengecek
apakah `backend/Dockerfile` sudah meng-upgrade pip atau membuangnya dari image runtime.

## 11. Belum terverifikasi dan tindakan pengguna

Belum terverifikasi (alasan):

1. Biaya trading, spread, dan ekspor transaksi Ajaib Kripto: tidak ada halaman resmi yang bisa diakses.
2. API publik Ajaib: 403 Cloudflare dari PC dev.
3. Semua host yang diblokir Fortinet: exchange, CoinGecko, CoinPaprika, banyak feed kripto, pengumuman
   Binance/Indodax, GDELT.
4. Kuota Gemini free tier untuk project pengguna: Google tidak menerbitkan angkanya.
5. Kecepatan semua komponen di laptop Z480.
6. Tarif 1% PPh untuk platform luar negeri yang tidak ditunjuk.
7. Akurasi sentimen dengan label manusia.

Tindakan yang diperlukan dari pengguna:

1. **Rotasi key Gemini** (sempat ditempel di chat). Batasi key baru ke Generative Language API, lalu
   ganti nilainya di `.env`.
2. Buat bot Telegram kedua untuk PC dev lewat @BotFather (`/newbot`), lalu ganti `TELEGRAM_BOT_TOKEN` di
   `.env` PC ini. Bot produksi @cnyocrypto_bot tetap hanya di laptop.
3. Dari aplikasi Ajaib: catat fee yang tertera di rincian satu order beli dan satu order jual, dan cek
   apakah ada menu ekspor riwayat transaksi.
4. Di laptop: jalankan dua query di §14 `REPOSITORY_AUDIT.md`, dan izinkan uji jangkauan host
   (exchange, feed, Ajaib API, GDELT) di Phase 6.
5. Opsional: daftar CoinGecko Demo (gratis) atau aplikasi Reddit OAuth kalau ingin sumber itu dipakai.

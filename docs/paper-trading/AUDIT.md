# Audit untuk uji paper trading 30 hari

Tanggal: 14 Desember 2026 · Basis: commit `3ed74c7` · Status: bahan keputusan, belum ada kode yang diubah

Brief pengguna 14 Des 2026: "Crypto Intelligence & 30-Day Paper Trading Validation". Dokumen ini menjawab apa yang
sudah ada, apa yang kurang, dan apa yang bisa dipakai ulang. Audit menyeluruh sebelumnya ada di
[`REPOSITORY_AUDIT.md`](../upgrade/REPOSITORY_AUDIT.md) (9 Des); di sini hanya selisihnya. Rancangan:
[`BLUEPRINT.md`](BLUEPRINT.md). Urutan kerja: [`IMPLEMENTATION_PLAN.md`](IMPLEMENTATION_PLAN.md).

## 1. Ringkasan

- Yang sudah kuat dan dipakai ulang:
  - data pasar 24/7: Binance 1m–1w, Indodax 1m–1d, order book, cek silang OKX dan CoinGecko;
  - perbaikan celah candle;
  - backup dengan uji restore;
  - pemantauan service dan sumber data;
  - pengiriman Telegram tepat sekali;
  - akuntansi rata-rata tertimbang (M2) dan valuasi IDR (M3);
  - statistik riset (Wilson, binomial, Benjamini–Hochberg);
  - backtest yang mengisi order di open candle berikutnya.
- Engine paper trading dalam rupiah belum ada. `paper_trades` (migrasi `0008`) hanya menyimpan return per sinyal
  aturan v1. Tidak ada saldo kas, kuantitas, alokasi Rp100.000 per aset, kurva nilai portofolio, atau benchmark yang
  berjalan.
- Aturan sinyal v1 gagal uji 12 bulan: rata-rata −72,6% per aset, dibanding −43,9% bila ditahan
  ([`SIGNALS.md`](../SIGNALS.md)). Aturan itu tidak layak menjadi pengambil keputusan uji 30 hari.
- Analisis teknikal di aplikasi baru RSI dan EMA. MACD, SMA, Bollinger, ATR, dan 6 pola candle sudah cocok dengan
  TA-Lib di prototipe Phase 2, tetapi belum dipindah ke `app/`. Support/resistance masih sederhana. Swing dan
  struktur pasar belum ada.
- Berita: 3 feed tanpa kategori, verifikasi, atau penyimpanan, dengan 24–96 pesan per hari. Ini sumber kebisingan
  Telegram terbesar. Fear & Greed hanya ditampilkan. Sentimen komunitas belum ada.
- Analisis risiko portofolio (ATR, drawdown, korelasi, konsentrasi, skenario) belum ada.
- Status produksi belum diketahui. Per 10 Des, laptop menjalankan `67df851` (skema `0007`: tanpa service `backup`,
  `bot`, `news`, maupun sinyal). Deploy terjadwal 12 Des 03:30 WIB belum dikonfirmasi. Uji 30 hari butuh versi baru
  berjalan di mesin 24/7.

## 2. Matriks kebutuhan

| Brief | Kebutuhan | Status | Bukti | Catatan |
|---|---|---|---|---|
| §3 | Saldo kas virtual, kepemilikan, kuantitas | Belum | `PaperTrade` (`backend/app/models/signals.py`) tanpa kas atau nominal | |
| §3 | Waktu dan harga fill, fee, slippage | Sebagian | `backend/app/ta/paper.py` (`ajaib_assumed_v1`), `backend/app/ta/live.py` | Hanya `ret_net`. Fee dan pajak dalam rupiah tidak disimpan; harga tersimpan sebelum slippage |
| §3 | Alasan dan kondisi pasar saat keputusan | Sebagian | `ta_signals.context` (`backend/app/ta/rules.py`) | Tanpa volume, spread, kurs, hash input, versi kode |
| §3 | Tidak bertransaksi dicatat sebagai keputusan | Ada | baris `direction='neutral'` per aset per candle 4h | Konsepnya dipakai ulang |
| §3 | Catch-up dan idempotensi | Ada | `backend/app/ta/live.py`, `backend/tests/integration/test_signals_flow.py` | Cacat: candle yang dilewati membuang fill yang tertunda |
| §3 | Keluar vs tetap memegang | Sebagian | `buy_hold_return` per periode di backtest | Belum per transaksi, belum live |
| §4A | RSI, EMA | Ada, cocok TA-Lib | `backend/app/ta/indicators.py`, `backend/tests/unit/test_ta_indicators.py` | |
| §4A | SMA, MACD, Bollinger, ATR | Prototipe | `docs/upgrade/evidence/phase2/runs/ta-patterns/scripts/own_ind.py` | Perlu dipindah ke `app/` dengan data acuan TA-Lib baru |
| §4A | Support/resistance, struktur, tren | Sebagian | `backend/app/ta/rules.py`: low/high 42 candle 4h, EMA20 > EMA50 | Swing high/low belum ada |
| §4A | Volume dan anomali volume | Ada (untuk alert) | `backend/app/analysis/detectors.py`: robust z per jam dalam minggu, 8 minggu | Bisa dipakai ulang sebagai fitur |
| §4B | 7 pola candle dengan cek konteks | Prototipe (6 pola) | `…/ta-patterns/scripts/own_patterns.py`: 0 beda dengan TA-Lib di data 1h | Pin Bar belum ada. Cek konteks baru rancangan |
| §4C | 5m, 15m, 1h, 4h, 1d | Data ada | Binance 1m–1w (WebSocket dan REST), Indodax 1m–1d | Logika multi-timeframe hanya di gate alert (cacat R3) |
| §4D | Berita berkategori, terverifikasi, tanpa duplikat | Sebagian | `backend/app/services/news.py`: CoinDesk, Cointelegraph, Decrypt; dedupe di Redis 7 hari | Tanpa kategori, verifikasi, relevansi, dan tabel. Error Gemini membuang seluruh digest |
| §4E | Fear & Greed, sentimen komunitas | Sebagian | F&G diambil tiap siklus berita, tidak disimpan | Komunitas belum ada |
| §5 | Portofolio persisten, jejak audit | Ada untuk transaksi pengguna | M2/M3: tabel `portfolio_*`, `fx_rates` | Tanpa kas; CHECK `source` dan `kind` mengunci ke Telegram. `ledger.rebuild` dan `value_position` bisa dipakai ulang |
| §6 | Volatilitas, ATR, drawdown, konsentrasi, likuiditas, korelasi, skenario | Belum | EWMA σ hanya di alert; order book di `orderbook_snapshots` | Data likuiditas Binance sudah ada: spread dan kedalaman ±1%/±2% |
| §7 | Benchmark ditahan dan kas | Sebagian | backtest per aset dan rata-rata sama bobot | Belum live, tanpa kas, tanpa benchmark satu aset dengan modal yang sama |
| §8 | Metrik kinerja | Sebagian | `backend/app/research/backtest.py`, `signal_stats`: win rate, Wilson, profit factor, MAE/MFE | Tanpa Sharpe, drawdown portofolio, dan per strategi. `signals-report` menggabungkan 5 aset seolah berurutan |
| §9A | Briefing pasar harian | Belum | laporan 07:00 hanya kesehatan sistem | |
| §9B | Alert pasar penting | Sebagian | alert #2/#3 dalam shadow mode; HIGH dan EXTREME tetap dikirim | Cacat R1–R4, R7, R8, R11, R14 masih terbuka |
| §9C | Laporan portofolio | Sebagian | `/portfolio` untuk transaksi pengguna | Belum untuk paper trading |
| §9D | Laporan paper trading | Belum | | |
| §9E | Kesehatan sistem, dedupe, cooldown | Ada | `backend/app/notifier/health.py`, `backup.py`, `delivery.py` | Service `news` dan error signal_runner tidak dipantau. Laporan yang gagal terkirim tidak dilaporkan ulang |
| §11 | Tanpa look-ahead, timestamp benar, biaya | Ada di backtest | fill di open berikutnya, UTC, `dataset_hash` | Bias survivorship belum ditangani; `is_complete` diabaikan |
| §11 | Backtest dipisah dari forward | Sebagian | `signal_stats.split` | |
| §13 | Tanpa API key exchange, tanpa order | Ada | konektor hanya memanggil endpoint publik `GET` | |

## 3. Database dan jadwal

- Retensi tidak menghalangi uji 30 hari:
  - `candles`: tanpa retensi, kompresi setelah 30 hari;
  - `orderbook_snapshots` dan `price_checks`: 90 hari;
  - `ta_signals`: 365 hari;
  - tabel biasa: tanpa retensi.
- Dump harian "penting" tidak memuat hypertable (`infrastructure/backup/backup.sh`), jadi `ta_signals` hanya ada di dump
  penuh mingguan. Tabel paper trading sebaiknya tabel biasa supaya masuk dump harian.
- Jadwal yang ada:
  - ingestor: WebSocket kline, perbaikan celah tiap 600 s, sampel order book 30 s, snapshot kedalaman 300 s, OKX 30 s,
    CoinGecko 300 s, Indodax 60 s;
  - analysis: alert per candle, signal_runner tiap 60 s;
  - notifier: cek kesehatan tiap 15 s, laporan harian 07:00 WIB;
  - backup: penting 03:00 WIB harian, penuh Minggu 03:30 WIB;
  - news: tiap 900 s;
  - bot: long polling.
- Kurs USDT/IDR tidak disimpan terus-menerus. Kurs hanya diambil service `bot` saat ada perintah portofolio.

## 4. Sumber data

Dicek 14 Des 2026 dari PC dev. Rincian ada di
[`evidence/research-2026-12-14.md`](evidence/research-2026-12-14.md) dan
[`evidence/selection-dryrun-2026-12-14.txt`](evidence/selection-dryrun-2026-12-14.txt).

| Sumber | Hasil | Dipakai untuk |
|---|---|---|
| Binance data-api | Bisa diakses. `USDTIDR` 1m tersedia sejak 29 Nov 2025 12:30 UTC | harga, kurs, volume |
| CoinGecko | Diblokir firewall PC dev. Tanpa key sekitar 5 permintaan per menit; ID kategori belum terverifikasi | market cap untuk pemilihan aset, dijalankan di laptop |
| Indodax | Diblokir firewall PC dev; jalan di laptop | harga IDR pembanding, daftar pasangan IDR |
| Alternative.me Fear & Greed | Bisa diakses. Harian sejak 1 Feb 2018. Nilai 14 Des: 6 (Extreme Fear). Sumber wajib dicantumkan | sentimen |
| GDELT DOC 2.0 | Bisa diakses, 1 permintaan per 5 detik | geopolitik dan makro |
| Federal Reserve, SEC (RSS) | Bisa diakses | bank sentral, regulasi |
| Bank Indonesia | Tidak ada RSS; halaman siaran pers HTML | kebijakan BI |
| Bluesky Jetstream v2 | Bisa diakses, tanpa key | volume percakapan komunitas |
| Reddit | Permintaan akses baru ditutup sejak 31 Okt 2026; API publik berakhir Maret 2027 | tidak dipakai |
| CryptoPanic, CoinMarketCap Fear & Greed | Butuh key; free tier CryptoPanic tidak terverifikasi | tidak dipakai |

Likuiditas 24 jam Binance (14 Des 01:21 UTC, Minggu ke Senin): BTC US$783 juta, ETH US$379 juta, SOL US$124 juta,
XRP US$47 juta, BNB US$30 juta. Di antara aset lain: ZEC US$53 juta dan HYPE US$40 juta. Peringkat market cap tidak bisa
diambil dari PC dev, jadi pemilihan resmi dijalankan di laptop ([`BLUEPRINT.md` §4](BLUEPRINT.md#4-pemilihan-5-aset)).

## 5. Library dan referensi

- Dependency runtime tidak bertambah: tetap tanpa numpy, pandas, feedparser, dan framework trading.
- Desain engine dipelajari dari freqtrade (GPL-3.0), nautilus_trader (LGPL-3.0), backtesting.py (AGPL-3.0), vectorbt
  (Apache-2.0 + Commons Clause), jesse (MIT), dan hummingbot (Apache-2.0). Kode berlisensi GPL, AGPL, LGPL, atau
  Commons Clause tidak disalin.
- Acuan test metrik:
  - nilai acuan dari empyrical-reloaded 0.7.3 (Apache-2.0), dihitung sekali di venv terpisah dan disimpan
    sebagai JSON (`backend/tests/unit/data/metrics_reference.json`);
  - TA-Lib bukan dependency test. Seperti acuan indikator yang sudah ada, TA-Lib 0.8.4 hanya dipakai di venv
    terpisah untuk membuat file acuan JSON.
  - quantstats dan ffn hanya dipelajari, karena dependency-nya berat.
  - Semua library itu memakai 252 hari per tahun; kripto memakai 365.
- Acuan analisis teknikal: TA-Lib 0.8.4 untuk indikator dan pola `CDLDOJI`, `CDLHAMMER`, `CDLSHOOTINGSTAR`,
  `CDLENGULFING`, `CDLMORNINGSTAR`, dan `CDLEVENINGSTAR`. TA-Lib tidak punya Pin Bar, jadi definisinya dibuat sendiri.
  pandas-ta (repo GitHub hilang) dan `ta` (rilis terakhir 2023) ditolak.

## 6. Cacat terbuka yang menyentuh uji ini

| Cacat | Dampak | Penanganan |
|---|---|---|
| Candle 4h yang dilewati membuang fill tertunda (`signal_runner`) | transaksi sinyal v1 hilang | diperbaiki bila akun pembanding `signal_v1` dipakai |
| CHECK `exit_reason` menolak `period_end` | hasil backtest sinyal gagal disimpan | diperbaiki |
| `signals-report` menggabungkan transaksi 5 aset seolah berurutan | angka laporan sinyal salah | diperbaiki |
| Error `signal_runner` hanya di log; `news` tidak dipantau | gangguan tidak terlihat | heartbeat dan alert |
| `ta_signals` tidak masuk dump harian | data pola hanya di dump mingguan | tabel paper trading dibuat sebagai tabel biasa |
| R1–R4, R7, R8, R11, R14 (alert pasar) | alert ganda atau salah konfirmasi | dinilai di hari 8–14; diperbaiki sebelum alert penting dikirim penuh |
| 5 temuan kecil review M2/M3 | tidak menyentuh paper trading | tetap di backlog |

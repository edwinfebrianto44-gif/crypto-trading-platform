# Sinyal BELI/JUAL berbasis aturan

**Status (10 Des 2026):** aturan v1 berjalan sebagai paper trading. Semua keputusannya dicatat, tetapi tidak
ada pesan BELI/JUAL yang dikirim. Uji 12 bulan menunjukkan aturan ini **merugi jauh lebih besar daripada
membeli lalu menahan**, dan tidak satu pun dari 36 uji lolos aturan klaim. Karena itu aturan v1 tidak boleh
dikirim sebagai saran, apa pun hasil paper trading 14 hari.

**Tambahan (17 Des 2026; di-commit dan di-push `611a432`, belum di-deploy ke laptop):** mesin TA M5 (20 pola candlestick dengan 9 cek konteks,
shadow) dan riset M6 (backfill dengan checksum, event study, walk-forward, outcome live). Reproduksi uji Phase 2
cocok persis. Lihat [Mesin TA M5](#mesin-ta-m5-shadow) dan [Riset dan validasi](#riset-dan-validasi-m6).

Latar belakang: service berita sebelumnya meminta Gemini memilih BELI/JUAL/HOLD dari instruksi teks. Pada
10 Des 2026 pengguna memilih memindahkan keputusan itu ke kode dengan batas angka yang jelas. Setiap sinyal
dicatat per aset, diuji ke data 12 bulan dengan biaya Ajaib, lalu dijalankan sebagai paper trading 14 hari
sebelum dikirim sebagai notifikasi. Gemini tetap dipakai, tetapi hanya untuk meringkas berita.

## Aturan v1

Nama `rule.trend_rsi_sr`, versi 1, parameter hash `99b0fa92ddfb`. Kode: [`app/ta/rules.py`](../backend/app/ta/rules.py).

Data yang dipakai adalah candle 4 jam Binance (pasangan USDT) yang sudah tutup. Keputusan diambil saat candle
tutup, lalu dijalankan (virtual) di harga open candle berikutnya.

| Input | Definisi |
|---|---|
| RSI14 | RSI Wilder 14 candle, konvensi TA-Lib |
| Tren naik | EMA20 > EMA50 |
| Support 7 hari (S) | low terendah dari 42 candle sebelum candle yang dinilai |
| Resistance 7 hari (R) | high tertinggi dari 42 candle sebelum candle yang dinilai |

| Keputusan | Syarat |
|---|---|
| JUAL | RSI > 32, dan salah satu: RSI ≥ 68; close paling jauh 2% di bawah R (0,98 × R ≤ close ≤ R); close di bawah S |
| BELI | RSI < 65, dan salah satu: tren naik; close paling jauh 2% di atas S (S ≤ close ≤ 1,02 × S) |
| HOLD | selain dua di atas |

- Bila syarat BELI dan JUAL terpenuhi bersamaan, JUAL yang dipakai.
- RSI ≤ 32 tidak pernah menghasilkan JUAL (anti panic sell). RSI ≥ 65 tidak pernah menghasilkan BELI.
- Nilai indikator baru dipakai setelah minimal 150 candle. Mode live memakai 500 candle terakhir.

Asal angka:

- RSI 65, 68, 32, tren EMA20/EMA50, dan jendela 7 hari berasal dari instruksi lama untuk Gemini.
- Instruksi lama tidak memberi angka untuk "dekat" dan "breakdown jelas". Keduanya ditetapkan 2% dan "close di
  bawah support" **sebelum** uji dijalankan.
- Tidak ada angka yang disetel setelah melihat hasil.

## Biaya (asumsi)

| Komponen | Nilai |
|---|---|
| Fee | 0,30% per sisi (asumsi, fee Ajaib sebenarnya belum diketahui) |
| Slippage | 0,10% per sisi (asumsi) |
| Pajak jual | PPh 22 final 0,21% (PMK 50/2025) |

Beli lalu jual di harga yang sama rugi 1,01%. Rumus ada di [`app/ta/paper.py`](../backend/app/ta/paper.py).

## Uji 12 bulan

Perintah, dijalankan 10 Des 2026 di PC dev pada candle yang sama dengan yang dipakai service:

```bash
docker compose run --rm --no-deps analysis python -m app.cli signals-backtest --save --detail
```

| Hal | Nilai |
|---|---|
| Periode | 1 Des 2025 – 1 Des 2026 (UTC), 2.190 candle 4 jam per aset, ditambah 600 candle warm-up |
| Aset | BTC, ETH, SOL, BNB, XRP (Binance USDT) |
| In-sample / out-of-sample | Des 2025 – Jul 2026 / Agu – Nov 2026 |
| Kelengkapan data | tanpa celah |
| `dataset_hash` | `56011b018dcdafa2a6e105b04849148e25b1da18291c15c71f418b6ca80eac77` |
| Hasil tersimpan | 126 baris di `signal_stats`, `run_id` `c4c74d66-8a10-44dd-a6da-3b5c2a96e4e0` |

Data dan versi kode yang sama menghasilkan angka yang sama persis (diuji). Di laptop, perintah yang sama
menghasilkan `dataset_hash` yang sama bila candle-nya identik.

### Bila setiap BELI dan JUAL diikuti

Simulasinya long only dengan satu posisi per aset. Order diisi di harga open candle berikutnya dan semua
biaya di atas sudah dihitung.

| Aset | Transaksi | Untung setelah biaya | Rata-rata per transaksi | Total 12 bulan | Beli lalu tahan | Penurunan terdalam |
|---|---:|---:|---:|---:|---:|---:|
| BTC | 82 | 39% | −1,28% | −67,5% | −34,7% | −69,2% |
| ETH | 75 | 52% | −1,22% | −65,7% | −44,9% | −70,0% |
| SOL | 71 | 42% | −1,61% | −73,7% | −46,2% | −79,4% |
| BNB | 91 | 35% | −1,43% | −76,0% | −37,3% | −77,9% |
| XRP | 52 | 35% | −2,74% | −79,9% | −56,7% | −82,3% |
| **Rata-rata** | 371 total | 41% (Wilson 36–46%) | −1,57% | **−72,6%** | **−43,9%** | |

- Hasilnya konsisten di kedua periode. In-sample: −59,6% lawan −40,0% bila ditahan. Out-of-sample: −32,9%
  lawan −7,5%. Aturan ini kalah dari "beli lalu tahan" di kelima aset.
- Penyebab utamanya bolak-balik transaksi: sekitar 74 transaksi per aset per tahun, masing-masing menanggung
  biaya ±1%.
  - 68% penjualan dipicu "dekat resistance" (253 dari 371). Setelah jual, beli lagi rata-rata sekitar 1 hari
    kemudian; posisi terbuka 78% dari waktu.
  - Posisi dipegang rata-rata 3,8 hari (median 11 candle, kira-kira 1,8 hari).
  - Rata-rata per transaksi −0,57% sebelum biaya dan −1,57% setelah biaya. 69% transaksi untung sebelum biaya,
    tetapi hanya 41% setelah biaya.
- Tanpa biaya sama sekali pun hasilnya hanya setara dengan menahan. Rata-ratanya −40,8% lawan −43,9%: lebih
  baik di BTC dan ETH, lebih buruk di BNB dan XRP.

### Apa yang terjadi setelah sinyal (event study)

Yang dihitung hanya candle pertama dari setiap deretan BELI atau JUAL, tanpa tumpang tindih.

- BELI diukur dengan return setelah biaya.
- JUAL diukur dengan penurunan harga yang terhindari. Untuk JUAL tidak dikenakan biaya, karena biaya jual juga
  dibayar bila aset dijual nanti.
- Pembanding (base) adalah horizon yang sama, diukur dari setiap candle.

Hasil out-of-sample untuk kelima aset digabung:

| Sinyal | Horizon | n | Hit rate (Wilson 95%) | Pembanding | Rata-rata | Pembanding | q (BH) |
|---|---|---:|---|---:|---:|---:|---:|
| BELI | 1 hari | 169 | 31% (25–39%) | 27% | −1,20% | −1,03% | 0,59 |
| BELI | 3 hari | 105 | 36% (28–46%) | 31% | −0,81% | −1,07% | 0,67 |
| BELI | 7 hari | 62 | 40% (29–53%) | 32% | −0,84% | −1,10% | 0,59 |
| JUAL | 1 hari | 107 | 50% (40–59%) | 51% | −0,05% | +0,02% | 0,89 |
| JUAL | 3 hari | 76 | 61% (49–71%) | 57% | −0,51% | +0,06% | 0,82 |
| JUAL | 7 hari | 47 | 55% (41–69%) | 60% | −0,49% | +0,10% | 0,96 |

**Aturan klaim** ([`AGENT_DESIGN.md` §8](upgrade/AGENT_DESIGN.md#8-research-validation-agent)): n
out-of-sample ≥ 100, lolos koreksi Benjamini–Hochberg q ≤ 0,05, biaya dihitung, dan lebih baik dari pembanding
di in-sample maupun out-of-sample.

- Hasilnya: **0 dari 36 uji lolos** (2 sinyal × 3 horizon × 5 aset dan gabungan).
- Grade bukti: 0 A, 0 B, 11 C, 25 D.
- Nilai q terkecil out-of-sample adalah 0,59, jauh dari 0,05.
- Tabel lengkap per aset ada di output `--detail` dan di `signal_stats`.

### Kesimpulan

- Aturan v1 tidak punya keunggulan yang terukur, dan mengikutinya setahun penuh akan menghabiskan sekitar tiga
  perempat modal per aset.
- Pesan HOLD terus yang diterima pengguna justru jauh lebih aman daripada mengikuti BELI/JUAL versi ini.
- Paper trading 14 hari hanya menghasilkan sekitar 14 transaksi untuk lima aset. Jumlah itu terlalu sedikit
  untuk membalik hasil 12 bulan. Gunanya untuk memastikan pencatatan live sama dengan simulasi, bukan untuk
  membuktikan aturannya.

## Paper trading

Service `analysis` menjalankan loop `signal_runner` setiap 60 detik ([`app/ta/live.py`](../backend/app/ta/live.py)).

- Setiap candle 4 jam yang tutup diproses sekali per aset, berurutan, dalam satu transaksi database:
  1. keputusan candle sebelumnya dijalankan di harga open candle ini;
  2. aturan dinilai di close candle ini.
- Paper trading mulai dari candle terbaru saat versi ini pertama kali jalan. Tidak ada pengulangan sejarah.
- Setelah service mati, candle yang terlewat diproses berurutan.
- Candle yang belum ada di database ditunggu. Bila tetap hilang lebih dari 6 jam, candle itu dilewati.
- Test integrasi memastikan transaksi live sama persis dengan simulasi batch pada candle yang sama.
- Pengaturan di `.env`: `SIGNAL_ENABLED` (default `true`), `SIGNAL_INTERVAL_S` (60), `SIGNAL_HISTORY_CANDLES` (500).

Tabel ([migrasi `0008`](../backend/alembic/versions/20261210_0008_signals.py)):

| Tabel | Isi |
|---|---|
| `ta_signals` | Satu baris per aset per candle 4 jam. `direction`: `bullish` = BELI, `bearish` = JUAL, `neutral` = HOLD. `context` memuat semua input dan syarat. `shadow = true`. Hypertable, retensi 365 hari |
| `paper_trades` | Posisi virtual: entry/exit (waktu sinyal, waktu fill, harga), return kotor dan bersih, MAE/MFE, jumlah candle. Tidak pernah memanggil API order |
| `signal_stats` | Hasil uji historis per tes: n, hit rate, Wilson, rata-rata, pembanding, p, q, aturan klaim, `dataset_hash`, `run_id` |

Cek hasilnya kapan saja:

```bash
docker compose run --rm --no-deps analysis python -m app.cli signals-report            # 14 hari terakhir
docker compose run --rm --no-deps analysis python -m app.cli signals-report --days 30
```

Output perintah ini:

- keputusan terakhir per aset;
- setiap awal BELI/JUAL;
- paper trade terbuka dan tertutup, dengan return setelah biaya;
- perbandingan dengan uji 12 bulan yang tersimpan, misalnya perkiraan jumlah transaksi per 14 hari.

## Syarat sebelum sinyal boleh dikirim

1. Lolos aturan klaim di uji historis, dengan biaya Ajaib.
2. Paper trading berjalan minimal 14 hari tanpa selisih dengan simulasi.
3. Pengguna melihat jumlah dan contoh pesan, lalu menyetujui.

Aturan v1 gagal di syarat 1, jadi jalur pengiriman Telegram untuk sinyal belum dibuat.

Aturan baru mendapat versi baru (`detector_version` 2 dan seterusnya) dan diuji ulang dengan cara yang sama.
Setiap variasi yang dicoba ikut dihitung dalam koreksi uji berganda. Memilih angka terbaik dari banyak
percobaan tanpa koreksi akan menghasilkan temuan palsu ([riset Phase 2 §5.3](upgrade/GITHUB_RESEARCH_REPORT.md#53-jebakan-dengan-angka)).

## Mesin TA M5 (shadow)

Kode di-commit dan di-push 17 Des 2026 (`611a432`), belum di-deploy ke laptop. Mati selama uji paper trading
(`TA_ENABLED=false`); rencananya dinyalakan setelah
hari ke-14 uji (paling cepat 2 Jan 2027). Mesin ini tidak mengirim pesan. Pemakainya: agen risiko (support dan
resistance), scanner peluang M8, laporan C, dan riset M6. Cara kerja runner:
[`ARCHITECTURE.md`](ARCHITECTURE.md#mesin-ta-m5-service-analysis).

Setiap candle 5m, 15m, 1h, dan 4h yang tutup dari pasar Binance USDT yang dipantau menghasilkan baris `ta_signals`
untuk setiap pola yang muncul (`name = pattern.<id>`, detektor `ta20` versi 1, `shadow = true`). Regime dicatat
per close 1h, 4h, dan 1d (`name = regime.<state>`).

### 20 pola

| Pola | Arah | Jenis | Definisi |
|---|---|---|---|
| `doji` | netral | netral | TA-Lib CDLDOJI |
| `spinning_top` | netral | netral | CDLSPINNINGTOP |
| `hammer` / `hanging_man` | bullish / bearish | reversal | CDLHAMMER / CDLHANGINGMAN |
| `inverted_hammer` / `shooting_star` | bullish / bearish | reversal | CDLINVERTEDHAMMER / CDLSHOOTINGSTAR |
| `bullish_engulfing` / `bearish_engulfing` | bullish / bearish | reversal | CDLENGULFING, nilai ±80 ikut dihitung |
| `piercing_line` / `dark_cloud_cover` | bullish / bearish | reversal | CDLPIERCING / CDLDARKCLOUDCOVER (penetrasi 0,5) |
| `morning_star` / `evening_star` | bullish / bearish | reversal | CDLMORNINGSTAR / CDLEVENINGSTAR (penetrasi 0,3) |
| `three_white_soldiers` / `three_black_crows` | bullish / bearish | reversal | CDL3WHITESOLDIERS / CDL3BLACKCROWS |
| `rising_three_methods` / `falling_three_methods` | bullish / bearish | continuation | CDLRISEFALL3METHODS |
| `inside_bar` | netral | netral | sendiri: high < high sebelumnya dan low > low sebelumnya |
| `outside_bar` | netral | netral | sendiri: high > high sebelumnya dan low < low sebelumnya |
| `tweezer_bottom` | bullish | reversal | sendiri: candle turun lalu candle naik, selisih low ≤ 0,05 × rata-rata range 5 candle sebelumnya |
| `tweezer_top` | bearish | reversal | sendiri: candle naik lalu candle turun, selisih high ≤ 0,05 × rata-rata range 5 candle sebelumnya |

16 bentuk dari 14 fungsi TA-Lib sama persis dengan TA-Lib 0.8.4 pada 14.904 candle: 0 beda
([`VALIDATION_REPORT.md`](upgrade/VALIDATION_REPORT.md#2-tabel-validasi)). Kodenya Python murni, tanpa numpy. Enam
pola lama di `app/ta/patterns.py` (modul yang dibekukan untuk paper trading) dipanggil apa adanya.

### 9 cek konteks

Contoh untuk pola bullish; untuk pola bearish dicerminkan. ATR = ATR14 timeframe pola. Hasil tiap cek: lolos,
gagal, atau kosong (tidak berlaku, atau datanya belum ada).

| # | Cek | Lolos bila |
|---|---|---|
| 1 | `near_sr` | low berjarak ≤ 0,5 × ATR dari support (bearish: high dari resistance) |
| 2 | `prior_trend` | tren sebelumnya cocok: reversal bullish butuh tren turun, continuation butuh tren searah. Tren = (EMA20[t−1] − EMA20[t−6]) / ATR14[t−1]: turun bila ≤ −0,5, naik bila ≥ +0,5 |
| 3 | `volume` | volume ≥ 1,5 × median 20 candle sebelumnya |
| 4 | `rsi` | RSI14 ≤ 40, atau RSI naik dengan RSI sebelumnya < 35 (bearish: ≥ 60, atau turun dari > 65) |
| 5 | `macd` | histogram MACD naik |
| 6 | `ema` | reversal: close ≤ EMA50 + 0,5 × ATR; continuation: EMA20 > EMA50 |
| 7 | `size` | body ≥ 0,5 × ATR untuk engulfing, piercing, dark cloud, dan star; kosong untuk pola lain |
| 8 | `mtf` | candle timeframe di atas yang pertama tutup setelah pola (5m → 15m, 15m → 1h, 1h → 4h, 4h → 1d) tidak berlawanan arah. Saat baris ditulis nilainya kosong ("belum close"); pemakai baris menilainya setelah candle itu tutup |
| 9 | `regime` | persentil ATR% (1h) 90 hari < 95 |

- `checks_passed` = jumlah cek yang lolos, `checks_known` = jumlah cek yang terisi. Pola netral hanya dicatat sebagai
  konteks.
- Warm-up: RSI, MACD, ATR, dan ADX dianggap stabil setelah 150 candle, EMA200 setelah 500. Sebelum itu
  `warmup.stable = false`, dan baris itu tidak boleh memicu apa pun.
- Baris tidak pernah diubah setelah ditulis.

### Support, resistance, dan regime

- Level berasal dari fractal 5 candle yang sudah terkonfirmasi di 15m, 1h, dan 4h. Titik yang berjarak kurang dari
  0,25 × ATR14(1h) digabung. Kekuatan level = Σ 0,5^(umur hari / 30), jadi half-life 30 hari. Pivot klasik dari
  candle harian UTC sebelumnya ikut dihitung (P, R1, S1, R2, S2). Agen risiko hanya memakai level dengan ≥ 2 sentuhan.
- Regime per close 1h, 4h, dan 1d: ADX14 ≥ 25 dan EMA20 > EMA50 → `trend_up`; ADX ≥ 25 dan EMA20 < EMA50 →
  `trend_down`; ADX < 20 → `range`; selain itu `transition`. Ditandai `volatile` bila persentil ATR% 90 hari ≥ 90.
- ADX, +DI, dan −DI sama bit demi bit dengan TA-Lib pada 5 dataset.

### Menjalankan

```bash
docker compose run --rm --no-deps analysis python -m app.cli ta-scan --days 1      # hanya membaca
docker compose run --rm --no-deps analysis python -m app.cli ta-bench --passes 5
```

`ta-scan --store` menyimpan baris baru (`ON CONFLICT DO NOTHING`). `ta-bench` mengukur satu putaran batas 4 jam
untuk semua market yang dipantau. Di PC dev hasilnya 0,64 detik tanpa cache dan 0,28 detik dengan cache untuk
5 market × 4 timeframe; targetnya di bawah 5 detik. Laptop belum diukur.

## Riset dan validasi (M6)

Kode di-commit dan di-push 17 Des 2026 (`611a432`), belum di-deploy ke laptop. Semua perintah dijalankan dengan
`docker compose run --rm --no-deps analysis python -m app.cli research …`.

| Perintah | Isi |
|---|---|
| `research backfill [--symbols BTCUSDT,ETHUSDT] [--timeframes 15m,1h] [--start] [--end] [--store]` | Mengunduh candle bulanan data.binance.vision ke cache dan memeriksa SHA-256 setiap file dengan `.CHECKSUM`-nya. File yang gagal diperiksa ditolak dan tidak dipakai. `--store` juga menulis candle `bulk` ke `candles`, tetapi ditolak selama run paper trading berstatus `frozen` atau `running` |
| `research event-study [...] [--split] [--overlap]` | Event study per pola, timeframe, horizon, aset, dan gabungan `ALL`. Hasil ke `signal_stats` dengan `run_id`, lalu laporan dicetak |
| `research walk-forward [...] [--overlap]` | Train 3 bulan, test 1 bulan, bergulir. Varian dipilih dari data train saja. Hasil berlabel `split = walk_forward` dengan nomor `fold` |
| `research report --run-id UUID` | Ringkasan markdown satu run. Hit rate dan rata-rata hanya ditulis untuk baris yang lolos aturan klaim, selain itu "belum cukup bukti" |
| `research repro-phase2` | Mengulang uji Phase 2 (di bawah); keluar 0 bila semua angka sama |
| `research outcomes` | Satu putaran pengisi `signal_outcomes` |
| `research weekly` | backfill ke cache, event study, walk-forward, outcomes |

Default: BTC, ETH, SOL, BNB, XRP (USDT); timeframe 15m, 1h, 4h; 12 bulan penuh terakhir, dengan 4 bulan terakhir
sebagai out-of-sample (`RESEARCH_OOS_MONTHS`).

Metode:

- Sinyal dihitung ulang offline dengan detektor `ta20`, hanya baris yang stabil dan berarah. Varian dengan syarat
  konteks (misalnya `+ctx>=5`) belum dibuat.
- Entry di open candle berikutnya, exit di close setelah horizon. Horizon: 5m {6, 12}, 15m {4, 16}, 1h {4, 24},
  4h {6, 18} candle. Biaya `ajaib_assumed_v1`. Hit = return bersih > 0.
- Event tidak tumpang tindih secara default; `--overlap` menghitung semua event.
- Pembanding: semua candle yang memenuhi syarat di split dan cakupan yang sama. Nilai p binomial terhadap hit rate
  pembanding, lalu Benjamini–Hochberg atas semua uji dalam satu run.
- Aturan klaim sama dengan di atas. Grade: A (lolos, rata-rata bersih > 0, batas bawah Wilson > pembanding + 2 pp),
  B (lolos, rata-rata bersih > 0), C (n out-of-sample ≥ 30), D (selain itu). Di scanner M8, A atau B turun menjadi C
  bila outcome live merugi (rata-rata bersih < 0 dengan n ≥ 100).
- Dataset dan versi kode yang sama menghasilkan baris `signal_stats` yang identik (diuji). `dataset_hash` adalah
  SHA-256 dari daftar file dan checksum-nya, ditambah versi kode.

Outcome live (loop `signal_outcomes` di `analysis`, `RESEARCH_OUTCOMES_ENABLED`, tiap 300 detik, mati selama uji
paper trading): untuk baris `ta20` yang stabil dan berarah dari 30 hari terakhir, setelah horizonnya lewat, hasilnya
dihitung dari candle tersimpan dan ditulis sekali ke `signal_outcomes`.

Jadwal mingguan: `bash infrastructure/scripts/schedule-research.sh` memasang cron Minggu 02:00 WIB yang menjalankan
`research-weekly.sh` (`research weekly` dengan prioritas CPU terendah). Belum dipasang; butuh izin pengguna.
`--dry-run` mencetak baris cron tanpa mengubah apa pun.

### Reproduksi uji Phase 2

`research repro-phase2` mengulang harness `es_validation` Phase 2 dengan kode produksi: BTCUSDT 15m, Des 2025 –
Nov 2026 (35.040 candle, tanpa celah), engulfing versi harness (bukan versi TA-Lib) dengan RSI14 < 35, entry di open
candle berikutnya, exit di close 4 candle kemudian, fee 0,10% dan slippage 0,05% per sisi tanpa pajak, event boleh
tumpang tindih. Biaya ini lebih rendah dari asumsi Ajaib.

Dijalankan 17 Des 2026 di PC dev dari 12 file cache yang checksum-nya cocok. Hasilnya **sama persis** dengan Phase 2:

| Split | n | Hit | Hit rate | Wilson 95% | Rata-rata bersih |
|---|---:|---:|---:|---|---:|
| Semua (12 bulan) | 126 | 24 | 19,05% | 13,1–26,8% | −0,337% |
| In-sample (sinyal sebelum 1 Agu 2026) | 87 | 15 | 17,24% | 10,7–26,5% | −0,379% |
| Out-of-sample | 39 | 9 | 23,08% | 12,6–38,3% | −0,242% |
| Pembanding (setiap candle setelah warm-up) | 34.836 | 5.698 | 16,36% | 16,0–16,7% | −0,304% |

- Sinyal per bulan sama dengan Phase 2 (6, 13, 13, 13, 7, 13, 11, 11, 7, 9, 11, 12). Median bersih dan profit factor
  juga sama (−0,311% dan 0,134).
- `dataset_hash` `8ec5d38f0a64e882fabb4f8763f85d2a0c91a976254b22082802be3ab466fcc5`.
- Unit test mengulang hal yang sama tanpa jaringan pada file November 2026 yang direkam (11 sinyal, 4 hit).
- Kriteria M6 "hasil sama dengan harness `es_validation` (n = 126, hit rate 19,0%)" terpenuhi. Pola ini tetap rugi
  setelah biaya dan tidak lolos aturan klaim (n out-of-sample 39).

## Pesan berita setelah perubahan ini

Sejak uji paper trading pesan ini mati secara default (`NEWS_DIGEST_ENABLED=false`,
[`ARCHITECTURE.md`](ARCHITECTURE.md#pesan-berita-service-news)). Isi di bawah berlaku bila dinyalakan lagi.

- Judulnya sekarang "PANTAUAN KRIPTO", tanpa "(AJAIB)". Harga di pesan adalah harga Binance dalam USDT, bukan
  harga Ajaib.
- Angka pasar dihitung kode dari candle yang tersimpan, dan jam datanya ditulis:
  - harga = penutupan candle 1 jam terakhir;
  - perubahan 24 jam = 24 candle 1 jam penuh;
  - RSI dan tren dari candle 4 jam yang terakhir tutup.
- Sebelumnya "24j" ternyata perubahan candle harian kemarin. Contoh 10 Des 06:12 WIB: BTC tertulis −0,21%,
  padahal perubahan 24 jam sebenarnya +5,89%.
- Gemini hanya meringkas judul berita: maksimal 3 poin, dengan sumbernya, tanpa saran beli/jual/tahan. Baris
  yang memuat BELI, JUAL, atau HOLD dibuang.
- Setiap pesan berita memuat catatan bahwa sinyal masih diuji dan pesan itu bukan rekomendasi.
- Tanpa `GEMINI_API_KEY`, pesan memuat judul berita tanpa ringkasan. `docker compose` tidak lagi gagal bila
  kunci itu kosong.

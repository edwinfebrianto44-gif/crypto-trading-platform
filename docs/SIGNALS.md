# Sinyal BELI/JUAL berbasis aturan

**Status (10 Des 2026):** aturan v1 berjalan sebagai paper trading. Semua keputusannya dicatat, tetapi tidak
ada pesan BELI/JUAL yang dikirim. Uji 12 bulan menunjukkan aturan ini **merugi jauh lebih besar daripada
membeli lalu menahan**, dan tidak satu pun dari 36 uji lolos aturan klaim. Karena itu aturan v1 tidak boleh
dikirim sebagai saran, apa pun hasil paper trading 14 hari.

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

# Verifikasi sebelum commit: paper trading 30 hari

Tanggal: 14 Desember 2026, PC dev (Windows dengan WSL2 Ubuntu 24.04). Laptop produksi belum menjalankan versi ini.
Semua transaksi di dokumen ini adalah simulasi dengan uang virtual.

## 1. Pemeriksaan statis dan test

| Pemeriksaan | Hasil |
|---|---|
| `ruff format`, `ruff check` | bersih |
| `mypy` strict | bersih, 124 file |
| Unit test lokal (`pytest`) | 922 lulus, 18 dilewati (butuh Redis, jalan di container suite) |
| Container suite (`compose.test.yaml`: unit dan integrasi dengan TimescaleDB dan Redis sungguhan) | 1.044 lulus, 0 gagal |

Integrasi yang menyangkut paper trading: engine (start, keputusan, fill, catch-up, penutupan), service (jadwal pesan,
jam tenang, pesan sekali per kejadian), pemeriksaan ulang (akuntansi, keputusan, look-ahead, data, cakupan, termasuk
data yang sengaja diubah), laporan harian, mingguan, `/paper`, laporan akhir, backtest, dan candle USDT/IDR.

## 2. Indikator, pola, dan metrik

- SMA, MACD, Bollinger, dan ATR berselisih relatif paling besar 3,5e-12 dari TA-Lib 0.8.4.
- Doji, Hammer, Shooting Star, Engulfing, Morning Star, dan Evening Star identik dengan TA-Lib pada 3.000 candle sintetis
  dan 7.224 candle Binance. Pin Bar tidak ada di TA-Lib, jadi diuji dengan candle buatan.
- Sharpe, max drawdown, dan interval bootstrap Sharpe dibandingkan dengan empyrical-reloaded 0.7.3 pada deret return
  sintetis.
- TA-Lib dan empyrical-reloaded hanya dipakai di venv terpisah untuk membuat data acuan di `backend/tests/unit/data/`.
  Keduanya bukan dependensi runtime.

## 3. Backtest dengan kode final

| Run | `code_sha256` | Hasil |
|---|---|---|
| Pertama, 14 Des 15:12 WIB | `90ec60ca…` | angka di [`PREREGISTRATION.md` §3](../PREREGISTRATION.md#3-yang-sudah-dilihat-sebelum-pembekuan) |
| Ulang, 14 Des 16:05 WIB | `d5fac447…` (sama dengan uji forward) | semua angka sama persis; hanya baris hash yang berbeda |

Di antara kedua run hanya `engine.py` yang berubah: keputusan menunggu fill yang masih tertunda, bukan dilewati.
Backtest tidak memakai jalur itu. `dataset_hash`: IDR `c2a43aa2…`, USDT `01d5c75c…`. Laporan lengkap:
[`backtest-2025-12-01-2026-12-01-idr.md`](backtest-2025-12-01-2026-12-01-idr.md) dan
[`backtest-2025-12-01-2026-12-01-usdt.md`](backtest-2025-12-01-2026-12-01-usdt.md).

## 4. Uji end-to-end dengan Telegram tiruan dan data Binance asli

Waktu: 14 Des 2026 15:24–15:38 WIB. Stack terpisah (project compose `ctp-e2e`): ingestor dengan data publik Binance,
`paper`, `notifier`, `bot`, dan server Telegram tiruan. Run uji berdurasi 1 hari dengan T0 = 14 Des 11:00 WIB, dibuat
pukul 15:35 WIB, jadi engine harus mengejar 4,5 jam.

| Yang diperiksa | Hasil |
|---|---|
| Nilai per jam | 40 baris (8 akun × 5 jam) dalam 15 detik setelah service jalan |
| Pembelian awal | 15 fill pada menit 15:36 WIB: `utama` 5, `bh_ew5` 5, benchmark satu aset 5. Contoh BTC: 46.997,43 USDT × 18.450 = Rp867.102.584 |
| Keputusan 15:00 WIB | 5 aset `hold`, ditandai terlambat 37 menit 32 detik; alasan "hampir" tercatat, misalnya BTC dan BNB "X1 3/4, belum: histogram MACD 4h negatif" |
| Telegram | pesan "PAPER TRADING DIMULAI" dengan 5 pembelian dan hash beku, laporan harian, dan menu bot dengan `/paper` terkirim |
| `/paper` | dijawab dalam 1,02 detik |
| Pemeriksaan harian saat start | ok |
| `paper-check` sesudahnya | satu masalah: `coverage_low:0.00<95.0` |

`coverage_low` berasal dari cara uji ini dibuat: satu-satunya keputusan terjadwal diproses 37 menit setelah waktunya,
sedangkan batas tepat waktu 15 menit. Pada run sungguhan service sudah berjalan sebelum T0.

Temuan dari E2E:

1. `/paper` dan laporan harian menampilkan nilai per jam terakhir. Pada hari 1 antara 07:01 dan 08:00 WIB semua kantong
   masih tampil "kas", padahal pembelian awal sudah terjadi. Diperbaiki: pesan sekarang menyebut transaksi yang terjadi
   sesudah nilai per jam itu ("Belum termasuk di atas ..."). Unit test ditambah.
2. Notifier gagal mengirim salinan backup (`TypeError: 'bool' object is not subscriptable`) karena server tiruan menjawab
   `sendDocument` dengan `true`. Telegram asli mengembalikan objek Message, dan unit test
   `test_send_document_uploads_multipart_with_caption` memakai bentuk itu. Server tiruan sudah diperbaiki.
3. Satu query di skrip E2E butuh tanda kurung, karena di PostgreSQL `-` mengikat lebih kuat daripada `->`. Hanya skrip
   uji.
4. Indodax dan OKX tidak terjangkau dari jaringan PC dev (`CERTIFICATE_VERIFY_FAILED`), jadi harga IDX pembanding di fill
   E2E kosong. CoinGecko juga tidak terjangkau, jadi `paper-select` harus dijalankan di laptop.

## 5. Perubahan lain sebelum commit

- Digest berita tiap 15 menit mati secara default (keputusan 7, `NEWS_DIGEST_ENABLED=false`). Unit test: service diam
  sampai diminta berhenti, tanpa loop yang diawasi, sehingga heartbeat dan healthcheck tetap jalan; `true` menyalakannya
  lagi.
- `paper-backtest` menulis progres ke stderr, jadi `paper-backtest > file.md` hanya berisi laporan.
- Masalah `state_mismatch` dari pemeriksaan ulang sekarang menyebut field yang berbeda.

## 6. Hash

| Hal | Nilai |
|---|---|
| `config_sha256` (BTC, ETH, SOL, BNB, XRP; 30 hari) | `1d043aa786edc6c71d6a8a60eaba28ffce83ae149ad70145a5a4aa2d30a0edf1` |
| `code_sha256` (11 modul beku) | `d5fac44737df579b96b02206afe49a1dffad34788e6add8bb5e5d7736caf3834` |

Hash kode sama di Windows dan di container Linux.

## 7. Belum diuji

- Deploy dan uji asap di laptop produksi.
- `paper-select` dengan CoinGecko sungguhan.
- Pesan paper trading lewat bot Telegram sungguhan; E2E memakai server tiruan.

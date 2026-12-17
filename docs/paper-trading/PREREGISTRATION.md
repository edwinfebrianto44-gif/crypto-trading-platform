# Pra-registrasi uji paper trading 30 hari

Tanggal: 14 Desember 2026 · Berlaku untuk: run forward pertama · Status: hash terisi; menunggu commit, deploy, dan
`paper-freeze`

Dokumen ini mencatat apa yang ditetapkan sebelum T0, sebelum data uji forward ada. Nilai resmi adalah yang dicetak
`paper-freeze` dan disimpan di `paper_runs` (`config`, `config_sha256`, `code_sha256`). Bila berbeda dari dokumen ini,
yang tersimpan berlaku, dan perbedaannya ditulis di laporan akhir.

Rancangan lengkap: [`BLUEPRINT.md`](BLUEPRINT.md). Semua transaksi adalah simulasi dengan uang virtual.

## 1. Konfigurasi

Nilai berikut diambil dari `RunConfig` di `backend/app/paper/config.py`.

| Hal | Nilai |
|---|---|
| Modal | Rp500.000; `utama` dan `bh_ew5` Rp100.000 per aset |
| Durasi | 30 hari kalender dari T0; T0 pada tutup candle 4 jam (rencana Sabtu 19 Des 2026 07:00 WIB) |
| Aset | 5 aset hasil `paper-select` 24 jam sebelum T0 (prosedur BLUEPRINT §4); uji kering di PC dev: BTC, ETH, SOL, BNB, XRP lolos ambang likuiditas |
| Harga simulasi | open 1m Binance `<ASET>USDT` × open 1m Binance `USDTIDR` pada menit yang sama |
| Fill | open menit pertama setelah keputusan diproses; dibatalkan bila harga tidak ada dalam 60 menit |
| Biaya | `ajaib_assumed_v1`: fee 0,30% dan slippage 0,10% per sisi, PPh 0,21% saat jual |
| Jadwal keputusan | setiap tutup candle 4 jam (07:00, 11:00, 15:00, 19:00, 23:00, 03:00 WIB) untuk akun `utama` |
| Keputusan terlambat | diproses lebih dari 15 menit setelah waktunya; fill di harga saat diproses |
| Menunggu data | sampai 60 menit untuk candle 4h dan 1d; sesudah itu `skip` (data_missing) |
| Nilai akun | tiap jam: nilai pasar dan nilai likuidasi |

Strategi `risk_overlay_v1`:

| Parameter | Nilai |
|---|---|
| EMA cepat / lambat | 20 / 50 |
| ATR | 14 (Wilder) |
| MACD | 12 / 26 / 9 |
| Fractal swing | 2 candle kiri, 2 kanan |
| Stop X2 | 3,0 × ATR14 4h dari close 4h tertinggi sejak masuk |
| Volume minimal untuk masuk | 1,0 × median 20 candle 4h |
| Minimal memegang sebelum X1 | 24 jam (dari waktu keputusan) |
| Jeda masuk lagi | 24 jam setelah keluar |
| Masuk per 24 jam | paling banyak 1 per aset |
| Buffer 1R | 0,5 × ATR di bawah swing low |

Benchmark: `bh_ew5`, `bh_btc`, `bh_eth`, `bh_sol`, `bh_bnb`, `bh_xrp`, dan `kas`, semua mulai Rp500.000 dengan aturan fill
dan biaya yang sama. Metrik: BLUEPRINT §9. Kriteria status: BLUEPRINT §10, dengan ambang:

| Kriteria | Ambang |
|---|---|
| Kelengkapan candle 1m (H4) | ≥ 99,5% |
| Laporan harian terkirim (H6) | ≥ 28 dari 30 |
| Cakupan keputusan | ≥ 95% |
| Gangguan tunggal terpanjang | ≤ 24 jam |
| Drawdown `utama` dibanding `bh_ew5` (Q1) | paling buruk 2 poin persen lebih dalam |
| Biaya transaksi strategi (Q2) | ≤ 1% modal; paling banyak 4 transaksi per kantong |
| Presisi label berita (Q4) | ≥ 70% |
| Keputusan yang diperiksa ulang manual (Q3) | 20 |

## 2. Hash

| Hal | Nilai |
|---|---|
| `config_sha256` bila asetnya BTC, ETH, SOL, BNB, XRP | `1d043aa786edc6c71d6a8a60eaba28ffce83ae149ad70145a5a4aa2d30a0edf1` |
| `code_sha256` (11 modul di `RunConfig.frozen_modules`) | `d5fac44737df579b96b02206afe49a1dffad34788e6add8bb5e5d7736caf3834` |

Kedua hash dihitung 14 Des 2026 di PC dev dari kode yang menunggu izin commit (di-commit 14 Des 2026, `bf36b92`). Bila `paper-select` memilih aset lain,
`config_sha256` berbeda; nilai resminya dicetak `paper-freeze`. Hash kode dihitung dari isi file sumber, jadi sama di PC
dev dan di laptop untuk commit yang sama. Bila salah satu dari 11 modul itu berubah sebelum `paper-freeze`, nilai baru
dicatat di sini beserta alasannya.

## 3. Yang sudah dilihat sebelum pembekuan

Aturan dan parameter di atas ditetapkan di BLUEPRINT §6 sebelum backtest dijalankan, dan tidak diubah sesudah melihat
hasilnya. Backtest 12 bulan (1 Des 2025 – 1 Des 2026, data PC dev, label BACKTEST):

| Akun | Mode IDR | Mode USDT |
|---|---|---|
| `utama` | −9,4% (drawdown 25,0%) | −14,4% (drawdown 28,4%) |
| `bh_ew5` | −37,6% (drawdown 44,0%) | −43,9% (drawdown 48,8%) |
| `bh_btc` | −27,3% | −34,7% |
| `kas` | 0,0% | 0,0% |

- 55 keluar (54 oleh X2), 50 masuk lagi.
- Win rate 27% (Wilson 95%: 17%–40%), profit factor 0,70.
- Biaya transaksi strategi Rp47.026, atau 9,4% modal per tahun.
- Rincian: [`evidence/backtest-2025-12-01-2026-12-01-idr.md`](evidence/backtest-2025-12-01-2026-12-01-idr.md) dan
  [`evidence/backtest-2025-12-01-2026-12-01-usdt.md`](evidence/backtest-2025-12-01-2026-12-01-usdt.md).
- Kode yang berubah sesudah backtest pertama (`code_sha256` `90ec60ca…`): hanya `engine.py`. Keputusan sekarang
  menunggu fill yang masih tertunda, bukan dilewati. Parameter strategi tidak berubah. Backtest diulang dengan kode di
  §2 (`d5fac447…`), dan semua angkanya sama persis.

Cara membaca hasil ini:

- Tahun itu pasar turun. Strategi rugi lebih sedikit karena lebih sering berada di kas saat harga turun. Transaksinya
  sendiri kebanyakan rugi.
- Hasilnya in-sample, dengan bias survivorship, dan tidak lolos aturan klaim (`docs/SIGNALS.md`).
- Hasil ini bukan bukti bahwa strategi lebih baik daripada menahan aset. Di pasar naik, keluar-masuk seperti ini
  biasanya tertinggal dari menahan, karena biaya dan kenaikan yang terlewat.

## 4. Yang dilaporkan apa pun hasilnya

- Semua akun, termasuk bila `utama` kalah dari `bh_ew5` atau dari `kas`.
- Semua keputusan, termasuk `hold` dan `skip`, beserta alasan dan data yang dipakai.
- Semua insiden, keputusan terlambat, fill yang dibatalkan, dan hasil pemeriksaan harian.
- Status kesiapan ditentukan oleh kriteria di atas, bukan oleh untung atau rugi.

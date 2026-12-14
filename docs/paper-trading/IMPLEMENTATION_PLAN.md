# Rencana implementasi: paper trading 30 hari

Tanggal: 14 Desember 2026 · Status: disetujui 14 Des 2026 ("ya saya setuju semua")

Rancangan: [`BLUEPRINT.md`](BLUEPRINT.md) · Cara menjalankan: [`OPERATIONS.md`](OPERATIONS.md) · Pra-registrasi:
[`PREREGISTRATION.md`](PREREGISTRATION.md)

## 1. Tahap

| Tahap | Isi | Kriteria selesai | Perkiraan |
|---|---|---|---|
| S0 | Audit, blueprint, rencana | disetujui Anda | selesai 14 Des |
| S1 Data dan akun | loop `USDTIDR` 1m di ingestor dan histori sejak 29 Nov 2025; perintah pemilihan aset; migrasi `0012`; akun, fill, biaya | property test akuntansi ≥ 10.000 urutan acak; fill sama dengan rumus Blueprint §5 | 1 hari |
| S2 Analisis | SMA, MACD, Bollinger, ATR dengan acuan TA-Lib baru; swing, struktur, support/resistance; tren 5m–1d; 7 pola dengan cek konteks; snapshot fitur dan hash | indikator berselisih relatif ≤ 1e-9 dari TA-Lib; 6 pola identik dengan TA-Lib di data 1h; Pin Bar lulus test buatan | 1–1,5 hari |
| S3 Engine | `risk_overlay_v1`; loop keputusan (HOLD dicatat), fill, keputusan terlambat, catch-up; benchmark; nilai per jam; replay; penjaga hash; service `paper` dengan heartbeat dan alert | uji pemotongan data, restart di tengah fill, dan catch-up setelah mati 12 jam lulus; replay 0 selisih | 1 hari |
| S4 Laporan | metrik; laporan harian, transaksi, mingguan; `/paper`; template Telegram; generator laporan akhir; perbaikan cacat sinyal v1 bila `signal_v1` dipakai | metrik sama dengan acuan dan hitung tangan; golden test template; E2E dengan Telegram tiruan | 1 hari |
| S5 Siap mulai | backtest 12 bulan dengan engine yang sama; dokumen pra-registrasi dan hash; container suite; izin commit dan push; panduan deploy | backtest dilaporkan; semua test lulus | 0,5 hari |
| Deploy | `git pull` dan deploy di laptop; uji asap; pemilihan aset 24 jam sebelum T0 | uji asap lulus | Anda |
| S6 Observasi (selama uji) | berita berkategori dan terverifikasi, Fear & Greed harian, Bluesky; migrasi `0013` | aktif sebelum hari ke-7 | 1–1,5 hari |
| S7 Observasi (selama uji) | risiko dan skenario di laporan; penilaian alert pasar | aktif sebelum hari ke-8 | 1 hari |

Perkiraan dalam hari kerja asisten. Bila disetujui hari ini, S1–S5 selesai sekitar Jumat 18 Des 2026. S6 dan S7
dikerjakan setelah T0 supaya T0 tidak mundur. Deploy S6 dan S7 tidak menyentuh kode strategi; penjaga hash memastikannya.

### Status

Per 14 Des 2026, di PC dev, belum di-commit:

| Tahap | Status |
|---|---|
| S0 | Selesai; disetujui pengguna |
| S1 | Selesai: loop `fx_sync` (USDTIDR 1m, 1h, 1d; histori sejak 29 Nov 2025), `paper-select`, migrasi `0012`, akun dan fill (property test 10.000 urutan) |
| S2 | Selesai: SMA, MACD, Bollinger, ATR (selisih relatif ≤ 3,5e-12 dari TA-Lib 0.8.4); swing, struktur, support/resistance; 6 pola identik dengan TA-Lib pada 3.000 candle sintetis dan 7.224 candle Binance; Pin Bar dan 5 cek konteks |
| S3 | Selesai: engine, service `paper`, penjaga hash, pemeriksaan ulang (akuntansi, keputusan, look-ahead, data, cakupan) |
| S4 | Selesai: laporan harian, mingguan, transaksi, insiden, `/paper`, generator laporan akhir. Akun pembanding `signal_v1` belum dibuat (opsional); aturan v1 tetap tercatat di `paper_trades` |
| S5 | Selesai di PC dev: backtest 12 bulan, diulang dengan kode final dan angkanya sama ([`PREREGISTRATION.md` §3](PREREGISTRATION.md#3-yang-sudah-dilihat-sebelum-pembekuan)); E2E dengan Telegram tiruan dan data Binance asli; hash pra-registrasi terisi; 922 unit test dan 1.044 test container lulus ([verifikasi](evidence/verification-2026-12-14.md)); digest berita 15 menit dimatikan (keputusan 7). Menunggu izin commit dan push, lalu deploy |

## 2. Jadwal 30 hari

Contoh dengan T0 = Sabtu 19 Des 2026 07:00 WIB. Bila T0 bergeser, semua tanggal ikut bergeser, dan durasi tetap 30 hari
kalender.

| Hari | Tanggal | Pekerjaan | Oleh |
|---|---|---|---|
| 0 | Jum 18 Des | Pemilihan aset otomatis (T0 − 24 jam); watchlist dan histori aset baru bila perlu; konfigurasi dibekukan | sistem, asisten |
| 1 | Sab 19 Des | 07:00: baseline (harga, fitur, Fear & Greed, kesehatan, hash konfigurasi), pembelian awal semua akun, pesan "Paper trading dimulai" | sistem |
| 2–7 | 20–25 Des | Cek harian otomatis; indikator di data live dibandingkan dengan TA-Lib; 20 fill dicocokkan dengan candle mentah; berita dan sentimen mulai dicatat (S6) | sistem, asisten |
| 8–14 | 26 Des – 1 Jan | Evaluasi strategi sementara tanpa mengubah aturan; keputusan "hampir"; audit risiko; false signal alert pasar | asisten |
| 15–21 | 2–8 Jan | Konsistensi, drawdown, perbandingan benchmark, stabilitas | asisten |
| 22–29 | 9–16 Jan | Uji pemulihan terjadwal (§4); pemeriksaan database; uji berlanjut tanpa perubahan parameter | Anda dan asisten |
| 30 | 17 Jan | Penutupan Senin 18 Jan 2027 07:00 WIB; metrik; laporan akhir; status | sistem, asisten |

Libur Natal dan Tahun Baru masuk periode uji. Likuiditas biasanya lebih tipis pada hari-hari itu, dan hal itu dicatat di
laporan.

## 3. Pemeriksaan harian otomatis

Pemeriksaan berjalan pukul 06:30 WIB. Hasilnya masuk laporan kesehatan pukul 07:00, dan setiap kegagalan mengirim satu
alert per kejadian.

1. Kelengkapan candle 1m untuk 5 aset dan `USDTIDR` selama 24 jam terakhir.
2. Cakupan keputusan: jadwal vs keputusan yang tepat waktu, terlambat, atau `skip`.
3. Replay akuntansi: kas dan kuantitas dari `paper_fills` dibandingkan dengan `paper_equity`.
4. Replay keputusan: keputusan 24 jam terakhir dihitung ulang dari data tersimpan, lalu aksi dan hash-nya dibandingkan.
5. Selisih IDX vs BUSD per aset (median dan maksimum).
6. Hash kode dan konfigurasi sama dengan yang dibekukan.
7. Backup harian sukses, dan daftar pesan yang gagal terkirim.

## 4. Uji pemulihan

Uji ini berjalan di hari 22–29 di laptop produksi, dengan persetujuan Anda dan pada jam yang Anda pilih.

| Uji | Yang diharapkan |
|---|---|
| `docker compose restart` semua service | keputusan berikutnya tepat waktu; 0 fill ganda |
| Service `paper` mati 5 jam lalu dinyalakan | keputusan yang terlewat diproses berurutan, ditandai terlambat, dengan fill di harga saat diproses |
| Database mati 2 menit | alert database; tidak ada keputusan dari data tidak lengkap |
| Redis mati 2 menit | tidak ada pesan hilang atau ganda |
| Reboot laptop | semua service pulih dalam 5 menit; replay 0 selisih |
| Internet putus 5 menit | celah candle diperbaiki; keputusan memakai data lengkap |

## 5. Hari 30

1. Pukul 07:00 WIB, 18 Jan 2027: nilai akhir semua akun dicatat (nilai pasar dan nilai likuidasi), lalu run ditutup.
2. Metrik dan pemeriksaan semua kriteria dihitung oleh kode: H1–H7, syarat bukti, dan Q1–Q6.
3. `docs/paper-trading/PAPER_TRADING_30_DAY_FINAL_REPORT.md` dibuat:
   - angka dihasilkan generator dari database;
   - bagian analisis ditulis berdasarkan angka itu.
4. Status ditentukan oleh aturan Blueprint §10. Bila ragu, dipakai status yang lebih rendah.

| Bagian laporan akhir (brief §12) | Sumber |
|---|---|
| 1. Executive Summary | ringkasan bagian 2–15 dan status |
| 2. Modal awal dan kondisi akhir | `paper_runs`, `paper_equity` |
| 3. Performa setiap aset | kantong `utama` vs `bh_ew5` |
| 4. Histori transaksi simulasi | semua `paper_fills` dan ringkasan `paper_decisions` |
| 5. Analisis strategi | kode alasan, keputusan "hampir", keluar vs tetap memegang |
| 6. Perbandingan benchmark | semua akun, nilai likuidasi |
| 7. Maximum drawdown | `paper_equity` per jam |
| 8. Risiko portofolio | laporan risiko harian dan skenario |
| 9. Kualitas analisis teknikal | uji acuan, pemeriksaan 20 keputusan, hasil pola candle |
| 10. Kualitas analisis berita | presisi pada set berlabel, reaksi harga |
| 11. Kualitas sentimen | Fear & Greed dan Bluesky terhadap harga |
| 12. Akurasi data | kelengkapan candle, selisih IDX vs BUSD, data basi |
| 13. Stabilitas sistem | insiden, uji pemulihan, cakupan keputusan |
| 14. Kegagalan dan keterbatasan | semua insiden dan batas bukti (Blueprint §1) |
| 15. Rekomendasi peningkatan | dari bagian 5–14 |

## 6. Dampak ke rencana M0–M11

- Uji paper trading menjadi prioritas pertama.
- M4 (orchestrator) ditunda. Dari M4 hanya diambil pengendali kebisingan untuk pesan baru: dedupe per kejadian dan jam
  tenang.
- Diambil lebih awal:
  - sebagian M5: indikator, pola, struktur;
  - M6: metrik;
  - M7: risiko dan skenario, tanpa push;
  - M9–M10: berita dan sentimen dalam mode observasi.
- Nomor migrasi menjadi `0012_paper_trading` dan `0013_intel_shadow`. Nomor M4 dan seterusnya bergeser.
- [`IMPLEMENTATION_PLAN.md`](../upgrade/IMPLEMENTATION_PLAN.md) dan [`HANDOFF.md`](../HANDOFF.md) diperbarui setelah
  rencana ini disetujui.

## 7. Yang dibutuhkan dari Anda

1. Hasil deploy 12 Des. Apakah pesan "✅ Deploy … selesai" atau "❌ Deploy … gagal" datang? Bila tidak ada pesan,
   jalankan di laptop: `git log -1 --oneline` dan `docker compose ps`.
2. Persetujuan keputusan [`BLUEPRINT.md` §15](BLUEPRINT.md#15-keputusan-yang-dibutuhkan).
3. Waktu Anda bisa menjalankan deploy di laptop (target Jumat 18 Des).
4. Jadwal uji pemulihan di hari 22–29.
5. Opsional: label untuk 50–100 judul berita, dan rincian fee dari 1 order beli dan 1 order jual di Ajaib.

## 8. Risiko rencana

| Risiko | Penanganan |
|---|---|
| Laptop mati atau tidur | keputusan terlambat dicatat dengan harga saat diproses; cakupan < 95% berarti INSUFFICIENT EVIDENCE |
| CoinGecko atau Indodax tidak bisa diakses saat pemilihan | pemilihan diulang; T0 mundur bila perlu |
| Perubahan kode selama uji mengubah keputusan | penjaga hash (Blueprint §3) |
| Pasar ekstrem saat mulai | dicatat; hasil berlaku untuk kondisi itu |
| Pekerjaan observasi menunda T0 | S6 dan S7 dikerjakan setelah T0 |

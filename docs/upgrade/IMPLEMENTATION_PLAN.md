# Rencana Implementasi (Phase 4 → Phase 5–7)

Tanggal: 9 Desember 2026 · Status: disetujui pengguna 9 Des 2026 ("setuju semua")

Rencana ini memecah upgrade menjadi milestone kecil yang masing-masing bisa diuji, di-review, dan dibatalkan.
Urutannya mengikuti risiko di [`CRYPTO_PLATFORM_GAP_ANALYSIS.md`](CRYPTO_PLATFORM_GAP_ANALYSIS.md):
keamanan data dulu, lalu nilai inti (portofolio), lalu pengendalian pesan, baru analisis.

## 1. Aturan kerja

- **Selesai** untuk setiap milestone berarti:
  - kode dan test baru lulus;
  - `ruff`, `mypy --strict`, dan container suite hijau;
  - dokumen terkait diperbarui;
  - ringkasan perubahan dikirim ke pengguna.
- Tidak ada commit atau push tanpa izin pengguna. Tidak ada perubahan di laptop produksi tanpa izin.
- Setiap migrasi didahului backup. Setiap migrasi punya `downgrade`.
- Fitur yang mengirim pesan baru mulai dalam **shadow** (tercatat, tidak dikirim) minimal 3 hari. Pengguna
  melihat jumlah dan contoh pesan sebelum push dinyalakan.
- Deploy ke laptop baru dimulai setelah uji stabilitas 72 jam selesai (paling cepat 12 Des 2026 03:22 WIB).
  Image sebelumnya disimpan dengan tag `rollback` (`crypto-intel/backend:rollback`) supaya rollback cukup
  mengganti tag ([`DEPLOYMENT.md`](../DEPLOYMENT.md#memperbarui-ke-versi-baru)).

## 2. Milestone

Ukuran S/M/L sama dengan di gap analysis. Panah menunjukkan ketergantungan.

| ID | Isi | Migrasi | Ukuran | Bergantung |
|---|---|---|---|---|
| M0 | Fondasi: backup + uji restore, perbaikan O2, T1, R9, R15, pip di image, kerangka settings baru | - | M | - |
| M1 | Telegram masuk: service `bot`, long polling, allowlist, `/start` `/help` `/status`, jalur balasan | `0009` | M | M0, bot dev |
| M2 | Ledger portofolio: `/beli` `/jual` `/riwayat` `/hapus_transaksi` `/lengkapi` `/modal` `/catat`, parser Indonesia, konfirmasi | `0010` | L | M1 |
| M3 | Harga & valuasi: pasangan IDR Binance, `USDTIDR`, Indodax `ticker_all`/`usdtidr`, JISDOR, snapshot, `/portfolio` `/detail` (dasar) `/profit`; perbaikan R5, R6, R10, R12, R13 | `0011` | M | M2 |
| M4 | Notification Orchestrator: P0–P3, dedupe, korelasi, digest, jam tenang, anggaran; template E terpisah; laporan C; anomali volume ke digest; perbaikan R1, R2, R4, R7, R8, R11 | `0014` | L | M3 |
| M5 | Mesin TA: indikator, 20 pola, konteks, S/R, regime, multi-timeframe, `ta_signals` (shadow); perbaikan R3, R14 | `0015` | L | M4 |
| M6 | Validasi & paper trading: backfill, event study, `signal_stats`, aturan klaim, `paper_trades` | `0016` | L | M5 |
| M7 | Agen risiko: gerbang data, cek 10 pertanyaan, level, skenario cut-loss, template B, `/detail` lengkap | `0017` | L | M3, M5 |
| M8 | Universe & peluang: discovery harian, `/watchlist`, scanner, grade bukti, template A | `0018` | M | M6, M7 |
| M9 | Agen berita: service `intel`, feed, dedupe, aturan dampak, adapter Gemini berbudget, konfirmasi, template D | `0019` | L | M4 |
| M10 | Agen komunitas: Fear & Greed, Jetstream, divergensi, bagian laporan C | `0019` | M | M9 |
| M11 | Opsional: fallback kalimat bebas Gemini (opt-in), grafik Pillow, API publik Ajaib bila terjangkau, Reddit OAuth bila didaftarkan | - | M | sesuai item |

M9–M10 bisa dikerjakan paralel dengan M5–M8 karena hanya bergantung pada M4.

Atas permintaan pengguna (10 Des 2026), sebagian M5–M6 dikerjakan lebih dulu: aturan sinyal BELI/JUAL v1 di
kode, `ta_signals`, `paper_trades`, `signal_stats`, uji 12 bulan, dan paper trading
([`SIGNALS.md`](../SIGNALS.md)). Migrasinya `0008_signals`, jadi nomor migrasi M1 dan seterusnya bergeser
satu; tabel di atas sudah memakai nomor baru. Sisa M5–M6 (20 pola dengan cek konteks, S/R fractal, regime,
backfill data.binance.vision, walk-forward, `signal_outcomes`, dan reproduksi `es_validation`) dibangun 14–17 Des
2026; lihat [status M4–M11](#status-m4m11-per-17-des-2026).

Status M0–M3 dan paper trading ([`PHASE5_WORKLOG.md`](PHASE5_WORKLOG.md)):

| Milestone | Status |
|---|---|
| M0 | Selesai dan di-push (9 Des 2026) |
| Sinyal v1 (sebagian M5–M6) | Selesai dan di-push (10 Des); paper trading sinyal mulai sejak versi ini berjalan di laptop |
| M1 | Selesai dan di-push (10 Des); E2E dengan bot dev sungguhan belum |
| M2 | Selesai dan di-push (10 Des) |
| M3 | Inti selesai dan di-push (10 Des): valuasi `IDX`/`BUSD`, `/portfolio`, `/profit`, `/detail` dasar, R5, R6, R10, R12, R13. `BIDR`, Indodax `ticker_all`, JISDOR, dan snapshot per jam ditunda |
| Deploy ke laptop | Deploy terjadwal 12 Des 2026 berhasil menurut pengguna ("selesai"). Commit yang berjalan belum dicatat; yang diharapkan `3ed74c7` (M0–M3) |
| Uji paper trading 30 hari | Permintaan 14 Des 2026, didahulukan dari M4. Di-commit dan di-push 14 Des (`c737821`, `bf36b92`, `20a0181`); apakah versi ini sudah di-deploy ke laptop belum dikonfirmasi. T0 Sab 19 Des 2026 07:00 WIB: [`paper-trading/IMPLEMENTATION_PLAN.md`](../paper-trading/IMPLEMENTATION_PLAN.md#status) |

Migrasi `0012` dipakai paper trading dan `0013` untuk observasi S6/S7, jadi nomor migrasi M4 dan seterusnya bergeser
dua. Tabel di atas sudah memakai nomor baru. M9 dibangun di service `news` yang sudah ada, bukan service `intel` baru.

### Status M4–M11 per 17 Des 2026

Semua milestone di bawah dibangun di PC dev pada 14–17 Des 2026 atas permintaan pengguna ("lanjutkan M5-M11 sampai
selesai semua"; M4, S6, dan S7 ikut karena pesan M5, M7, M8, M9 bergantung pada M4, dan S6/S7 adalah tahap observasi
uji paper trading). Kode, test, ruff, dan mypy lulus per paket dan pada run lengkap final 17 Des
([`VALIDATION_REPORT.md` §3](VALIDATION_REPORT.md#3-angka-test-dari-laporan-paket)); **di-commit dan di-push 17 Des 2026
(`611a432`), belum di-deploy ke laptop**. Selama uji
paper trading hanya S6 dan S7 yang aktif. Bukti uji: [`VALIDATION_REPORT.md`](VALIDATION_REPORT.md). Catatan kerja:
[`PHASE5_WORKLOG.md`](PHASE5_WORKLOG.md#m4m11-dan-tahap-s6s7-1417-des-2026-pc-dev).

| Milestone | Yang dibangun | Saklar selama uji | Belum |
|---|---|---|---|
| S6 observasi berita | Sumber S6, dedupe, aturan v1, konfirmasi, reaksi harga, Fear & Greed, baris laporan harian dan laporan akhir, ekspor dan skor label Q4; migrasi `0013` | `INTEL_ENABLED=true`. Deploy target Rab 23 Des 2026 ±13:00 WIB | Label pengguna (Q4); sumber yang diblokir di PC dev baru dicoba dari laptop; 9 kategori masih usulan |
| S7 observasi risiko | Snapshot risiko 06:45 WIB, skenario Blueprint §8.1, 3 risiko utama, kualitas alert hari 8–14, `paper-observe` | Aktif bersama S6 (tanpa saklar) | Perbandingan dengan kejadian sesudahnya butuh 30 hari; alert produksi hari 8–14 |
| M4 | Orchestrator P0–P3, dedupe, korelasi, jam tenang, anggaran, digest, rilis; laporan C (dengan level risiko per aset), laporan E v2, `/contoh`, `notify-replay`, `notify-samples`; perbaikan R1, R2, R4, R7, R8, R11; migrasi `0014` | `NOTIFY_ORCHESTRATOR_ENABLED=false`, `ALERT_ORCHESTRATOR_MODE=off`, `NOTIFY_PUSH_KINDS` kosong | Replay 7 hari data produksi; tinjauan `/contoh` ≥ 3 hari; test integrasi notifier yang di-restart saat ada baris `queued`; baris pemakaian Gemini di laporan E v2; E2E dengan bot dev |
| M5 | ADX, 20 pola (16 bentuk identik TA-Lib), 9 cek konteks, S/R multi-timeframe, regime, MTF, runner dan catch-up, `ta-scan`, `ta-bench`; perbaikan R3, R14; migrasi `0015` | `TA_ENABLED=false` | Waktu hitung di laptop untuk seluruh universe; volume baris produksi |
| M6 | Backfill data.binance.vision dengan checksum, event study, walk-forward, outcome live, perintah `research`, skrip mingguan; reproduksi Phase 2 sama persis; migrasi `0016` | `RESEARCH_OUTCOMES_ENABLED=false` | Varian `+ctx>=N`; cron mingguan (butuh izin); 3 bulan outcome live; paper trade peluang A/B (bagian M8) |
| M7 | Gerbang data, 10 pertanyaan, level dan histeresis, skenario cut-loss, template B, pengingat, presisi 4 jam, `/detail` lengkap, `risk-evaluate`, `risk-replay`, `risk-precision`; migrasi `0017` | `RISK_ENABLED=false` | Replay 30 hari produksi dan tinjauan pengguna; posisi nyata; presisi butuh beberapa minggu alert |
| M8 | Discovery universe Binance, filter, watchlist dinamis, `/watchlist`, reload ≤ 60 detik, scanner, grade A–D, template A, siklus hidup peluang, `universe-discover`, `opportunity-replay`; migrasi `0018` | `UNIVERSE_ENABLED=false`, `OPPORTUNITY_ENABLED=false` | Paper trade A/B; cek 8 di scanner; Indodax di discovery; pembatasan depth (`UNIVERSE_DEPTH_FOR`); beban REST, CPU, RAM 25 market di laptop |
| M9 | Daftar feed lengkap (sumber M9 masih mati), GDELT, siaran pers BI dan OJK, routing P0/P2/P3, request `news_critical` dan `news_important`, Gemini berbudget, `llm_calls`, template D, `llm-usage`; migrasi `0019` | `INTEL_LLM_ENABLED=false` | Rotasi key Gemini; label pengguna; URL feed khusus laptop; latensi P0 di laptop; modul kalender makro tidak dibuat |
| M10 | Jetstream (reconnect, cursor, duty cycle), filter spam, baseline z, perubahan Fear & Greed, divergensi, `community_spike` (P3, tidak pernah dikirim), baris laporan C | `INTEL_JETSTREAM_ENABLED=false` | Ukur bandwidth di laptop; 7 hari baseline |
| M11 | Pembacaan kalimat bebas dengan Gemini (`app/llm/nl_parse.py`) | `BOT_NL_LLM_FALLBACK=false` | Tidak dibuat: grafik Pillow (dependency baru), Ajaib API publik (HTTP 403 dari jaringan ini), Reddit (sumber ditolak) |

Jadwal menyalakan saklar: [`HANDOFF.md` §6](../HANDOFF.md#6-pekerjaan-berikutnya-uji-paper-trading-30-hari-dan-saklar-m4m11).

## 3. Rincian dan kriteria lulus

### M0 Fondasi

- Service `backup`:
  - dump penting harian dan dump penuh mingguan;
  - backup pra-migrasi di service `migrate`;
  - uji restore otomatis bulanan ke database sementara;
  - skrip `infrastructure/scripts/backup-now.sh` dan `restore-test.sh`.
- O2: deteksi lompatan waktu + masa tenggang. T1: job retensi dihentikan di database test. R9: database mati
  menjadi satu akar masalah. R15: validasi `NOTIFY_SOURCE_WINDOWS` saat start. Dockerfile: upgrade pip.
- Kriteria lulus:
  - backup terbentuk dan uji restore cocok (jumlah baris + checksum);
  - container suite lulus 3× berturut-turut tanpa T1;
  - simulasi tidur (loop dihentikan 10 menit) tidak menghasilkan `service_down`;
  - pip-audit image bersih.

### M1 Telegram masuk

- Service `bot`:
  - long polling dengan offset tersimpan;
  - `telegram_updates`, kunci poller, penanganan 409;
  - allowlist dan batas laju;
  - `setMyCommands`;
  - `/start`, `/help`, `/status`.
- Orchestrator versi awal: kategori `reply` dengan jalur sendiri (`NotificationRequest` v2 minimal).
- Kriteria lulus:
  - test dengan server Telegram tiruan: restart di tengah update tidak menghilangkan atau menggandakan
    balasan;
  - update dari ID lain tidak dibalas;
  - E2E dengan bot dev: `/status` dibalas ≤ 3 detik.
- Hasil: [`PHASE5_WORKLOG.md`](PHASE5_WORKLOG.md#m1-telegram-masuk-10-des-2026-pc-dev). Dua kriteria pertama
  lulus. E2E dengan API Telegram tiruan menjawab dalam 0,05–0,27 s; E2E dengan bot dev belum dijalankan.

### M2 Ledger portofolio

- Migrasi `0010` (termasuk `pending_actions`, yang dipindah dari M1), modul `app/portfolio`, parser §5
  [`TELEGRAM_COMMAND_DESIGN.md`](TELEGRAM_COMMAND_DESIGN.md).
- Alur perintah:
  - perintah slash dengan tombol Batalkan;
  - kalimat bebas dengan konfirmasi;
  - pertanyaan lanjutan kuantitas.
- Backup pra-aktivasi sebelum transaksi pertama.
- Kriteria lulus:
  - seluruh tabel kasus uji parser lulus;
  - property test 5 invarian akuntansi lulus (≥ 10.000 urutan acak);
  - balasan `/beli BTC 10000` sama persis dengan template;
  - data bertahan setelah `docker compose down && up`.
- Hasil: [`PHASE5_WORKLOG.md`](PHASE5_WORKLOG.md#m2-ledger-portofolio-dan-m3-harga--valuasi-10-des-2026-pc-dev).
  Keempat kriteria lulus. Baris status di template mengikuti keputusan #1 ("NYATA" untuk `utama`). Backup
  pra-aktivasi dibuat oleh dump penuh `deploy.sh` sebelum migrasi.

### M3 Harga & valuasi

- Ingestor: pasangan IDR Binance + `USDTIDR`, Indodax `ticker_all` dan `usdtidr`, JISDOR.
- `fx_rates`, `portfolio_price_history`, snapshot. Perbaikan R5, R6, R10, R12, R13.
- Kriteria lulus:
  - valuasi sama dengan hitungan tangan untuk 3 portofolio contoh;
  - harga basi diberi label beserta umurnya;
  - selisih IDX vs BUSD tampil;
  - aset tanpa harga ditulis "harga tidak tersedia".
- Hasil: [`PHASE5_WORKLOG.md`](PHASE5_WORKLOG.md#m2-ledger-portofolio-dan-m3-harga--valuasi-10-des-2026-pc-dev).
  Keempat kriteria lulus dengan `IDX` (Indodax) dan `BUSD` (Binance USDT × `USDTIDR` yang diambil saat
  dibutuhkan). Ditunda: pasangan IDR Binance, Indodax `ticker_all`/`usdtidr`, JISDOR, snapshot per jam dan
  harian, `fx_rates` sebagai hypertable.

### M4 Notification Orchestrator

- Modul `app/orchestrator`, migrasi `0014`, `NotificationRequest` v2 untuk semua produsen.
- Template E (laporan sistem) terpisah dari pesan analisis; laporan C pukul 07:00.
- Kriteria lulus:
  - replay 7 hari alert produksi dari laptop menghasilkan jumlah push per hari sesuai target (P1 ≤ 6/jam,
    P2 lewat digest);
  - test korelasi: satu pergerakan lintas 3 timeframe = 1 pesan;
  - request yang sama dua kali = 1 pesan;
  - P0 tetap terkirim saat jam tenang dan saat anggaran habis.

### M5 Mesin TA

- Modul `app/ta`, `ta_signals` dalam shadow, cache candle in-memory.
- Kriteria lulus:
  - indikator vs TA-Lib: selisih relatif ≤ 1e-9 setelah warm-up;
  - 16 bentuk pola dasar identik dengan TA-Lib di 6 dataset Phase 2;
  - pola sendiri lulus test candle buatan;
  - waktu hitung per candle close untuk seluruh universe diukur di laptop dan di bawah 20% interval 5m.

### M6 Validasi & paper trading

- `python -m app.cli research backfill|event-study|report`.
- Paper trading otomatis untuk peluang A/B.
- Kriteria lulus:
  - dataset dan versi kode yang sama menghasilkan `signal_stats` identik;
  - pada data Phase 2, hasil sama dengan harness `es_validation` (n = 126, hit rate 19,0%);
  - BH dan Wilson diuji terhadap nilai acuan.

### M7 Agen risiko

- Modul `app/risk`, `portfolio_alerts`, template B, `/detail` lengkap.
- Kriteria lulus:
  - test rumus skenario: urutan Severe ≤ Bearish ≤ Normal ≤ harga sekarang, titik impas benar;
  - test histeresis;
  - "BELUM CUKUP BUKTI" muncul bila data kurang;
  - replay 30 hari: jumlah P1/P0 per hari dicatat, contoh direview pengguna sebelum push dinyalakan.

### M8 Universe & peluang

- Discovery harian, `universe_snapshots`, `/watchlist`, scanner, template A, anti-FOMO.
- Kriteria lulus:
  - filter stablecoin, token saham, dan umur listing diuji;
  - grade A/B hanya muncul bila aturan klaim lolos;
  - setiap laporan memuat invalidasi, biaya, titik impas, dan masa berlaku.

### M9 Agen berita

- Service `intel`, `config/feeds.yaml`, adapter `app/llm` dengan anggaran, template D.
- Kriteria lulus:
  - set 50–100 judul berlabel **oleh pengguna** dipakai untuk mengukur kecocokan aturan vs Gemini;
  - tidak ada P0 tanpa konfirmasi dalam replay;
  - anggaran Gemini tidak pernah terlampaui;
  - Gemini dimatikan → pipeline tetap jalan dengan label "tanpa LLM".

### M10 Agen komunitas

- Jetstream + Fear & Greed, `community_metrics`, bagian laporan C.
- Kriteria lulus: reconnect Jetstream otomatis; komunitas tidak pernah memicu P0/P1 sendirian.

## 4. Rencana validasi (Phase 6)

| Area wajib (prompt) | Cara uji | Target |
|---|---|---|
| Pola candlestick | identik dengan TA-Lib untuk 16 bentuk; test buatan untuk 4 pola sendiri; test konteks | 0 beda |
| Indikator | vs TA-Lib setelah warm-up | selisih relatif ≤ 1e-9 |
| Dampak berita | set berlabel pengguna; matriks kebingungan per kelas | tidak ada salah kelas VERY_* |
| Sentimen | set yang sama, aturan vs Gemini | dilaporkan apa adanya |
| False positive | replay 30 hari risiko + orchestrator; presisi alert penurunan setelah 4 jam | rata-rata P1 ≤ 3/hari; presisi dilaporkan |
| Skenario risiko | test rumus, golden test, property test urutan level | lulus |
| Akuntansi | property test invarian, contoh hitung tangan (jual sebagian, void, tanggal mundur) | lulus |
| Fee | label asumsi selalu ada; fee tersirat benar | lulus |
| Notifikasi ganda | request ganda, restart di tengah kirim, redelivery Redis | 0 pesan ganda |
| Telegram | E2E semua perintah dengan bot dev | semua lulus |
| Transaksi & persistensi | restart semua container di antara perintah | data utuh |
| Restart Docker | `docker compose restart` dan reboot laptop | pulih otomatis ≤ 5 menit |
| Pemulihan | database mati 2 menit, Redis mati 2 menit, internet putus 5 menit, laptop tidur | tanpa pesan hilang/ganda, alert sistem benar |
| Paper trading | ≥ 14 hari scanner dalam shadow | hasil dilaporkan jujur, termasuk bila negatif |
| Kinerja laptop | CPU/RAM per service saat semua timeframe close bersamaan | sesuai target latensi [`DATA_FLOW.md` §1](DATA_FLOW.md#1-target-latensi) |
| Jangkauan host | `check-sources.sh` diperluas untuk feed, GDELT, Indodax, JISDOR, Ajaib API dari laptop | daftar final sumber |
| Backup | restore penuh dari dump mingguan di PC dev | sukses |

Hasilnya: [`VALIDATION_REPORT.md`](VALIDATION_REPORT.md) (sebagian, per 17 Des 2026).

## 5. Kesiapan produksi (Phase 7)

- [ ] Semua butir Phase 6 lulus dan terdokumentasi.
- [ ] Rahasia dirotasi: key Gemini dirotasi, token GitHub lama dicabut. Token bot produksi tetap (keputusan
  pengguna 9 Des 2026).
- [ ] Backup berjalan ≥ 7 hari dengan uji restore sukses; salinan di luar laptop aktif.
- [ ] `docs/RUNBOOK.md`: start/stop, deploy, rollback, restore, rotasi rahasia, arti setiap alert sistem.
- [ ] Alert disk: ruang kosong < 15% → P1.
- [ ] Rollback sudah dicoba sekali (tag image lama + downgrade migrasi).
- [ ] Soak 72 jam dengan semua push aktif; jumlah pesan sesuai target.
- [ ] Pengguna menjalankan daftar uji perintah dan menyetujui.

Urutan rollout di laptop (`deploy.sh`, setelah pengguna setuju commit): dump pra-deploy → kode baru → build
(image lama bertag `rollback`) → backup pra-migrasi → `migrate` → `up -d` → uji backup → pesan Telegram;
lalu smoke test milestone (`/status`, satu transaksi simulasi, laporan E) → pantau 24 jam.

## 6. Keputusan yang dibutuhkan sebelum Phase 5

**Status: semua usulan di bawah disetujui pengguna pada 9 Des 2026 ("setuju semua").**

| # | Keputusan | Usulan |
|---|---|---|
| 1 | Arti "Status: SIMULASI" ([`TELEGRAM_COMMAND_DESIGN.md` §11](TELEGRAM_COMMAND_DESIGN.md#11-keputusan-yang-dibutuhkan)) | dua portofolio: `utama` (nyata, default) dan `simulasi` |
| 2 | Perintah slash | langsung dicatat + tombol Batalkan 10 menit; kalimat bebas selalu konfirmasi |
| 3 | 10 pertanyaan dan level risiko ([`AGENT_DESIGN.md` §7](AGENT_DESIGN.md#7-risk-agent)) | pakai usulan v1, atau kirim daftar Anda |
| 4 | Asumsi biaya sampai fee Ajaib diketahui | fee 0,30% per sisi, slippage 0,10% per sisi, selalu berlabel "asumsi" |
| 5 | Jam tenang dan laporan | jam tenang 23:00–06:00 WIB untuk P2/P3; P0 dan P1 aset yang dipegang tetap dikirim; laporan C 07:00 |
| 6 | Ukuran universe awal | 20 aset (volume ≥ US$10 juta/24 jam), dinaikkan setelah kinerja laptop diukur |
| 7 | Salinan backup di luar laptop | (a) dump penting mingguan terenkripsi dikirim ke chat Telegram Anda, (b) salin manual ke USB/PC dev, atau keduanya; usulan: keduanya |
| 8 | Urutan M0 → M10 | setuju; mulai M0 di PC dev sekarang, deploy ke laptop setelah 12 Des 03:22 WIB |

## 7. Tindakan pengguna yang masih tertunda

1. ~~Buat bot dev~~ Selesai 9 Des 2026: @edwinfebrianto66crypto_bot dipasang di `.env` PC dev, pesan uji
   terkirim. Token produksi tidak lagi ada di PC dev.
2. Rotasi key Gemini dan batasi ke Generative Language API.
3. ~~Rotasi token bot produksi~~ Tidak dirotasi: pengguna memilih tetap memakai token yang sama (9 Des
   2026). Risiko yang tersisa: token pernah dua kali terkirim lewat chat, jadi pihak lain yang memegangnya
   bisa mengirim pesan atas nama bot atau mengambil pesan masuk lebih dulu. Pengaman dari M1 (aktif setelah
   deploy): poller atau webhook lain terdeteksi dari HTTP 409 lalu dilaporkan sebagai alert sistem
   ([`BOT.md`](../BOT.md)). Penyalahgunaan yang hanya mengirim pesan tidak terdeteksi dengan cara ini. Rotasi
   tetap bisa kapan saja (`/revoke` di @BotFather, lalu `.env` laptop).
4. Cabut token GitHub lama.
5. Catat fee dari rincian satu order beli dan satu order jual di Ajaib bila sempat.
6. Opsional: jalankan dua query di §14 `REPOSITORY_AUDIT.md` di laptop.
7. Untuk M4–M11 (17 Des 2026): ~~izin commit dan push~~ Diberikan; di-push 17 Des 2026 (`611a432`). Masih
   menunggu: konfirmasi isi dan waktu deploy (perbaikan alert pasar dan kode pengiriman M4 ikut ter-deploy; sebaiknya
   sebelum T0, bila tidak Rab 23 Des), konfirmasi 9 kategori berita, label 50–100 judul berita (Q4), pengukuran bandwidth
   Jetstream, jadwal menyalakan saklar, dan izin cron riset mingguan. Rinciannya:
   [`HANDOFF.md` §7.1](../HANDOFF.md#71-keputusan-yang-menunggu-anda); tanggalnya di
   [§7.2](../HANDOFF.md#72-jadwal).

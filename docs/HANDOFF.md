# Handoff: status pekerjaan dan cara melanjutkan

Dokumen ini cukup untuk melanjutkan di mesin lain, misalnya VPS, tanpa riwayat chat. Terakhir diperbarui
**17 Des 2026**, setelah M4–M11 dan tahap observasi S6/S7 dibangun di PC dev. Pekerjaan itu di-commit dan di-push
ke `origin/master` pada 17 Des 2026 sekitar 16:30 WIB: `611a432` (kode, migrasi `0013`–`0019`, test, konfigurasi) dan
`313f7dc` (dokumentasi). Kode itu belum di-deploy ke laptop.

Urutan baca: status (§2), mesin dan bot (§3), menyiapkan VPS (§4), lalu pekerjaan berikutnya (§6) serta keputusan
dan tindakan yang menunggu Anda (§7).

## 1. Tujuan dan aturan

Tujuan akhir: asisten kripto pribadi di Telegram yang memantau pasar, mengingat portofolio, dan membantu
mengelola risiko. Transaksi tetap Anda lakukan sendiri di Ajaib.

| Aturan | Isi |
|---|---|
| Hanya informasi | Tidak mengeksekusi transaksi dan tidak menyimpan API key exchange |
| Antarmuka | Telegram saja, chat pribadi `248936256` |
| Tanpa biaya | Hanya sumber data gratis. Gemini hanya untuk teks berita (ringkasan digest dan label berita M9), dengan anggaran harian; keduanya mati selama uji paper trading. Gemini untuk membaca kalimat bebas: mati |
| Klaim | Tidak ada klaim akurasi tanpa uji yang bisa diulang. Sinyal baru boleh dikirim setelah lolos aturan klaim ([`SIGNALS.md`](SIGNALS.md#syarat-sebelum-sinyal-boleh-dikirim)) |
| Prinsip | NO PANIC BUY. NO PANIC SELL. NO BLIND HOLDING |
| Asisten AI | Commit, push, dan perubahan di laptop produksi hanya dengan izin pemilik. Data tidak boleh dikarang |
| Keputusan upgrade | 8 keputusan disetujui 9 Des 2026 ([`IMPLEMENTATION_PLAN.md` §6](upgrade/IMPLEMENTATION_PLAN.md#6-keputusan-yang-dibutuhkan-sebelum-phase-5)) |

Kenapa tidak ada rekomendasi per detik atau per menit: biaya pulang-pergi yang diasumsikan untuk Ajaib sekitar
1,01% (fee 0,30% dan slippage 0,10% per sisi, PPh 0,21% saat jual; [`SIGNALS.md`](SIGNALS.md#biaya-asumsi)).
Pada timeframe pendek, gerak harga per candle jauh lebih kecil dari biaya itu:

| Candle | Median gerak | Candle dengan gerak > 1,01% | Candle dengan gerak > 0,3% |
|---|---|---|---|
| 1m | 0,047% | 0,1% | 2,4% |
| 5m | 0,108% | 0,8% | 13,9% |
| 15m | 0,176% | 3,4% | 30,4% |
| 1h | 0,354% | 14,9% | 56,3% |
| 4h | 0,711% | 37,8% | 79,0% |
| 1d | 1,653% | 64,8% | 87,6% |

Gerak = |close/open − 1| per candle, 5 pasangan USDT Binance, 9 Nov – 9 Des 2026 (UTC), dari database PC dev.
Rencananya: rekomendasi hanya untuk 1h–1d dan hanya yang lolos uji. Pemantauan cepat dipakai untuk melindungi
posisi yang Anda pegang, setelah M2 (portofolio) dan M7 (agen risiko).

## 2. Status per 17 Des 2026

| Pekerjaan | Status | Commit | Rincian |
|---|---|---|---|
| Fase 0–1: runtime service, candle Binance dan Indodax, order book, cek silang OKX dan CoinGecko, notifikasi Telegram, alert pasar #2 dan #3 dalam shadow mode | Konstruksi selesai, berjalan di laptop produksi. Uji stabilitas 72 jam selesai 12 Des 03:22 WIB | `762f60c` … `67df851` | [`blueprint/03-phase1-worklog.md`](blueprint/03-phase1-worklog.md) |
| Upgrade Phase 1–4: audit, riset, gap analysis, rancangan | Selesai, disetujui | `23f678d` | [`upgrade/`](upgrade/) |
| M0 fondasi: backup dan uji restore, health check tahan tidur, `deploy.sh` | Selesai, di-push | `a9561db` | [`BACKUP.md`](BACKUP.md), [`DEPLOYMENT.md`](DEPLOYMENT.md) |
| Service `news`: ringkasan berita, dicek tiap 15 menit | Dibuat di luar sesi, lalu diperbaiki. Mati secara default sejak paper trading (`NEWS_DIGEST_ENABLED`, di-commit 14 Des) | `5649059`, `e52c85e`, `bf36b92` | [`ARCHITECTURE.md`](ARCHITECTURE.md#pesan-berita-service-news) |
| Sinyal BELI/JUAL v1 di kode (sebagian M5–M6) | Selesai. Gagal aturan klaim, jadi hanya dicatat sebagai paper trading dan tidak dikirim | `66e26c0`, `73d6519` | [`SIGNALS.md`](SIGNALS.md) |
| M1 perintah Telegram: `/status`, `/help` | Selesai, di-push. Uji dengan bot dev sungguhan belum | `4b2b30d`, `29fcec6` | [`BOT.md`](BOT.md) |
| M2 ledger portofolio: `/beli`, `/jual`, `/lengkapi`, `/hapus_transaksi`, `/riwayat`, `/modal`, `/catat`, tombol Batalkan dan Konfirmasi | Selesai, di-push. Uji dengan bot dev sungguhan belum | `2337f2d`, `3ed74c7` | [`PORTFOLIO.md`](PORTFOLIO.md) |
| M3 harga dan valuasi: `/portfolio`, `/profit`, `/detail`; perbaikan R5, R6, R10, R12, R13 | Inti selesai, di-push. Ditunda: pasangan IDR Binance, Indodax `ticker_all`, JISDOR, snapshot per jam | `4003c5d`, `2337f2d` | [`PORTFOLIO.md`](PORTFOLIO.md#nilai-pasar-m3) |
| Deploy ke laptop 12 Des 2026 03:30 WIB | Berhasil menurut Anda ("selesai"). Commit yang berjalan belum dicatat; yang diharapkan `3ed74c7` (M0–M3) | – | §3 |
| **Paper trading 30 hari** (permintaan 14 Des 2026): engine, 7 akun, keputusan tiap 4 jam, laporan, pemeriksaan ulang, backtest (tahap S1–S5) | Di-commit dan di-push 14 Des. **Belum dikonfirmasi apakah versi ini sudah di-deploy ke laptop.** T0 Sab 19 Des 2026 07:00 WIB | `c737821`, `bf36b92`, `20a0181` | [`paper-trading/`](paper-trading/IMPLEMENTATION_PLAN.md), §6 |
| S6 observasi berita dan sentimen: feed, GDELT, siaran pers BI, Fear & Greed, Bluesky (mati), baris laporan harian, label Q4 | Di-commit dan di-push 17 Des, belum di-deploy ke laptop. Aktif selama uji (`INTEL_ENABLED=true`), tidak mengirim pesan. Deploy: sebaiknya sebelum T0 (paling lambat Jum 18 Des), bila tidak Rab 23 Des ±13:00 WIB (§7.1) | `611a432` | [`paper-trading/OPERATIONS.md` §6–§8](paper-trading/OPERATIONS.md#6-deploy-s6s7-sebelum-hari-ke-7) |
| S7 observasi risiko: snapshot 06:45 WIB, skenario, 3 risiko utama, kualitas alert hari 8–14, `paper-observe` | Di-commit dan di-push 17 Des, belum di-deploy ke laptop. Aktif bersama S6 | `611a432` | [`paper-trading/OPERATIONS.md` §7](paper-trading/OPERATIONS.md#7-berita-sentimen-dan-risiko-di-laporan-harian) |
| M4 Notification Orchestrator, laporan C, laporan E v2, `/contoh`; perbaikan R1, R2, R4, R7, R8, R11 | Di-commit dan di-push 17 Des, belum di-deploy ke laptop. Mati selama uji (`NOTIFY_ORCHESTRATOR_ENABLED=false`, `ALERT_ORCHESTRATOR_MODE=off`). Dua baris baru laporan E (jalur notifikasi, ketersediaan sumber) baru tampil saat orchestrator menyala | `611a432` | [`ARCHITECTURE.md`](ARCHITECTURE.md#notification-orchestrator-m4-service-notifier) |
| M5 mesin TA: 20 pola, 9 cek konteks, S/R, regime; perbaikan R3, R14 | Di-commit dan di-push 17 Des, belum di-deploy ke laptop. Mati (`TA_ENABLED=false`) | `611a432` | [`SIGNALS.md`](SIGNALS.md#mesin-ta-m5-shadow) |
| M6 riset: backfill dengan checksum, event study, walk-forward, outcome live; reproduksi Phase 2 sama persis | Di-commit dan di-push 17 Des, belum di-deploy ke laptop. Outcome live mati (`RESEARCH_OUTCOMES_ENABLED=false`) | `611a432` | [`SIGNALS.md`](SIGNALS.md#riset-dan-validasi-m6) |
| M7 agen risiko, template B, pengingat, `/detail` lengkap | Di-commit dan di-push 17 Des, belum di-deploy ke laptop. Runner mati (`RISK_ENABLED=false`); `/detail` lengkap aktif | `611a432` | [`PORTFOLIO.md`](PORTFOLIO.md#risiko-posisi-m7) |
| M8 universe, `/watchlist`, scanner peluang, template A | Di-commit dan di-push 17 Des, belum di-deploy ke laptop. Mati (`UNIVERSE_ENABLED=false`, `OPPORTUNITY_ENABLED=false`). Paper trade peluang A/B belum dibuat | `611a432` | [`ARCHITECTURE.md`](ARCHITECTURE.md#universe-dan-peluang-m8) |
| M9 agen berita: routing P0/P2/P3, template D, Gemini berbudget | Di-commit dan di-push 17 Des, belum di-deploy ke laptop. Gemini mati (`INTEL_LLM_ENABLED=false`); request berita tidak terkirim selama orchestrator mati | `611a432` | [`ARCHITECTURE.md`](ARCHITECTURE.md#berita-s6-m9-service-news) |
| M10 agen komunitas: baseline Bluesky, divergensi, `community_spike` | Di-commit dan di-push 17 Des, belum di-deploy ke laptop. Mati (`INTEL_JETSTREAM_ENABLED=false`) sampai bandwidth diukur | `611a432` | [`ARCHITECTURE.md`](ARCHITECTURE.md#komunitas-s6-m10-service-news) |
| M11 opsional | Di-commit dan di-push 17 Des, belum di-deploy ke laptop. Pembacaan kalimat bebas dengan Gemini dibuat, mati (`BOT_NL_LLM_FALLBACK=false`). Tidak dibuat: grafik Pillow (dependency baru), Ajaib API publik (HTTP 403 dari jaringan ini), Reddit (sumber ditolak) | `611a432` | [`ARCHITECTURE.md`](ARCHITECTURE.md#gemini-m9-m11) |

Modul kalender makro (agenda FOMC/BLS) tidak dibuat. Status per milestone dengan hal yang belum selesai:
[`upgrade/IMPLEMENTATION_PLAN.md`](upgrade/IMPLEMENTATION_PLAN.md#status-m4m11-per-17-des-2026).

Test di laporan paket M4–M11 dan S6/S7 (14–17 Des). Angka sebagian memuat test lama yang diubah; rincian per paket
ada di [`VALIDATION_REPORT.md` §3](upgrade/VALIDATION_REPORT.md#3-angka-test-dari-laporan-paket):

| Bagian | Unit | Integrasi |
|---|---:|---:|
| Wave 0: settings, kontrak pesan, penjaga hash kode beku | 186 | – |
| S6 berita, Fear & Greed, Bluesky (juga dasar M9 dan M10) | 492 | 47 |
| S7 observasi risiko paper | 13 | 7 |
| M4 orchestrator, template, laporan C/E, perbaikan alert | 551 (+14 fungsi) | 64 |
| M5 mesin TA | 393 | 5 |
| M6 riset | 117 | 3 |
| M7 risiko (modul risiko dipakai juga oleh S7) | 202 | 25 |
| M8 universe dan peluang | 294 | 8 |
| M9 Gemini, routing berita | 278 | 7 |
| M10 divergensi | 9 | 2 |

Angka terakhir:

- Run lengkap final (17 Des, setelah semua paket dan
  [enam perbaikan integrasi](upgrade/PHASE5_WORKLOG.md#perbaikan-integrasi-17-des-2026)): 3.573 unit test lulus dan
  18 dilewati di Windows; di container (unit dan integrasi) 3.856 lulus, 0 gagal. ruff bersih dan mypy strict bersih
  (225 file). Hash kode paper trading yang dibekukan tidak berubah (`d5fac447…`).
- Uji 12 bulan sinyal v1: rata-rata −72,6% per aset bila setiap sinyal diikuti, dibanding −43,9% bila dibeli
  lalu ditahan. 0 dari 36 uji lolos aturan klaim.
- Reproduksi Phase 2 dengan kode M6: n 126, 24 hit, hit rate 19,05%, sama persis dengan harness lama.
- Catatan kerja lengkap beserta bukti: [`upgrade/PHASE5_WORKLOG.md`](upgrade/PHASE5_WORKLOG.md). Hasil validasi
  Phase 6 sejauh ini: [`upgrade/VALIDATION_REPORT.md`](upgrade/VALIDATION_REPORT.md).

## 3. Mesin dan bot

| Mesin | Peran | Bot (token di `.env`) | Keadaan 17 Des 2026 |
|---|---|---|---|
| Laptop Lenovo Z480, Linux Mint | Produksi 24/7 | @cnyocrypto_bot (token produksi) | Deploy 12 Des 03:30 WIB berhasil menurut Anda. Commit yang berjalan belum dicatat (diharapkan `3ed74c7`, skema `0011`). Versi paper trading (`20a0181`, skema `0012`) belum dipastikan sudah di-deploy. Kode M4–M11 dan S6/S7 (`611a432`, skema `0019`) belum di-deploy |
| PC Windows + WSL2 Ubuntu 24.04 | Development | @edwinfebrianto66crypto_bot (token dev) | Stack dev mati. Kode M4–M11 di-commit dan di-push 17 Des 2026 (`611a432`); test integrasi berjalan di stack test terpisah. Jaringannya memakai firewall Fortinet: banyak domain kripto diblokir dan TLS ke `cnyopanda.my.id` dicegat |
| VPS rumah (lewat Cloudflare, `cnyopanda.my.id`) | Tempat development berikutnya | Belum dikonfirmasi. Ringkasan berita datang dari bot dev, jadi kemungkinan token dev | Menjalankan service `news`. Commit dan mesinnya belum dikonfirmasi |

Aturan:

- Satu token hanya untuk satu service `bot` yang berjalan. Dua mesin dengan token yang sama saling merebut pesan
  masuk, dan masing-masing mengirim alert "BOT TIDAK BISA MENERIMA PERINTAH" ([`BOT.md`](BOT.md)).
- Satu stack lengkap per bot. Dua stack dengan bot yang sama mengirim alert dan laporan ganda.
- Setelah laptop di-deploy, laptop juga menjalankan `news`. Bila VPS masih menjalankan `news`, ringkasan berita
  datang dua kali dari dua bot. Hentikan salah satunya dengan `docker compose stop news`.
- SSH ke VPS lewat Cloudflare Tunnel memakai `cloudflared access ssh` sebagai `ProxyCommand`
  ([panduan Cloudflare](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/use-cases/ssh/ssh-cloudflared-authentication/)).
  Dari PC Windows di jaringan Fortinet cara ini tidak jalan. Jangan melewati firewall itu.

### Laptop produksi: dua deploy berikutnya

Cek dulu versi yang berjalan:

```bash
cd ~/crypto-trading-platform
git log -1 --oneline
docker compose exec -T timescaledb psql -U postgres -d crypto_intel -t -c "SELECT version_num FROM alembic_version"
```

1. **Versi paper trading** (`20a0181`, skema `0012_paper_trading`), bila belum berjalan: paling lambat Jum 18 Des
   sekitar 07:00 WIB, supaya `paper-select` sempat jalan 24 jam sebelum T0. Lalu `paper-create`, `paper-select`, dan
   `paper-freeze` ([`OPERATIONS.md` §1](paper-trading/OPERATIONS.md#1-sebelum-mulai-hari-0)). Sejak 17 Des,
   `git pull --ff-only` dan `deploy.sh` (tanpa `--no-pull`) mengambil `origin/master`, jadi deploy ini ikut membawa
   `611a432` dan sekaligus menjadi deploy butir 2.
2. **S6/S7 bersama kode M4–M11** (`611a432`, skema `0019_intel`; di-commit dan di-push 17 Des 2026, belum
   di-deploy), setelah Anda mengonfirmasi isi deploy-nya (§7.1 butir 2): sebaiknya sebelum T0, paling lambat Jum
   18 Des sebelum `paper-create`, `paper-select`, dan `paper-freeze`; bila tidak, Rab 23 Des sekitar 13:00 WIB, di
   luar jam keputusan ([`OPERATIONS.md` §6](paper-trading/OPERATIONS.md#6-deploy-s6s7-sebelum-hari-ke-7)).

Untuk kedua deploy:

- `git pull --ff-only`, lalu `bash infrastructure/scripts/deploy.sh` pada jamnya, atau dijadwalkan dengan
  `bash infrastructure/scripts/schedule-deploy.sh "2026-12-23 13:00"` (waktu WIB;
  [`DEPLOYMENT.md`](DEPLOYMENT.md#deploy-terjadwal-sekali)). Selama menunggu jadwal, jangan jalankan
  `docker compose up`, `build`, atau `run`, termasuk `paper-cli`.
- `deploy.sh` membuat dump penuh, lalu `migrate` membuat backup pra-migrasi. Setelah skema berubah tidak ada rollback
  otomatis; ikuti [`DEPLOYMENT.md`](DEPLOYMENT.md#bila-deploy-gagal).
- Laptop harus menyala dan tidak tidur pada jam itu. Deploy terjadwal yang terlambat lebih dari 6 jam dibatalkan.

## 4. Menyiapkan development di VPS

Prasyarat: Git, Docker Engine + Compose v2, dan Python 3.12 untuk test lokal. Docker Engine di Ubuntu bisa
dipasang dengan `sudo bash infrastructure/scripts/install-docker-ubuntu.sh`.

**Bila VPS itu ternyata laptop produksi:** jangan develop di mesin itu. `compose.yaml` memakai nama project
`crypto-intel` dan tag image `crypto-intel/backend:local` serta `crypto-intel/backup:local`. Stack dari clone
kedua di mesin yang sama akan mengganti container atau image produksi, juga image yang disimpan untuk rollback.
Develop di mesin lain.

```bash
# Pertama kali
git clone https://github.com/edwinfebrianto44-gif/crypto-trading-platform.git
cd crypto-trading-platform
python3 infrastructure/scripts/init_env.py                 # membuat .env dengan password acak

# Bila sudah ada clone lama, misalnya yang menjalankan news
cd crypto-trading-platform
git status                                                 # amankan dulu perubahan lokal bila ada
git pull --ff-only
python3 infrastructure/scripts/init_env.py --add-missing   # menambah kunci baru, nilai lama tidak diubah
```

Bila `git pull --ff-only` gagal, periksa `git status` dan `git log`. Jangan `git reset --hard` sebelum perubahan
lokal diamankan.

`.env` tidak ada di git, jadi isi di setiap mesin:

| Kunci | Nilai |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Token bot dev (@edwinfebrianto66crypto_bot) atau bot baru khusus VPS. Jangan token produksi |
| `TELEGRAM_CHAT_ID` | `248936256` |
| `GEMINI_API_KEY` | Opsional. Tanpa kunci, ringkasan berita hanya berisi judul |
| `NEWS_DIGEST_ENABLED` | Opsional. Default `false`: digest berita 15 menit mati selama uji paper trading |
| `NOTIFY_MONITORED_SOURCES` | Opsional. Isi hanya sumber yang terjangkau dari jaringan itu (lihat `check-sources.sh`) |

Menjalankan:

```bash
bash infrastructure/scripts/check-sources.sh    # sumber data yang terjangkau dari jaringan ini
docker compose up -d --build                    # backup pra-migrasi, migrasi sampai head, semua service
bash infrastructure/scripts/status.sh
```

Langkah ini diuji 10 Des 2026 dengan database kosong: backup pra-migrasi berhasil, migrasi sampai `0011`,
watchlist terisi (5 aset, 10 market), dan portofolio `utama` serta `simulasi` dibuat.

Lalu kirim dari HP ke bot dev: `/status`, `/beli BTC 10000 sim`, dan `/portfolio sim`, kemudian tekan
**↩️ Batalkan** di balasan `/beli` (berlaku 10 menit). Balasan seharusnya datang dalam beberapa detik. Catat waktunya: ini sekaligus uji M1–M3 dengan bot sungguhan
yang belum dilakukan.

- Sebelum menyalakan `bot` di VPS, pastikan mesin lain tidak menjalankan `bot` dengan token yang sama. Stack di
  PC Windows sedang mati.
- Database baru mengambil riwayat candle dari Binance secara otomatis dalam beberapa menit.
- Stack dev mengirim alert dan laporan lewat bot dev, terpisah dari bot produksi. Itu normal.

## 5. Pemeriksaan sebelum commit

```bash
cd backend
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m ruff format app alembic tests
.venv/bin/python -m ruff check app alembic tests
.venv/bin/python -m mypy                       # strict; 225 file bersih per 17 Des
.venv/bin/python -m pytest -q                  # unit; 3.573 lulus per 17 Des, test integrasi dilewati (§2)
cd ..
docker compose -f compose.test.yaml run --rm --build tests   # unit + integration; 3.856 lulus, 0 gagal per 17 Des (§2)
docker compose -f compose.test.yaml down -v
```

CI di GitHub menjalankan pemeriksaan yang sama pada setiap push, ditambah `pip-audit`, build image, dan
pemeriksaan skrip shell. Hasilnya ada di tab Actions.

## 6. Pekerjaan berikutnya: uji paper trading 30 hari dan saklar M4–M11

Rancangan, rencana, dan cara menjalankan: [`paper-trading/`](paper-trading/BLUEPRINT.md),
[`IMPLEMENTATION_PLAN.md`](paper-trading/IMPLEMENTATION_PLAN.md#status),
[`OPERATIONS.md`](paper-trading/OPERATIONS.md), [`PREREGISTRATION.md`](paper-trading/PREREGISTRATION.md).

1. ~~Izin commit dan push paper trading~~ Diberikan; di-push 14 Des 2026.
2. Deploy versi paper trading di laptop bila belum, lalu `paper-create`, `paper-select` (24 jam sebelum T0), dan
   `paper-freeze` ([`OPERATIONS.md` §1](paper-trading/OPERATIONS.md#1-sebelum-mulai-hari-0)). T0: Sabtu 19 Des 2026
   07:00 WIB.
3. Selama uji: jangan mengubah 11 modul di `RunConfig.frozen_modules` (`backend/app/paper/config.py` dan seterusnya,
   [`OPERATIONS.md` §2](paper-trading/OPERATIONS.md#2-selama-uji)) tanpa `paper-accept-code`. Kode M4–M11 tidak
   menyentuh modul itu; `backend/tests/unit/test_frozen_code_guard.py` mengunci hash kode `d5fac447…`.
4. ~~Izin commit dan push M4–M11 dan S6/S7~~ Diberikan; di-push 17 Des 2026 (`611a432`). Masih menunggu:
   konfirmasi isi deploy-nya (§7.1 butir 2), lalu deploy, sebaiknya sebelum T0 dan paling lambat sebelum hari ke-7
   (§6.1).
5. Hari 30: `paper-report --labels - < labels.csv`, yang juga mengukur Q4 dari label Anda, lalu lengkapi analisis
   laporan akhir ([`OPERATIONS.md` §3](paper-trading/OPERATIONS.md#3-hari-30)).

### 6.1 Saklar selama uji dan jadwal menyalakan

Nilai saat deploy selama uji paper trading (T0 Sab 19 Des 2026 07:00 WIB, selesai Sen 18 Jan 2027 07:00 WIB).
Penjelasan setiap saklar: [`ARCHITECTURE.md`](ARCHITECTURE.md#saklar-fitur).

Aktif:

- S6 berita (`INTEL_ENABLED=true`): RSS, GDELT, siaran pers BI, dan Fear & Greed. Datanya disimpan dan mengisi laporan
  paper trading 07:05; S6 tidak mengirim apa pun.
- S7 observasi risiko paper (langkah 06:45 WIB di service `paper`).

Mati:

- `NOTIFY_ORCHESTRATOR_ENABLED=false` dan `ALERT_ORCHESTRATOR_MODE=off`: semua pesan lewat jalur lama.
- `TA_ENABLED`, `RESEARCH_OUTCOMES_ENABLED`, `RISK_ENABLED`, `OPPORTUNITY_ENABLED`, dan `UNIVERSE_ENABLED`: `false`.
- `INTEL_JETSTREAM_ENABLED=false` (bandwidth Jetstream belum diukur), `INTEL_LLM_ENABLED=false` (key Gemini harus
  dirotasi dulu), dan `BOT_NL_LLM_FALLBACK=false`.
- `NOTIFY_PUSH_KINDS` kosong: jenis pesan baru hanya disimpan. `/contoh` baru menampilkan contoh setelah
  orchestrator menyala.

Jadwal menyalakan (usulan):

| Kapan | Langkah | Service |
|---|---|---|
| Sebelum hari ke-7: target Rab 23 Des 2026 sekitar 13:00 WIB, di luar jam keputusan | Deploy S6/S7 dengan nilai di atas ([`OPERATIONS.md` §6](paper-trading/OPERATIONS.md#6-deploy-s6s7-sebelum-hari-ke-7)) | semua (deploy) |
| Setelah hari ke-14 (mulai Sab 2 Jan 2027) | `TA_ENABLED=true` dan `RESEARCH_OUTCOMES_ENABLED=true` | `analysis` |
| 72 jam kemudian (paling cepat Sel 5 Jan 2027) | `RISK_ENABLED=true` | `analysis` |
| Setelah 18 Jan 2027 (uji selesai) | `NOTIFY_ORCHESTRATOR_ENABLED=true` dan `ALERT_ORCHESTRATOR_MODE=shadow` | `notifier`, `analysis` |
| Sesudahnya | Universe: `UNIVERSE_ENABLED=true` | `ingestor`, `analysis`, `bot` |
| Setelah Anda meninjau contoh `/contoh` minimal 3 hari | Push per jenis pesan: tambahkan jenis itu ke `NOTIFY_PUSH_KINDS` | `notifier` |
| Bila syaratnya terpenuhi (§7.1) | `INTEL_JETSTREAM_ENABLED` (bandwidth sudah diukur), `INTEL_LLM_ENABLED` (key sudah dirotasi), `BOT_NL_LLM_FALLBACK` (bila Anda mau; key sudah dirotasi) | `news`, `bot` |

- Mengubah saklar: ubah `.env`, lalu `docker compose up -d <service>`. Kode paper trading yang dibekukan tidak
  tersentuh (hash `d5fac447…`). Nilai di `.env` hanya sampai ke service bila `compose.yaml` meneruskannya.
- Scanner peluang (`OPPORTUNITY_ENABLED`) belum dijadwalkan. Scanner butuh `TA_ENABLED=true`.
- Alasan urutan: orchestrator menyentuh jalur pengiriman laporan paper trading (kriteria H6: 0 pesan ganda, laporan
  harian terkirim ≥ 28 dari 30 hari), dan universe me-restart stream ingestor (kriteria H4: candle 1m lengkap
  ≥ 99,5%). Mesin TA dan agen risiko hanya menulis baris, dan selama orchestrator mati request-nya tidak terkirim.
- Perbaikan alert pasar R1, R2, R3, R4, R7, R8, dan R11 tidak punya saklar, dan R14 menyala secara default
  (`INGEST_REPAIRED_EVENTS=true`). Semuanya aktif sejak deploy 23 Des, sebelum evaluasi alert hari 8–14
  ([`ARCHITECTURE.md`](ARCHITECTURE.md#perbaikan-cacat-alert-des-2026-611a432)). Urutan ini menunggu
  konfirmasi Anda (§7.1 butir 2).

### 6.2 Sebelum push dinyalakan

Kriteria ini hanya bisa dipenuhi dengan data produksi, waktu, atau input Anda
([`VALIDATION_REPORT.md` §4](upgrade/VALIDATION_REPORT.md#4-yang-tidak-bisa-dipenuhi-di-pc-dev-saja)):

- replay 7 hari alert dan notifikasi produksi dengan `notify-replay`: P1 ≤ 6 per jam, P2 hanya lewat digest. Datanya
  dari laptop: query di
  [`REPOSITORY_AUDIT.md` §14](upgrade/REPOSITORY_AUDIT.md#14-data-production-yang-perlu-diambil-dari-laptop) atau dump
  harian;
- tinjauan `/contoh` minimal 3 hari per jenis pesan;
- `risk-replay --days 30` atas candle produksi, ditinjau Anda, sebelum `risk_level_changed` di-push;
- label Q4 dan key Gemini yang sudah dirotasi sebelum label Gemini dipakai;
- E2E dengan bot dev: balasan ≤ 3 detik, P0 tetap terkirim saat jam tenang;
- soak 72 jam dengan push aktif (Phase 7).

Catatan dari M1–M3 untuk M4 sudah diterapkan: balasan perintah tidak pernah ditahan atau digabung ke digest, pesan
bertombol dikirim langsung, dan dedupe memakai ID event yang sama dengan balasan yang diterbitkan ulang.

## 7. Jadwal dan tindakan yang menunggu

### 7.1 Keputusan yang menunggu Anda

1. ~~**Izin commit dan push.**~~ Diberikan; di-push 17 Des 2026 ke `origin/master` (`611a432` kode, `313f7dc`
   dokumentasi). Kode itu belum di-deploy ke laptop.
2. **Isi deploy sebelum hari ke-7.** Semua service backend memakai satu image (`crypto-intel/backend:local`), dan
   `deploy.sh` membangun ulang image itu lalu membuat ulang container setiap service yang memakainya. Deploy Rab
   23 Des karena itu membawa semua kode sekaligus, bukan hanya S6/S7:
   - perbaikan alert pasar R1–R4, R7, R8, dan R11 (detektor v3, gate v2) yang tidak punya saklar, dan R14 yang
     menyala secara default. Semuanya aktif sebelum evaluasi alert hari 8–14 (26 Des – 1 Jan), jadi evaluasi itu
     hanya menilai versi baru;
   - kode pengiriman baru M4 dalam mode kill switch (`NOTIFY_ORCHESTRATOR_ENABLED=false`): 32 jenis pesan lama dan
     balasan perintah lewat jalur yang sama dengan sebelum M4 (diuji), dan jenis pesan baru hanya disimpan.
     Laporan E 07:00 dan `/status` tidak berubah selama orchestrator mati.

   Spesifikasi kerja M4–M11 (di luar repository) merencanakan deploy 23 Des yang hanya me-restart `news` dan `paper`,
   lalu integrasi M4 dan perbaikan alert setelah hari ke-14 (paling cepat Sab 2 Jan 2027). Alasannya: perbaikan alert
   mengubah perilaku alert dan tidak boleh masuk di tengah jendela evaluasi hari 8–14, dan M4 menyentuh jalur kirim
   laporan paper trading (kriteria H6, §6.1). Dengan deploy 23 Des, kode pengiriman baru berjalan selama sisa uji
   dalam mode kill switch. Konfirmasi bahwa deploy 23 Des boleh membawa semuanya. Bila Anda memilih urutan semula,
   cara deploy terpisah itu belum dibuat dan belum diuji.

   Pilihan yang lebih aman: deploy **sebelum T0** (paling lambat Jum 18 Des sebelum `paper-create`, `paper-select`,
   dan `paper-freeze`). Hash kode beku tetap `d5fac447…`, jadi pra-registrasi tidak berubah, dan uji 30 hari berjalan
   tanpa deploy di tengahnya. Masalah deploy, bila ada, muncul sebelum uji mulai.
3. **9 kategori berita** yang diusulkan ([`OPERATIONS.md` §8](paper-trading/OPERATIONS.md#8-label-berita-untuk-q4)):
   setujui atau ubah.
4. **Label 50–100 judul berita untuk Q4** (sekitar 30 menit), setelah S6 mengumpulkan berita beberapa hari dan
   sebelum 18 Jan 2027; usulannya 2–16 Jan. Ekspor dan isi CSV:
   [`OPERATIONS.md` §8](paper-trading/OPERATIONS.md#8-label-berita-untuk-q4). Di hari 30, `paper-report --labels`
   mengukur Q4 dari file itu. Tanpa label, Q4 tertulis "tidak terukur".
5. **Ukur bandwidth Jetstream** selama 1 jam di jaringan laptop sebelum `INTEL_JETSTREAM_ENABLED=true`. Perkiraannya
   4–5 GB per hari dan belum pernah diukur.
6. **Rotasi key Gemini** sebelum `INTEL_LLM_ENABLED=true` atau `BOT_NL_LLM_FALLBACK=true`, karena key lama pernah
   ditempel di chat. Batasi key baru ke Generative Language API. Untuk `BOT_NL_LLM_FALLBACK=true`, `compose.yaml`
   juga harus meneruskan `GEMINI_API_KEY` ke service `bot`; sekarang key itu hanya diteruskan ke `news`.
7. **Jadwal menyalakan saklar M4–M11** (usulan di §6.1): setujui atau ubah.

### 7.2 Jadwal

| Kapan | Siapa | Tindakan |
|---|---|---|
| Sekarang | Anda | Kabari commit yang berjalan di laptop (pesan "✅ Deploy … selesai" 12 Des, atau `git log -1 --oneline`), dan apakah versi paper trading 14 Des sudah di-deploy |
| Sekarang | Anda | ~~Keputusan 1 di §7.1: izin commit dan push~~ Diberikan; di-push 17 Des 2026. Keputusan 2 di §7.1: isi dan waktu deploy (sebaiknya sebelum T0, paling lambat Jum 18 Des; bila tidak, Rab 23 Des) |
| Sekarang | Anda | Jawab apakah perlu latihan uji pemulihan sebelum T0 (ditanyakan 14 Des) |
| Paling lambat Jum 18 Des sekitar 07:00 WIB | Anda, di laptop | Deploy versi paper trading bila belum, lalu `paper-create`, `paper-select`, `paper-freeze` ([`OPERATIONS.md` §1](paper-trading/OPERATIONS.md#1-sebelum-mulai-hari-0)) |
| Sab 19 Des 07:00 WIB | laptop | T0 uji paper trading; selesai Sen 18 Jan 2027 07:00 WIB |
| Rab 23 Des sekitar 13:00 WIB | Anda, di laptop | Bila belum di-deploy sebelum T0, setelah keputusan 2: deploy S6/S7, cek sumber berita, lalu `fng-backfill` ([`OPERATIONS.md` §6](paper-trading/OPERATIONS.md#6-deploy-s6s7-sebelum-hari-ke-7)) |
| Kam 24 Des 07:05 WIB | Anda | Laporan harian memuat baris berita, Fear & Greed, dan risiko utama |
| 26 Des – 1 Jan (hari 8–14) | sistem | Kualitas alert pasar disimpan tiap hari (S7) |
| Sebelum Sab 2 Jan 2027 | Anda | Keputusan 7 di §7.1: jadwal menyalakan saklar |
| Mulai Sab 2 Jan 2027 | Anda dan asisten | Bila jadwal disetujui: `TA_ENABLED` dan `RESEARCH_OUTCOMES_ENABLED`; 72 jam kemudian `RISK_ENABLED` (§6.1) |
| Hari 22–29 (9–16 Jan 2027) | Anda dan asisten | Uji pemulihan terjadwal ([`IMPLEMENTATION_PLAN.md` §4](paper-trading/IMPLEMENTATION_PLAN.md#4-uji-pemulihan)) |
| 2–16 Jan 2027, sebelum laporan akhir 18 Jan | Anda | Keputusan 3 dan 4 di §7.1: 9 kategori berita dan label Q4 |
| Sen 18 Jan 2027 | sistem, asisten | Run ditutup; `paper-report --labels` (Q4) dan analisis laporan akhir ([`OPERATIONS.md` §3](paper-trading/OPERATIONS.md#3-hari-30)) |
| Setelah 18 Jan 2027 | Anda dan asisten | Orchestrator dalam shadow, lalu universe; tinjau `/contoh` minimal 3 hari sebelum push per jenis (§6.1) |
| Mulai 26 Des | asisten atau Anda | `signals-report --days 14`: paper trading sinyal v1, 14 hari setelah deploy 12 Des. Sinyal tetap tidak dikirim |
| Setelah evaluasi alert hari 8–14 | asisten atau Anda | Tinjau tabel `alerts`, kalibrasi ambang, baru setel `ALERT_SHADOW_MODE=false` |
| Kapan saja | Anda | Keputusan 5 dan 6 di §7.1 (bandwidth Jetstream, rotasi key Gemini); fee Ajaib dari rincian 1 order beli dan 1 order jual; cabut token GitHub lama; izin cron riset mingguan (`schedule-research.sh`) |
| Kapan saja | Anda | Bila belum: simpan `BACKUP_ENCRYPTION_PASSPHRASE` dari `.env` laptop di password manager; catat posisi nyata di portofolio `utama` (`/beli ... qty=... waktu=...`), karena agen risiko M7 hanya menilai portofolio itu; pastikan mesin VPS dan token bot di `.env`-nya (§3), lalu hentikan `news` di salah satu mesin |

## 8. Peta dokumen

| Dokumen | Isi |
|---|---|
| [`ARCHITECTURE.md`](ARCHITECTURE.md) | Service, alur data, cara kerja tiap fitur, saklar M4–M11 |
| [`DATABASE.md`](DATABASE.md) | Tabel, retensi, migrasi |
| [`DEPLOYMENT.md`](DEPLOYMENT.md) | Pemasangan, Telegram, deploy dan rollback, 24/7 di laptop dan WSL |
| [`BACKUP.md`](BACKUP.md) | Backup, kunci enkripsi, pemulihan |
| [`BOT.md`](BOT.md) | Perintah Telegram (termasuk `/contoh` dan `/watchlist`), aturan keamanan, konflik token |
| [`PORTFOLIO.md`](PORTFOLIO.md) | Perintah portofolio, cara angka dibaca, perhitungan, nilai pasar, risiko posisi, `/detail` lengkap, laporan C |
| [`paper-trading/`](paper-trading/BLUEPRINT.md) | Uji paper trading 30 hari: audit, blueprint, rencana, cara menjalankan (termasuk S6/S7 dan label berita), pra-registrasi, bukti backtest |
| [`SIGNALS.md`](SIGNALS.md) | Aturan BELI/JUAL v1, biaya, uji 12 bulan, paper trading; mesin TA M5 dan riset M6 |
| [`TESTING.md`](TESTING.md) | Jenis test dan hasil fase awal |
| [`upgrade/IMPLEMENTATION_PLAN.md`](upgrade/IMPLEMENTATION_PLAN.md) | Milestone M0–M11, kriteria lulus, keputusan, status |
| [`upgrade/PHASE5_WORKLOG.md`](upgrade/PHASE5_WORKLOG.md) | Yang sudah dikerjakan per milestone, beserta bukti dan temuan |
| [`upgrade/VALIDATION_REPORT.md`](upgrade/VALIDATION_REPORT.md) | Validasi Phase 6: yang sudah diuji di PC dev dan yang masih butuh data produksi atau input Anda |
| [`upgrade/TELEGRAM_COMMAND_DESIGN.md`](upgrade/TELEGRAM_COMMAND_DESIGN.md) | Rancangan semua perintah, parser bahasa Indonesia, template pesan |
| [`upgrade/DATABASE_DESIGN.md`](upgrade/DATABASE_DESIGN.md) | Rancangan tabel portofolio dan berikutnya, aturan akuntansi, urutan migrasi |
| [`upgrade/AGENT_DESIGN.md`](upgrade/AGENT_DESIGN.md), [`upgrade/DATA_FLOW.md`](upgrade/DATA_FLOW.md), [`upgrade/SYSTEM_ARCHITECTURE.md`](upgrade/SYSTEM_ARCHITECTURE.md) | Rancangan agen, alur data, arsitektur target |
| [`upgrade/REPOSITORY_AUDIT.md`](upgrade/REPOSITORY_AUDIT.md), [`upgrade/CRYPTO_PLATFORM_GAP_ANALYSIS.md`](upgrade/CRYPTO_PLATFORM_GAP_ANALYSIS.md), [`upgrade/GITHUB_RESEARCH_REPORT.md`](upgrade/GITHUB_RESEARCH_REPORT.md) | Audit, gap, dan riset yang mendasari rencana |
| [`blueprint/`](blueprint/) | Blueprint awal dan worklog Fase 0–1 (riwayat) |

## 9. Peta kode

```
backend/app/
  core/          config, logging, bus (Redis Streams), lifecycle, clock, events, db, redis, heartbeat,
                 resilience/ (backoff, circuit breaker, rate limiter, watchdog)
  connectors/    binance (REST + WebSocket), indodax, okx, coingecko
  market/        candle, sync (backfill + perbaikan lubang), order book, cek silang harga
  analysis/      alert #2 pergerakan harga dan #3 anomali volume (detector, gate, engine)
  ta/            indikator (EMA, RSI, ADX), aturan sinyal v1, biaya dan fill, loop live (signal_runner);
                 M5: frame, candles20 (20 pola), levels, regime, context, mtf, engine_core, runner
  research/      statistik (Wilson, binomial, Benjamini-Hochberg), backtest, laporan, perintah CLI;
                 M6: binance_vision, events, walkforward, outcomes, es_repro, runner
  intel/         S6/M9/M10: feeds, normalize, dedupe, classify, confirm, reaction, route, gdelt, bi_html, ojk_html,
                 labels, queries, publish, runner, jetstream, mentions, baseline, fear_greed, divergence, stream,
                 community
  orchestrator/  M4: policy, quiet, state, decide, digest, replay, holdings, release, samples
  risk/          S7/M7: metrics, stress, gate, checklist, levels, scenarios, report, runner, detail
  universe/      M8: filters, discovery, watchlist, runner, commands (/watchlist)
  opportunity/   M8: scanner, grade, runner
  llm/           M9/M11: gemini, budget, schemas, privacy, news_batch, nl_parse
  telegram/      pesan masuk: parse, router (allowlist, batas laju, perintah), poller, guard (kunci, 409), status
  portfolio/     angka Indonesia, parser perintah dan kalimat, akuntansi (ledger), store, perintah bot,
                 harga IDX/BUSD dan kurs USDT/IDR, valuasi
  paper/         paper trading 30 hari: config (hash), accounts (fill, biaya), prices, features, strategy,
                 engine, store, runs, universe (pemilihan aset), metrics, report, verify, backtest, commands,
                 observations (S7)
  notifier/      klien Telegram, template (termasuk analysis_templates A–D), outbox, health monitor, laporan
                 harian, laporan C dan E v2, pantau backup, salinan offsite
  services/      ingestor, analysis, notifier, bot, news, paper (idle hanya untuk test)
  models/ repositories/ schemas/
  cli.py         daftar perintah di docstring modul: operasi, sinyal, paper-*, news-*, notify-*, ta-*, research,
                 risk-*, universe-discover, opportunity-replay, llm-usage
backend/alembic/versions/   0001 foundation … 0007 price checks, 0008 signals, 0009 telegram inbound,
                            0010 portfolio ledger, 0011 valuation, 0012 paper trading, 0013 intel shadow,
                            0014 orchestrator, 0015 ta patterns, 0016 research, 0017 risk,
                            0018 opportunities, 0019 intel
backend/tests/{unit,integration}/
config/watchlist.yaml       aset dan market yang dipantau
config/feeds.yaml           sumber berita dan query GDELT (S6 aktif, M9 mati)
config/asset_aliases.yaml   nama dan alias aset, exchange, istilah kripto untuk berita dan Bluesky
config/universe.yaml        aturan filter universe (stablecoin, token saham, sufiks token leverage)
infrastructure/             backup/ (image backup), db/ (init role database), scripts/ (operasi, deploy, uji,
                            research-weekly.sh, schedule-research.sh)
```

Pola menambah fitur:

- Pesan keluar lewat `request_notification(...)` ke stream `alerts.outbox`. Jenis baru ditambah di
  `NotificationKind`, renderer-nya di `notifier/templates.py`.
- Balasan perintah: `category=reply`, `reply_to_message_id`, `expires_at`, dan ID event dari `reply_event_id`.
- Sumber data baru: tulis heartbeat Redis `src:<nama>` (field `ts`) dan daftarkan namanya di
  `NOTIFY_MONITORED_SOURCES`.
- Loop baru di service wajib mendaftar ke watchdog (`ctx.watchdog.register` dan `beat`).
- Tabel baru: migrasi ditulis manual (autogenerate tidak mengenali objek TimescaleDB) dan wajib punya
  `downgrade`. Tambahkan nama tabel ke `APP_TABLES` di `tests/integration/conftest.py`.
- Service baru: tambahkan di `compose.yaml` dan di default `NOTIFY_MONITORED_SERVICES` (`app/core/config.py`).

## 10. Perintah yang sering dipakai

| Tujuan | Perintah |
|---|---|
| Status stack | `bash infrastructure/scripts/status.sh` |
| Data pasar dan lubang candle | `bash infrastructure/scripts/market-status.sh` |
| Log satu service | `docker compose logs -f --tail 100 bot` |
| Status sistem dari HP | kirim `/status` ke bot |
| Pesan uji Telegram | `docker compose run --rm --no-deps notifier python -m app.cli send-test-message` |
| Cari chat ID | `docker compose stop bot`, lalu `docker compose run --rm --no-deps notifier python -m app.cli telegram-chats`, lalu `docker compose start bot` |
| Update Telegram terakhir | `docker compose exec -T timescaledb psql -U postgres -d crypto_intel -c "SELECT update_id, status, result->>'reason' AS reason, received_at FROM telegram_updates ORDER BY update_id DESC LIMIT 10"` |
| Backup sekarang dan statusnya | `bash infrastructure/scripts/backup-now.sh full`, lalu `docker compose run --rm --no-deps notifier python -m app.cli backup-status` |
| Paper trading sinyal | `docker compose run --rm --no-deps analysis python -m app.cli signals-report` |
| Uji ulang sinyal 12 bulan | `docker compose run --rm --no-deps analysis python -m app.cli signals-backtest --save --detail` |
| Ambil sumber berita sekarang (S6) | `docker compose run --rm --no-deps news python -m app.cli news-poll-once` (keluar 1 bila ada sumber gagal) |
| Observasi risiko paper satu hari (S7) | `docker compose run --rm --no-deps -T paper python -m app.cli paper-observe --kind risk [--date YYYY-MM-DD]` |
| Contoh pesan shadow | `/contoh` di Telegram, atau `docker compose run --rm --no-deps notifier python -m app.cli notify-samples --kind risk_level_changed` |
| Pemakaian Gemini | `docker compose run --rm --no-deps news python -m app.cli llm-usage --days 7` |
| Deploy versi baru | `bash infrastructure/scripts/deploy.sh` ([`DEPLOYMENT.md`](DEPLOYMENT.md#memperbarui-ke-versi-baru)) |
| Ubah watchlist | edit `config/watchlist.yaml`, lalu `docker compose run --rm migrate` dan `docker compose restart ingestor analysis` |
| Uji alert service mati dan pulih | `bash infrastructure/scripts/alert-smoke.sh` (mengirim 2 pesan nyata) |
| Uji pemulihan (stop, crash, restart Redis) | `sudo bash infrastructure/scripts/recovery-smoke.sh` |
| Alert pasar terakhir | `docker compose exec -T timescaledb psql -U postgres -d crypto_intel -c "SELECT created_at, asset, kind, timeframe, severity, status, suppression_reason FROM alerts ORDER BY created_at DESC LIMIT 20"` |

## 11. Jebakan yang sudah ditemui

Umum:

- Satu token untuk satu `bot` yang berjalan (§3). `telegram-chats` juga membaca pesan masuk, jadi hentikan
  `bot` dulu.
- `compose.yaml` mengunci nama project `crypto-intel` dan tag image `crypto-intel/*:local`. Jangan menjalankan
  stack dari clone kedua di mesin produksi. `compose.test.yaml` aman karena memakai project dan image sendiri.
- Telegram memulai ulang `update_id` dari angka acak setelah seminggu sepi. Jangan menambah filter yang membuang
  update di bawah offset ([`PHASE5_WORKLOG.md`](upgrade/PHASE5_WORKLOG.md#m1-telegram-masuk-10-des-2026-pc-dev)).
- Nomor migrasi bergeser karena `0008_signals` dan paper trading (`0012`, `0013`): M4 = `0014`, dan seterusnya
  ([`DATABASE_DESIGN.md` §10](upgrade/DATABASE_DESIGN.md#10-urutan-migrasi)). Setiap migrasi didahului backup
  otomatis (`backup-premigrate`).
- Kunci idempotensi transaksi portofolio adalah `tg:<chat_id>:<message_id>`. Jangan diganti `update_id`
  (alasan di atas).
- `ruff check --fix --select <sebagian aturan>` bersama `RUF100` menghapus komentar `noqa` yang masih dipakai
  aturan lain. Jalankan `ruff check` dengan konfigurasi project saja.
- Deploy tidak di-rollback otomatis setelah skema database berubah.
- `.env` harus berakhiran baris LF. `init_env.py` sudah menulis LF.
- Redis uji memakai DB 15 dan database uji berakhiran `_test`. Fixture menolak berjalan di tempat lain.
- Lint: panjang baris 110. Aturan `TC` sengaja tidak dipakai karena SQLAlchemy dan pydantic butuh import saat
  runtime.
- Pesan "CRYPTO INTEL AKTIF" dikirim setiap notifier start, maksimal sekali per 10 menit.
- Healthcheck database lewat TCP, bukan socket, supaya `migrate` tidak jalan saat server init sementara masih
  hidup.

M4–M11:

- Saklar di `.env` hanya sampai ke service bila `compose.yaml` meneruskannya (`KUNCI: ${KUNCI:-default}`). Kunci yang
  tidak diteruskan memakai default di `app/core/config.py`.
- Jangan mengubah 11 modul beku selama uji paper trading, juga untuk perbaikan kecil. Kode baru memanggil fungsi
  publiknya saja; `test_frozen_code_guard.py` gagal bila hash kode berubah.
- Nama CHECK di migrasi `0001`–`0013` tersimpan dengan prefix ganda. Migrasi baru memakai `op.f("ck_<tabel>_<nama>")`
  ([`DATABASE.md`](DATABASE.md#migrasi)).
- Container `read_only`: perintah CLI tidak bisa menulis file di dalam container. `news-label-export` menulis CSV ke
  stdout, sedangkan `news-label-score -` dan `paper-report --labels -` membaca label dari stdin. Jalankan dengan
  `docker compose run --rm --no-deps -T` dan `>` atau `<` di host
  ([`OPERATIONS.md` §8](paper-trading/OPERATIONS.md#8-label-berita-untuk-q4)). `news-label-score --json FILE` masih
  butuh bind mount yang bisa ditulis.
- Test yang membaca file di `config/` harus mencari di repo dan di `/app/config`, karena container test memasang
  folder itu di sana.
- CoinDesk, Cointelegraph, dan Decrypt diblokir di PC dev; parsernya diuji dengan rekaman. GDELT menjawab HTTP 429
  bila jeda antar-request kurang dari 5 detik.

Data pasar:

- Candle bisa berakhir lebih awal dari periodenya (contoh BTCUSDT 1d, 2018-02-08). Disimpan apa adanya
  (`is_complete=False`).
- Indodax membatasi rentang waktu per respons (9 hari untuk 1m–15m, 27 hari untuk 1h). Jendela request harus di
  bawah `MAX_SPAN_MS`.
- Kolom `quote_volume`, `trades`, dan `taker_buy_*` NULL untuk candle Indodax.
- `NOTIFY_MONITORED_SOURCES` harus sesuai sumber yang benar-benar jalan. Sumber tanpa heartbeat memicu alert
  "DATA SOURCE FAILURE".
- Alert sumber data dikirim sekitar 2,5 menit setelah candle 1m terakhir, dan ditahan saat ingestor sendiri mati.

Windows dan WSL (PC dev):

- Kutip bertingkat PowerShell → WSL → bash sering gagal. Taruh logika di file `.sh`.
- Docker di WSL PC dev hanya bisa dipakai root (`wsl -d Ubuntu-24.04 -u root -- bash skrip.sh`). User biasa mendapat
  `permission denied` pada `/var/run/docker.sock`, dan file log lama di `/tmp` milik root tidak bisa ditimpa.
- 24/7 di WSL butuh `%USERPROFILE%\.wslconfig` dengan `instanceIdleTimeout=-1` dan `vmIdleTimeout=-1`.
- Di jaringan Fortinet sebagian besar domain kripto dicegat. Jangan melewati kontrol itu; pakai jaringan lain.

## 12. Prompt untuk asisten AI

Salin ke sesi baru:

> Saya melanjutkan project `crypto-trading-platform`. Baca `docs/HANDOFF.md`, `docs/upgrade/IMPLEMENTATION_PLAN.md`,
> `docs/upgrade/PHASE5_WORKLOG.md`, `docs/upgrade/AGENT_DESIGN.md` (§10), dan `docs/upgrade/DATABASE_DESIGN.md`.
> Lanjutkan uji paper trading 30 hari sesuai §6 HANDOFF dan docs/paper-trading/. Balas dalam bahasa Indonesia yang lugas. Jangan
> commit atau push tanpa saya minta, dan jangan mengubah laptop produksi tanpa persetujuan. Jangan mengarang
> data atau klaim akurasi. Setiap perubahan harus punya test; jalankan ruff, mypy, dan test container sebelum
> melapor selesai.

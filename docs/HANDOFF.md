# Handoff: status pekerjaan dan cara melanjutkan

Dokumen ini cukup untuk melanjutkan di mesin lain, misalnya VPS, tanpa riwayat chat. Terakhir diperbarui
**10 Des 2026** setelah M2 (ledger portofolio) dan M3 (harga dan valuasi), yang dikerjakan sesudah commit
`8495edd`.

Urutan baca: status (§2), mesin dan bot (§3), menyiapkan VPS (§4), lalu pekerjaan berikutnya (§6).

## 1. Tujuan dan aturan

Tujuan akhir: asisten kripto pribadi di Telegram yang memantau pasar, mengingat portofolio, dan membantu
mengelola risiko. Transaksi tetap Anda lakukan sendiri di Ajaib.

| Aturan | Isi |
|---|---|
| Hanya informasi | Tidak mengeksekusi transaksi dan tidak menyimpan API key exchange |
| Antarmuka | Telegram saja, chat pribadi `248936256` |
| Tanpa biaya | Hanya sumber data gratis. Gemini hanya meringkas judul berita, dengan kuota hemat. Gemini untuk membaca kalimat bebas: mati |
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

## 2. Status per 14 Des 2026

| Pekerjaan | Status | Commit | Rincian |
|---|---|---|---|
| Fase 0–1: runtime service, candle Binance dan Indodax, order book, cek silang OKX dan CoinGecko, notifikasi Telegram, alert pasar #2 dan #3 dalam shadow mode | Konstruksi selesai, berjalan di laptop produksi. Uji stabilitas 72 jam selesai 12 Des 03:22 WIB | `762f60c` … `67df851` | [`blueprint/03-phase1-worklog.md`](blueprint/03-phase1-worklog.md) |
| Upgrade Phase 1–4: audit, riset, gap analysis, rancangan | Selesai, disetujui | `23f678d` | [`upgrade/`](upgrade/) |
| M0 fondasi: backup dan uji restore, health check tahan tidur, `deploy.sh` | Selesai, di-push | `a9561db` | [`BACKUP.md`](BACKUP.md), [`DEPLOYMENT.md`](DEPLOYMENT.md) |
| Service `news`: ringkasan berita, dicek tiap 15 menit | Dibuat di luar sesi, lalu diperbaiki. Mati secara default sejak paper trading (`NEWS_DIGEST_ENABLED`, belum di-commit) | `5649059`, `e52c85e` | [`ARCHITECTURE.md`](ARCHITECTURE.md#pesan-berita-service-news) |
| Sinyal BELI/JUAL v1 di kode (sebagian M5–M6) | Selesai. Gagal aturan klaim, jadi hanya dicatat sebagai paper trading dan tidak dikirim | `66e26c0`, `73d6519` | [`SIGNALS.md`](SIGNALS.md) |
| M1 perintah Telegram: `/status`, `/help` | Selesai, di-push. Uji dengan bot dev sungguhan belum | `4b2b30d`, `29fcec6` | [`BOT.md`](BOT.md) |
| M2 ledger portofolio: `/beli`, `/jual`, `/lengkapi`, `/hapus_transaksi`, `/riwayat`, `/modal`, `/catat`, tombol Batalkan dan Konfirmasi | Selesai, di-push. Uji dengan bot dev sungguhan belum | `2337f2d`, `3ed74c7` | [`PORTFOLIO.md`](PORTFOLIO.md) |
| M3 harga dan valuasi: `/portfolio`, `/profit`, `/detail`; perbaikan R5, R6, R10, R12, R13 | Inti selesai, di-push. Ditunda: pasangan IDR Binance, Indodax `ticker_all`, JISDOR, snapshot terjadwal | `4003c5d`, `2337f2d` | [`PORTFOLIO.md`](PORTFOLIO.md#nilai-pasar-m3) |
| **Paper trading 30 hari** (permintaan 14 Des 2026): engine, 7 akun, keputusan tiap 4 jam, laporan, pemeriksaan ulang, backtest | **Dibangun di PC dev (tahap S1–S5); menunggu izin commit, deploy, dan T0** | belum di-commit | [`paper-trading/`](paper-trading/IMPLEMENTATION_PLAN.md), §6 |
| M4 Notification Orchestrator | Ditunda: uji paper trading didahulukan (keputusan #9, 14 Des 2026) | - | §6.2 |
| M5–M11 | Belum, kecuali sinyal v1 di atas | - | [`IMPLEMENTATION_PLAN.md` §2](upgrade/IMPLEMENTATION_PLAN.md#2-milestone) |

Semua pekerjaan sesudah `67df851` belum dipastikan berjalan di laptop produksi. Deploy dijadwalkan 12 Des 2026
03:30 WIB (§3 dan §7); hasilnya belum dikonfirmasi pengguna.

Angka terakhir:

- Test per 14 Des, termasuk paper trading yang belum di-commit: 922 unit test lokal dan 1.044 test container lulus;
  ruff dan mypy strict (124 file) bersih ([verifikasi](paper-trading/evidence/verification-2026-12-14.md)).
- Uji 12 bulan sinyal v1: rata-rata −72,6% per aset bila setiap sinyal diikuti, dibanding −43,9% bila dibeli
  lalu ditahan. 0 dari 36 uji lolos aturan klaim.
- Catatan kerja lengkap beserta bukti: [`upgrade/PHASE5_WORKLOG.md`](upgrade/PHASE5_WORKLOG.md).

## 3. Mesin dan bot

| Mesin | Peran | Bot (token di `.env`) | Keadaan 10 Des 2026 |
|---|---|---|---|
| Laptop Lenovo Z480, Linux Mint | Produksi 24/7 | @cnyocrypto_bot (token produksi) | Menjalankan stack `67df851` (skema `0007`). Deploy versi baru dijadwalkan 12 Des 03:30 WIB, bila `schedule-deploy.sh` sudah dijalankan |
| PC Windows + WSL2 Ubuntu 24.04 | Development | @edwinfebrianto66crypto_bot (token dev) | Semua container mati, database dev di skema `0008`. Jaringannya memakai firewall Fortinet: banyak domain kripto diblokir dan TLS ke `cnyopanda.my.id` dicegat |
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

### Laptop produksi: sebelum 12 Des 03:30 WIB

```bash
cd ~/crypto-trading-platform
git pull --ff-only
bash infrastructure/scripts/schedule-deploy.sh      # jadwal default: 2026-12-12 03:30 WIB
```

- Baris `running now` di output harus menunjukkan commit yang sedang berjalan (`67df851`, kecuali Anda pernah
  deploy versi lain). Bila salah, jalankan ulang dengan `--rollback 67df851`.
- Menjalankan `schedule-deploy.sh` lagi aman: baris cron diganti, dan target rollback yang sudah tercatat tetap
  dipakai.
- Deploy membawa migrasi `0008`–`0011`. Sebelumnya `deploy.sh` membuat dump penuh, lalu `migrate` membuat
  backup pra-migrasi. Dump penuh itu sekaligus backup pra-aktivasi portofolio. Setelah skema berubah tidak ada
  rollback otomatis; ikuti [`DEPLOYMENT.md`](DEPLOYMENT.md#bila-deploy-gagal).
- Laptop harus menyala dan tidak tidur pada jam itu. Deploy yang terlambat lebih dari 6 jam dibatalkan.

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
docker compose up -d --build                    # backup pra-migrasi, migrasi 0001–0011, semua service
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
.venv/bin/python -m mypy                       # strict; 124 file per 14 Des
.venv/bin/python -m pytest -q                  # unit; 922 lulus per 14 Des
cd ..
docker compose -f compose.test.yaml run --rm --build tests   # unit + integration; 1.044 lulus per 14 Des
docker compose -f compose.test.yaml down -v
```

CI di GitHub menjalankan pemeriksaan yang sama pada setiap push, ditambah `pip-audit`, build image, dan
pemeriksaan skrip shell. Hasilnya ada di tab Actions.

## 6. Pekerjaan berikutnya: uji paper trading 30 hari

Rancangan, rencana, dan cara menjalankan: [`paper-trading/`](paper-trading/BLUEPRINT.md),
[`IMPLEMENTATION_PLAN.md`](paper-trading/IMPLEMENTATION_PLAN.md#status),
[`OPERATIONS.md`](paper-trading/OPERATIONS.md), [`PREREGISTRATION.md`](paper-trading/PREREGISTRATION.md).

1. Izin pengguna untuk commit dan push (brief melarang commit otomatis).
2. Deploy di laptop, lalu `paper-create`, `paper-select` (24 jam sebelum T0), dan `paper-freeze`
   ([`OPERATIONS.md` §1](paper-trading/OPERATIONS.md#1-sebelum-mulai-hari-0)). Rencana T0: Sabtu 19 Des 2026 07:00 WIB.
3. Selama uji: jangan mengubah 11 modul di `RunConfig.frozen_modules` (`backend/app/paper/config.py` dan seterusnya,
   [`OPERATIONS.md` §2](paper-trading/OPERATIONS.md#2-selama-uji)) tanpa `paper-accept-code`. Kerjakan tahap observasi
   S6 (berita berkategori, Fear & Greed, Bluesky) dan S7 (risiko dan skenario) di modul lain; laporan (`report.py`) dan
   template boleh diubah.
4. Hari 30: `paper-report`, lalu lengkapi analisis laporan akhir.

### 6.2 Sesudah itu: M4 Notification Orchestrator

Isi dan kriteria lulus: [`IMPLEMENTATION_PLAN.md` §3 M4](upgrade/IMPLEMENTATION_PLAN.md#m4-notification-orchestrator).
Rancangan: [`AGENT_DESIGN.md` §10](upgrade/AGENT_DESIGN.md#10-notification-orchestrator),
[`CRYPTO_PLATFORM_GAP_ANALYSIS.md` §4.2](upgrade/CRYPTO_PLATFORM_GAP_ANALYSIS.md#42-notification-orchestrator-dan-template-11-12),
dan [`DATABASE_DESIGN.md` §8](upgrade/DATABASE_DESIGN.md#8-orchestrator-perluasan-notifications).

Ringkasnya:

- Modul `app/orchestrator` di antara produsen pesan dan pengiriman: prioritas P0–P3, dedupe, korelasi lintas
  timeframe, digest, jam tenang 23:00–06:00 WIB untuk P2/P3, anggaran pesan per jam.
- P0 selalu terkirim, juga saat jam tenang dan saat anggaran habis. P1 untuk aset yang dipegang tetap dikirim
  saat jam tenang (keputusan #5). Posisi yang dipegang ada di `portfolio_positions` (`status = 'open'`,
  portofolio `utama`).
- Template E (laporan sistem) dipisah dari pesan analisis; laporan C pukul 07:00.
- Migrasi `0014_orchestrator`: kolom baru `notifications`, CHECK baru, prioritas untuk baris lama.
- Perbaikan R1, R2, R4, R7, R8, R11
  ([`CRYPTO_PLATFORM_GAP_ANALYSIS.md` §5](upgrade/CRYPTO_PLATFORM_GAP_ANALYSIS.md#5-cacat-yang-ada-dan-tempat-perbaikannya)).
- Kriteria lulus: replay 7 hari alert produksi dari laptop sesuai target (P1 ≤ 6/jam, P2 lewat digest), satu
  pergerakan lintas 3 timeframe = 1 pesan, request yang sama dua kali = 1 pesan, P0 tetap terkirim.

Replay 7 hari butuh data tabel `alerts` dan `notifications` dari laptop produksi. Minta pengguna menjalankan
query di [`REPOSITORY_AUDIT.md` §14](upgrade/REPOSITORY_AUDIT.md#14-data-production-yang-perlu-diambil-dari-laptop),
atau ambil dari dump harian setelah deploy.

Catatan dari M1–M3 untuk M4:

1. Balasan perintah (`category=reply`) adalah jawaban atas pesan pengguna sendiri. Jangan ikut jam tenang,
   anggaran, atau digest. Balasan sudah dedupe lewat ID event dari `reply_event_id`.
2. `NotificationRequest.buttons` membawa tombol inline (Batalkan, Konfirmasi). Data tombolnya merujuk ke
   `pending_actions` yang berlaku 10 menit, jadi pesan bertombol tidak boleh ditunda atau digabung ke digest.
3. Service `bot` menyimpan rencana balasan di `telegram_updates.result` dan menerbitkannya ulang saat update
   datang lagi. Dedupe orchestrator harus memakai ID event yang sama, bukan menganggapnya pesan baru.

## 7. Jadwal dan tindakan yang menunggu

| Kapan | Siapa | Tindakan |
|---|---|---|
| Sebelum 12 Des 03:30 WIB | Anda, di laptop | `git pull --ff-only` dan `schedule-deploy.sh` (§3) |
| Sekarang | Anda | Kabari hasil deploy 12 Des; beri izin commit dan push paper trading |
| Paling lambat Jum 18 Des 07:00 WIB | Anda, di laptop | Deploy versi paper trading, `paper-create`, `paper-select`, `paper-freeze` ([`OPERATIONS.md`](paper-trading/OPERATIONS.md)) |
| Sab 19 Des 07:00 WIB | laptop | T0 uji paper trading; selesai Sen 18 Jan 2027 07:00 WIB |
| Hari 22–29 (9–16 Jan 2027) | Anda dan asisten | Uji pemulihan terjadwal ([`IMPLEMENTATION_PLAN.md` §4](paper-trading/IMPLEMENTATION_PLAN.md#4-uji-pemulihan)) |
| 12 Des 03:22 WIB | - | Uji stabilitas 72 jam Fase 1 selesai. Cek `bash infrastructure/scripts/market-status.sh`: jumlah lubang candle harus 0 |
| 12 Des 03:30 WIB | cron di laptop | Deploy otomatis. Hasilnya pesan "✅ Deploy … selesai" atau "❌ Deploy … gagal" |
| Setelah deploy | Anda | Simpan `BACKUP_ENCRYPTION_PASSPHRASE` dari `.env` laptop di password manager. Kirim `/status` ke @cnyocrypto_bot; pesan lama ke bot itu (24 jam terakhir) juga akan dijawab sekali. Coba portofolio latihan dulu (`/beli BTC 10000 sim`, lalu Batalkan), baru catat posisi nyata dengan `/beli ... qty=... waktu=...`. Hentikan `news` di salah satu mesin (§3) |
| 13 Des 03:30 WIB | laptop | Backup penuh mingguan pertama |
| 14 hari setelah deploy | asisten atau Anda | `signals-report --days 14`: periksa paper trading sinyal v1. Sinyal tetap tidak dikirim |
| Setelah sekitar 2 minggu data shadow mode | asisten atau Anda | Tinjau tabel `alerts`, kalibrasi ambang, baru setel `ALERT_SHADOW_MODE=false` |
| Di rumah | Anda | Pastikan mesin VPS dan bot yang tokennya ada di `.env`-nya (§3) |
| Kapan saja | Anda | Fee Ajaib dari rincian 1 order beli dan 1 order jual; rotasi key Gemini dan batasi ke Generative Language API; cabut token GitHub lama |

## 8. Peta dokumen

| Dokumen | Isi |
|---|---|
| [`ARCHITECTURE.md`](ARCHITECTURE.md) | Service, alur data, cara kerja tiap fitur |
| [`DATABASE.md`](DATABASE.md) | Tabel, retensi, migrasi |
| [`DEPLOYMENT.md`](DEPLOYMENT.md) | Pemasangan, Telegram, deploy dan rollback, 24/7 di laptop dan WSL |
| [`BACKUP.md`](BACKUP.md) | Backup, kunci enkripsi, pemulihan |
| [`BOT.md`](BOT.md) | Perintah Telegram, aturan keamanan, konflik token |
| [`PORTFOLIO.md`](PORTFOLIO.md) | Perintah portofolio, cara angka dibaca, perhitungan, nilai pasar, selisih dengan rancangan |
| [`paper-trading/`](paper-trading/BLUEPRINT.md) | Uji paper trading 30 hari: audit, blueprint, rencana, cara menjalankan, pra-registrasi, bukti backtest |
| [`SIGNALS.md`](SIGNALS.md) | Aturan BELI/JUAL v1, biaya, uji 12 bulan, paper trading |
| [`TESTING.md`](TESTING.md) | Jenis test dan hasil fase awal |
| [`upgrade/IMPLEMENTATION_PLAN.md`](upgrade/IMPLEMENTATION_PLAN.md) | Milestone M0–M11, kriteria lulus, keputusan, status |
| [`upgrade/PHASE5_WORKLOG.md`](upgrade/PHASE5_WORKLOG.md) | Yang sudah dikerjakan per milestone, beserta bukti dan temuan |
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
  ta/            indikator (EMA, RSI), aturan sinyal v1, biaya dan fill, loop live (signal_runner)
  research/      statistik (Wilson, binomial, Benjamini-Hochberg), backtest, laporan, perintah CLI
  telegram/      pesan masuk: parse, router (allowlist, batas laju, perintah), poller, guard (kunci, 409), status
  portfolio/     angka Indonesia, parser perintah dan kalimat, akuntansi (ledger), store, perintah bot,
                 harga IDX/BUSD dan kurs USDT/IDR, valuasi
  paper/         paper trading 30 hari: config (hash), accounts (fill, biaya), prices, features, strategy,
                 engine, store, runs, universe (pemilihan aset), metrics, report, verify, backtest, commands
  notifier/      klien Telegram, template, outbox, health monitor, laporan harian, pantau backup, salinan offsite
  services/      ingestor, analysis, notifier, bot, news (idle hanya untuk test)
  models/ repositories/ schemas/
  cli.py         healthcheck, seed-watchlist, check-config, telegram-chats, send-test-message, backup-status,
                 send-backup-copy, signals-backtest, signals-report
backend/alembic/versions/   0001 foundation … 0007 price checks, 0008 signals, 0009 telegram inbound,
                            0010 portfolio ledger, 0011 valuation, 0012 paper trading
backend/tests/{unit,integration}/
config/watchlist.yaml       aset dan market yang dipantau
infrastructure/             backup/ (image backup), db/ (init role database), scripts/ (operasi, deploy, uji)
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

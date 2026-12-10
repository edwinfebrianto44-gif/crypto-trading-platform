# Phase 5: catatan kerja

Rencana: [`IMPLEMENTATION_PLAN.md`](IMPLEMENTATION_PLAN.md). M0 di-commit dan di-push pada 9 Des 2026
atas izin pengguna ("lakukan commit push"). M1 di-commit dan di-push pada 10 Des 2026 atas izin pengguna
("commit push dulu").

## M0 Fondasi (9 Des 2026, PC dev)

### Isi

| Item | Perubahan | File utama |
|---|---|---|
| Backup | Service `backup` (penting harian, penuh mingguan, salinan terenkripsi, uji restore bulanan) dan `backup-premigrate` sebelum `migrate`; skrip manual dan uji asap | `infrastructure/backup/`, `compose.yaml`, `infrastructure/scripts/backup-now.sh`, `backup-smoke.sh`, `docs/BACKUP.md` |
| Pantau backup | Notifier membaca `job_runs`: alert bila job gagal atau 26 jam tanpa backup harian sukses; status di laporan harian; CLI `backup-status` | `app/notifier/backup.py`, `reports.py`, `templates.py`, `cli.py` |
| Salinan luar laptop | Salinan terenkripsi mingguan dikirim ke chat pribadi (`sendDocument`); CLI `send-backup-copy` | `app/notifier/offsite.py`, `telegram.py` |
| O2 | `PauseDetector`: jeda dideteksi dari selisih jam dinding vs monotonic (suspend) atau jeda panjang antar-ronde (proses beku). Setelah jeda, outage diukur dari saat bangun. Monitor yang baru start juga memberi masa tenggang penuh | `app/notifier/health.py`, `services/notifier.py` |
| R9 | Probe database (`SELECT 1`, timeout 5 s) sebagai subjek kesehatan. Saat database mati, alert sumber data ditahan; alert database dikirim langsung tanpa outbox | `health.py`, `services/notifier.py` |
| R15 | `NOTIFY_SOURCE_WINDOWS` divalidasi saat settings dimuat | `app/core/config.py` |
| T1 | Job retensi/kompresi TimescaleDB dihentikan di database test | `tests/integration/conftest.py` |
| pip | Image memakai `pip==26.3` | `backend/Dockerfile` |
| `.env` | Kunci baru `BACKUP_ENCRYPTION_PASSPHRASE`; `init_env.py --add-missing` menambah kunci rahasia yang belum ada tanpa menimpa nilai lama | `.env.example`, `infrastructure/scripts/init_env.py` |
| CI | Build image backup, `sh -n`/`bash -n`, dan shellcheck untuk semua skrip shell | `.github/workflows/ci.yml` |
| Deploy | `deploy.sh` (dump pra-deploy, build, up, tunggu sehat, uji backup, pesan Telegram, rollback otomatis) dan `schedule-deploy.sh` (deploy sekali lewat cron) | `infrastructure/scripts/`, `docs/DEPLOYMENT.md` |

### Bukti

| Kriteria lulus (rencana) | Hasil |
|---|---|
| Backup terbentuk dan uji restore cocok | `backup-smoke.sh` lulus 2× di PC dev: dump penting 7 tabel, uji restore 7 tabel cocok, salinan terenkripsi bisa didekripsi lagi. Dump penuh 40,4 MB (260 tabel termasuk chunk) dalam 50 s. `sha256sum -c` dari host: OK |
| Container suite 3× tanpa T1 | 331 lulus, 3 putaran berturut-turut (sebelumnya 301 lulus + 1 flaky). Putaran keempat setelah perbaikan peringatan: 331 lulus, 0 peringatan |
| Simulasi tidur tanpa `service_down` | Unit test: suspend 12 jam dan proses beku 12 jam tidak menghasilkan alert; outage nyata setelah bangun tetap dilaporkan setelah 90 s; test dokumentasi memperlihatkan alert palsu lama tanpa detektor. Uji langsung `docker pause` 150 s pada notifier: jeda terdeteksi (`gap_s` 155). Pemantauan service dimatikan di uji langsung ini, jadi bukti "tanpa alert palsu" berasal dari unit test |
| pip-audit image bersih | `pip-audit` di image test (semua paket termasuk pip): tidak ada kerentanan |
| R9 | Unit test: database mati 10 menit → 1 alert database, 0 alert sumber; pulih → 1 pesan pulih. Uji langsung dengan bot dev: database dihentikan 150 s → "DATABASE TIDAK BISA DIAKSES" terkirim langsung, "DATABASE PULIH" lewat outbox, tanpa jeda palsu |
| Lint dan tipe | ruff, mypy strict (70 file), shellcheck: bersih. Unit test lokal: 269 lulus |

Temuan saat uji langsung, sudah diperbaiki: versi pertama detektor jeda menghitung ronde yang lambat
(database timeout) sebagai jeda. Sekarang jeda dihitung dari selisih jam dinding vs monotonic dan dari
akhir ronde ke awal ronde berikutnya; cek backup juga diberi batas waktu.

Catatan:

- Setelah proses notifier beku > 120 s, watchdog yang sudah ada mematikan proses supaya Docker me-restart.
  Ini perilaku lama dan memang disengaja. Saat host suspend, jam monotonic berhenti, jadi watchdog tidak
  terpicu.
- Alert database yang dikirim langsung tidak tercatat di tabel `notifications` (database sedang mati);
  hanya di log.
- Pesan uji yang masuk ke chat lewat bot dev: "Bot dev terhubung", "CRYPTO INTEL AKTIF", satu salinan
  backup terenkripsi (berisi database dev), dua pasang "DATABASE TIDAK BISA DIAKSES"/"DATABASE PULIH".
- Belum dijalankan di laptop. Pengguna meminta deploy otomatis setelah uji 72 jam (lihat di bawah).

### Deploy otomatis ke laptop (9 Des 2026)

Permintaan pengguna: commit dan push, deploy, jalankan otomatis, token bot produksi tetap. PC dev tidak
punya akses SSH ke laptop, jadi pengguna menjalankan satu perintah sekali di laptop dan cron menjalankan
deploy pada 12 Des 2026 03:30 WIB, 8 menit setelah uji 72 jam selesai. Cara pakai:
[`DEPLOYMENT.md`](../DEPLOYMENT.md#memperbarui-ke-versi-baru).

Latihan deploy di WSL pada filesystem ext4 (bukan drive Windows), dengan user non-root anggota grup
`docker` seperti di laptop, project Compose terpisah, dan API Telegram tiruan (token palsu, tidak ada pesan
ke Telegram sungguhan):

| Skenario | Hasil |
|---|---|
| Stack lama `67df851` jalan → `git pull --ff-only` → `schedule-deploy.sh` | `.env` mendapat `BACKUP_ENCRYPTION_PASSPHRASE`, cek lulus, target rollback tercatat `67df851` (dari `ORIG_HEAD`), container lama tidak tersentuh |
| Cron menjalankan `deploy.sh` pada menit yang dijadwalkan | Dump pra-deploy 16 MB (5 s), build 38 s (cache), semua service sehat 39 s setelah `up`, uji backup lulus, salinan terenkripsi terkirim (`sendDocument`), pesan "✅ Deploy … selesai" terkirim, baris cron terhapus sendiri |
| Izin file di ext4 | `backups/` milik user (700); `daily`, `premigrate`, `.state` milik root (700); `offsite` 755 dengan file 644, terbaca oleh user dan oleh notifier |
| Rilis rusak (`migrate` keluar dengan kode 3) | Rollback otomatis ke commit sebelumnya dalam 23 s, semua service sehat lagi, pesan "❌ Deploy … gagal: docker compose up failed; kembali ke versi …" |
| Jadwal terlewat lebih dari 6 jam | Deploy dibatalkan dengan pesan; stack tidak diubah |
| Restore dump pra-deploy ke database sementara | 0 error dalam 10 s, 4 hypertable, versi skema `0007_price_checks`, jumlah baris tidak melebihi database aktif |
| Input salah, `--cancel`, jadwal ulang | Ditolak dengan pesan jelas; `--cancel` menghapus baris cron; jadwal ulang memakai target rollback yang sudah tercatat |

Temuan dan perbaikan:

- Container backup membuang semua capability. Tanpa `DAC_OVERRIDE`, root di container tidak boleh menulis
  ke `backups/` yang dibuat user (izin Linux biasa). Di drive Windows lewat WSL masalah ini tidak terlihat.
  Perbaikan: `cap_add: [DAC_OVERRIDE]` di `compose.yaml`; latihan di ext4 memastikan backup berjalan.
- Bila `migrate` gagal, Compose sudah mengganti container lama (dibuat, belum dijalankan) sebelum syarat
  `depends_on` dinilai. Akibatnya service mati sampai rollback selesai; di latihan 23 s.
- Rollback otomatis memakai tag `crypto-intel/*:rollback`, bukan tag per commit seperti tertulis di rencana:
  satu langkah mundur sudah cukup dan image lama tidak menumpuk.
- shellcheck menemukan race `grep -q` dalam pipeline dengan `pipefail` di `deploy.sh`; diperbaiki.

Keputusan token: pengguna memilih token bot produksi tetap ("pakai token yang sama saja"). Risiko dan
pengaman yang direncanakan dicatat di [`IMPLEMENTATION_PLAN.md` §7](IMPLEMENTATION_PLAN.md#7-tindakan-pengguna-yang-masih-tertunda).

Setelah deploy di laptop:

1. Simpan `BACKUP_ENCRYPTION_PASSPHRASE` dari `.env` laptop di password manager.
2. Cek pesan "✅ Deploy … selesai" dan file "SALINAN BACKUP MINGGUAN" di Telegram.
3. Cek baris backup di laporan harian 07:00. Backup penuh mingguan pertama jalan Minggu 13 Des 03:30 WIB;
   dump pra-deploy sudah berisi seluruh database.

## Sinyal BELI/JUAL dipindah dari Gemini ke kode (10 Des 2026, PC dev)

Latar belakang:

- Commit `5649059` (dibuat di luar sesi ini) menambah service `news`. Service itu meminta Gemini memilih
  BELI/JUAL/HOLD per aset dari instruksi teks.
- Pengguna bertanya kenapa tidak pernah ada BELI atau JUAL. Jawabannya: menurut instruksi itu, tren 4 jam turun
  dan RSI 44–62 sejak 9 Des 20:00 WIB hanya menghasilkan HOLD.
- Pengguna memilih: keputusan dipindah ke kode dengan batas angka, setiap sinyal dicatat per aset, diuji 12 bulan
  dengan biaya Ajaib, lalu paper trading 14 hari sebelum dikirim. Gemini hanya untuk ringkasan berita.

### Isi

| Item | Perubahan | File utama |
|---|---|---|
| Indikator | EMA dan RSI Wilder, konvensi TA-Lib, Python murni (tanpa numpy) | `app/ta/indicators.py` |
| Aturan v1 | BELI/JUAL/HOLD dengan angka eksplisit | `app/ta/rules.py`, [`SIGNALS.md`](../SIGNALS.md) |
| Biaya dan fill | Model biaya `ajaib_assumed_v1`, fill di open berikutnya, long only | `app/ta/paper.py` |
| Live | Loop `signal_runner` di `analysis`: satu transaksi per candle, catch-up berurutan, idempoten | `app/ta/live.py`, `services/analysis.py` |
| Statistik | Wilson, binomial eksak satu sisi, Benjamini–Hochberg | `app/research/stats.py` |
| Backtest | Simulasi strategi, event study, aturan klaim dan grade, baris `signal_stats` | `app/research/backtest.py`, `report.py` |
| CLI | `signals-backtest`, `signals-report` | `app/research/commands.py`, `cli.py` |
| Migrasi `0008_signals` | `ta_signals` (hypertable, retensi 365 hari), `paper_trades`, `signal_stats` | `alembic/versions/20261210_0008_signals.py`, `app/models/signals.py` |
| Berita | Gemini hanya meringkas judul; angka pasar dari kode dengan jam datanya; tanpa kunci tetap jalan | `services/news.py`, `notifier/templates.py`, `compose.yaml` |

### Bukti

| Kriteria | Hasil |
|---|---|
| Indikator = TA-Lib | RSI14, EMA20, dan EMA50 cocok dengan TA-Lib 0.8.4 sejak nilai pertama, selisih relatif ≤ 1e-9, pada 400 candle sintetis dengan seed tetap (`tests/unit/data/talib_reference.json`) |
| Statistik = acuan | Wilson cocok dengan statsmodels 0.15.0 (7 kasus Phase 2, selisih ≤ 1e-15). BH cocok dengan contoh Benjamini & Hochberg 1995: 4 ditolak, q sama dengan `p.adjust`. Ekor binomial cocok dengan hitungan pecahan eksak |
| Live = batch | Test integrasi: 100 candle diproses live, lalu dibandingkan dengan simulasi batch. Waktu dan harga entry/exit sama persis, return bersih sama sampai 1e-12 |
| Idempoten dan tahan celah | Proses ulang tidak menambah baris. Candle yang belum tersimpan ditunggu; candle yang hilang lebih dari 6 jam dilewati |
| Reproducible | Data dan kode yang sama menghasilkan hasil identik; `dataset_hash` dicatat |
| Lint dan test | ruff dan mypy strict (84 file) bersih. Unit test lokal: 348 lulus. Container suite: 419 lulus |

Uji 12 bulan pada data PC dev (1 Des 2025 – 1 Des 2026, 5 aset, tanpa celah):

- Mengikuti setiap BELI/JUAL: rata-rata −72,6% per aset, dibanding −43,9% bila dibeli lalu ditahan.
- Total 371 transaksi, rata-rata −1,57% per transaksi setelah biaya.
- 0 dari 36 uji lolos aturan klaim; q terkecil 0,59.
- Rincian: [`SIGNALS.md`](../SIGNALS.md#uji-12-bulan).
- Kesimpulan: aturan v1 tidak dikirim sebagai saran. Paper trading tetap berjalan untuk memeriksa pencatatan live.

### Temuan pada commit `5649059`, sudah diperbaiki

- "24j" sebenarnya perubahan candle harian kemarin. Contoh 10 Des 06:12 WIB: BTC tertulis −0,21%, padahal
  perubahan 24 jam sebenarnya +5,89%.
- Harga diambil dari candle 1 jam terakhir yang sudah tutup, tetapi pesan hanya menampilkan jam kirim. Karena
  itu pesan 06:12 dan 06:42 identik.
- Judul memuat "(AJAIB)", padahal harganya harga Binance USDT.
- CI merah. Penyebab pertama `ruff format`. Di baliknya ada 12 temuan `ruff check`: 11 di `news.py` dan 1 di
  test-nya. Salah satunya S314: XML feed diparse tanpa pengaman.
  - Sekarang feed yang mendeklarasikan entity ditolak.
  - Ukuran respons feed dibatasi 2 MB.
- `GEMINI_API_KEY` wajib di `compose.yaml`. Di mesin tanpa kunci itu, semua perintah `docker compose` gagal,
  termasuk `deploy.sh --check`. Sekarang kuncinya opsional.
- Pesan berita dikirim oleh bot dev (crypto66_bot). Stack di PC dev mati, jadi service itu berjalan di mesin
  lain dengan token dev. Mesinnya belum dikonfirmasi pengguna.

### Temuan lain

- Laporan riset §5.2 menyebut sinyal Engulfing "tidak tumpang tindih", padahal harness menghitung semua
  sinyal (n = 126). Teksnya sudah dikoreksi; angkanya tidak berubah.
- Biaya di riset Phase 2 adalah 0,10% fee dan 0,05% slippage per sisi, lebih rendah dari asumsi Ajaib. Uji
  aturan v1 memakai asumsi Ajaib (pulang-pergi 1,01%).

### Belum dikerjakan

- Jalur pengiriman Telegram untuk sinyal. Sengaja belum dibuat karena aturan v1 gagal aturan klaim.
- Bagian lain M5–M6; lihat [`IMPLEMENTATION_PLAN.md` §2](IMPLEMENTATION_PLAN.md#2-milestone).
- Deploy ke laptop. Paper trading baru mulai saat versi ini berjalan di mesin produksi.

## M1 Telegram masuk (10 Des 2026, PC dev)

Pengguna meminta M1 dimulai setelah aturan sinyal v1 masuk paper trading. Rancangan:
[`TELEGRAM_COMMAND_DESIGN.md`](TELEGRAM_COMMAND_DESIGN.md). Cara pakai: [`BOT.md`](../BOT.md).

### Isi

| Item | Perubahan | File utama |
|---|---|---|
| Service `bot` | Satu-satunya pemanggil `getUpdates` (long polling 50 s). Kunci Redis `bot:poller_lock` menjaga satu poller per stack. Menu perintah dipasang lewat `setMyCommands` saat start. Batas memori 192 MB | `app/services/bot.py`, `app/telegram/guard.py`, `compose.yaml` |
| Alur update | Simpan update → router → balasan ke `alerts.outbox` dengan ID event dari `update_id` → tandai selesai → simpan offset. Database atau Redis mati: dicoba terus. Error lain: 3 percobaan, lalu `failed` dan dilewati | `app/telegram/poller.py`, `app/repositories/telegram.py` |
| Router | Hanya chat pribadi `TELEGRAM_CHAT_ID` dari pengguna yang diizinkan. Orang lain `rejected` tanpa balasan; grup, pesan terusan, pesan bukan teks, dan tombol `ignored`. Batas 30 pesan per menit dengan satu peringatan per menit. Teks lebih dari 1.000 karakter mendapat pemberitahuan | `app/telegram/router.py`, `app/telegram/updates.py` |
| Perintah | `/status` berisi data laporan harian: service (heartbeat Redis), database, sumber data, kejadian 24 jam, backup. `/start` dan `/help` memberi bantuan, begitu juga perintah lain dan kalimat bebas | `app/telegram/status.py`, `notifier/templates.py` |
| `NotificationRequest` v2 minimal | Field baru `category` (`reply` / `system`), `reply_to_message_id`, `expires_at`. Balasan dikirim sebagai reply atas pesan pengguna dan kedaluwarsa setelah 15 menit | `notifier/messages.py`, `delivery.py`, `telegram.py`, `core/events.py` |
| HTTP 409 | Satu alert per kejadian, coba lagi tiap 5 menit, pesan pulih setelah 15 menit tanpa 409. Host webhook ikut dilaporkan; webhook tidak dihapus otomatis | `app/telegram/guard.py`, `services/bot.py` |
| Migrasi `0009_telegram_inbound` | `telegram_updates` (retensi 90 hari, dihapus oleh service `bot`) dan `bot_state` (offset) | `alembic/versions/20261210_0009_telegram_inbound.py`, `app/models/telegram.py` |
| Laporan harian | Baris bot: pesan dijawab, ditolak, dan gagal dalam 24 jam. Default `NOTIFY_MONITORED_SERVICES` sekarang `ingestor,analysis,bot` | `notifier/reports.py`, `templates.py`, `core/config.py` |

### Bukti

| Kriteria lulus (rencana) | Hasil |
|---|---|
| Restart di tengah update tidak menghilangkan atau menggandakan balasan | Test integrasi dengan Telegram tiruan: crash setelah balasan terbit, sebelum update dan offset tersimpan. Update datang lagi, balasan terbit dua kali dengan ID event yang sama, notifier mengirim 1 pesan. Update yang terus gagal dilewati setelah 3 percobaan tanpa menahan update berikutnya. Error database 5 kali berturut-turut tidak mengurangi jatah percobaan |
| Update dari ID lain tidak dibalas | Unit test router: orang lain `rejected`; pemilik di grup, pesan terusan, pesan bukan teks, dan tombol `ignored`; pesan orang lain tidak memakai jatah batas laju. E2E: `/status` dari ID 999 tidak dibalas dan tercatat `rejected` (`sender_not_allowed`) |
| E2E dengan bot dev: `/status` dibalas ≤ 3 detik | **Belum dengan bot dev sungguhan.** E2E dengan container nyata (bot, notifier, database, Redis) dan API Telegram tiruan, 3 putaran: 6 pesan dijawab dalam 0,05–0,27 s, offset tersimpan (`{"bot_id": …, "offset": 1008}`), menu perintah terpasang |
| Penanganan 409 | E2E: program lain memegang token 35 s, lepas 15 s, lalu memegang lagi 15 s. Hasil tiap putaran: 6 jawaban 409, 1 alert, dan 1 pesan pulih 40–43 s setelah 409 terakhir (di uji ini jeda percobaan ulang 10 s, jadi masa tenang 30 s). `/status` yang dikirim tepat setelah konflik dijawab dalam 4,9–5,0 s karena bot masih menunggu jadwal percobaan ulang |
| Lint dan test | ruff dan mypy strict (93 file) bersih. Unit test lokal: 380 lulus. Container suite: 463 lulus |

Temuan saat uji dan review, sudah diperbaiki:

- Dua program dengan token yang sama bergantian menang, karena `getUpdates` yang baru memutus permintaan yang
  lama. Versi pertama mengakhiri kejadian 409 pada polling sukses pertama. Akibatnya dua stack dengan token
  yang sama akan mengirim alert dan pesan pulih setiap 5 menit, sekitar 24 pesan per jam. Sekarang kejadian
  baru berakhir setelah 15 menit tanpa 409, dan uji E2E di atas memakai pola bergantian itu.
- Setelah seminggu tanpa update, Telegram memulai nomor update dari angka acak
  ([Bot API, `Update.update_id`](https://core.telegram.org/bots/api#update)). Bila nomor baru jauh di bawah
  offset, server menganggap offset di luar jangkauan dan mengirim update dari awal antrean (kode server
  `telegram-bot-api`: `TQueue::get` menolak offset lebih dari 10 di atas ujung antrean). Versi pertama
  melewati update yang nomornya di bawah offset, dan offset tidak boleh mundur. Akibatnya setelah seminggu
  sepi tidak ada perintah yang dijawab lagi, dan selama ada update tertunda bot memanggil `getUpdates` terus
  tanpa jeda. Masalah yang sama tercatat di library lain
  ([go-telegram-bot-api #156](https://github.com/go-telegram-bot-api/telegram-bot-api/issues/156)). Sekarang
  setiap update yang dikirim Telegram diproses dan offset boleh mundur. Update yang sudah ditangani tetap
  dikenali dari `telegram_updates`. Test integrasi untuk kasus ini gagal bila aturan lama dipasang lagi.
- Offset tidak menyimpan ID bot. Bila token diganti dengan token bot lain di database yang sama, offset bot
  lama bisa membuat update bot baru terlewat. Sekarang offset disimpan bersama ID bot dan hanya dipakai oleh
  bot yang sama.

Keputusan:

- `/status` disusun oleh service `bot` dari data laporan harian, bukan oleh notifier. Isinya sama dengan
  laporan 07:00, ditambah jam saat itu.
- `pending_actions` dipindah ke M2 (migrasi `0010`) karena M1 belum memakainya.
- Webhook pada token tidak dihapus otomatis, karena bisa milik program lain. Alert menyebut host-nya dan
  pengguna yang memutuskan.
- `python -m app.cli telegram-chats` juga membaca `getUpdates`. [`DEPLOYMENT.md`](../DEPLOYMENT.md) meminta
  `docker compose stop bot` sebelum perintah itu dijalankan.

### Belum dikerjakan

- E2E dengan bot dev sungguhan: stack di PC dev dinyalakan, lalu pengguna mengirim `/status` dari HP. Syaratnya
  tidak ada mesin lain yang menjalankan service `bot` dengan token dev.
- Deploy ke laptop. Deploy terjadwal memakai kode yang sudah di-checkout (`--no-pull`), jadi M1 ikut bila
  laptop menjalankan `git pull --ff-only` setelah M1 di-push dan sebelum jadwal deploy.

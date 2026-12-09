# Phase 5: catatan kerja

Rencana: [`IMPLEMENTATION_PLAN.md`](IMPLEMENTATION_PLAN.md). M0 di-commit dan di-push pada 9 Des 2026
atas izin pengguna ("lakukan commit push").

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

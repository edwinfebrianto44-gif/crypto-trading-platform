# Deployment

Satu `compose.yaml` dipakai untuk localhost (Docker Engine di WSL2) dan VPS Linux.

## Prasyarat

- Ubuntu 22.04/24.04 (WSL2 atau VPS), Docker Engine + Compose plugin:
  `sudo bash infrastructure/scripts/install-docker-ubuntu.sh` (repositori resmi Docker, lisensi Apache 2.0).
- Python 3 di host hanya untuk membuat `.env` (atau isi `.env` manual dari `.env.example`).

## Langkah

```bash
python3 infrastructure/scripts/init_env.py   # .env dengan password acak; tidak menimpa .env yang sudah ada
chmod 600 .env                                # di VPS
docker compose up -d --build
bash infrastructure/scripts/status.sh
```

`.env` diabaikan git. Di VPS, set `APP_ENV=production` agar password lemah ditolak saat startup.

## Telegram

1. Buat bot di @BotFather dan simpan tokennya di `.env` sebagai `TELEGRAM_BOT_TOKEN`. Jangan kirim token lewat chat atau tiket.
2. Buka bot di Telegram dan tekan **Start** (bot tidak bisa memulai percakapan sendiri).
3. Cari chat ID: `docker compose run --rm --no-deps notifier python -m app.cli telegram-chats`
4. Isi `TELEGRAM_CHAT_ID` di `.env`, lalu `docker compose up -d notifier bot`.
5. Uji: `docker compose run --rm --no-deps notifier python -m app.cli send-test-message`, lalu kirim
   `/status` ke bot. Balasan datang dalam beberapa detik ([`BOT.md`](BOT.md)).

Tanpa `TELEGRAM_CHAT_ID`, notifier berjalan dalam mode jeda: event sistem tetap disimpan, pesan menunggu di
stream dan dikirim setelah chat ID diisi (pesan yang lebih tua dari 1 jam ditandai `expired`). Service `bot`
juga menunggu dan tidak membaca pesan.

`telegram-chats` membaca pesan dengan `getUpdates`, sama seperti service `bot`, dan Telegram hanya mengizinkan
satu pembaca. Bila chat ID perlu dicari lagi, hentikan bot dulu (`docker compose stop bot`). Kalau tidak,
bot mengirim alert "BOT TIDAK BISA MENERIMA PERINTAH".

Mengganti token (misalnya setelah token terekspos): di @BotFather kirim `/revoke`, pilih bot, salin token baru
ke `.env`, lalu `docker compose up -d notifier bot`.

## Akses sumber data

Jalankan di setiap host baru: `bash infrastructure/scripts/check-sources.sh`. Untuk host yang gagal,
`bash infrastructure/scripts/diag-host.sh <hostname>` menampilkan DNS, koneksi, dan penerbit sertifikat.
Penerbit sertifikat dari vendor firewall (misalnya Fortinet) berarti jaringan menyadap atau memblokir domain
tersebut. Jangan melewati kontrol itu; gunakan jaringan atau sumber lain. Hasil untuk mesin pengembangan ini ada
di `docs/blueprint/03-phase1-worklog.md`.

## Isolasi dari deployment lama

| Aspek | Nilai |
|---|---|
| Project Compose | `crypto-intel` (stack lama: `crypto-trading-platform`) |
| Volume | `crypto-intel_pgdata`, `crypto-intel_redisdata` |
| Port host | tidak ada. DB dan Redis hanya di jaringan internal Docker |

Di mesin pengembangan ini port 80, 3000, dan 6379 sudah dipakai proses lain (httpd, node, Memurai). Karena
stack baru tidak mem-publish port, tidak ada bentrokan dan stack lama tidak disentuh.

## Operasi harian

| Tugas | Perintah |
|---|---|
| Status | `bash infrastructure/scripts/status.sh` |
| Log satu service | `docker compose logs -f --tail 100 notifier` |
| Restart service | `docker compose restart ingestor` |
| Stop semua (graceful) | `docker compose stop` |
| Update kode | `bash infrastructure/scripts/deploy.sh` (lihat [Memperbarui ke versi baru](#memperbarui-ke-versi-baru)) |
| Ubah watchlist | edit `config/watchlist.yaml`, lalu `docker compose run --rm migrate` dan `docker compose restart ingestor analysis` |
| Status data pasar | `bash infrastructure/scripts/market-status.sh` (candle, lubang, order book, alert 24 jam, heartbeat sumber) |
| Akhiri shadow mode | set `ALERT_SHADOW_MODE=false` di `.env`, lalu `docker compose up -d analysis` |

## Alert pasar dan shadow mode

`analysis` menghasilkan alert #2 (pergerakan harga) dan #3 (anomali volume). Selama `ALERT_SHADOW_MODE=true`
(default), semua alert disimpan di tabel `alerts` tetapi hanya HIGH dan EXTREME yang dikirim ke Telegram.
Rencananya shadow mode berjalan sekitar dua minggu; jumlah per status terlihat di `market-status.sh` dan di
System Health Report harian ("Alert pasar: terkirim · shadow · ditahan"). `ALERT_MAX_PUSH_PER_HOUR` (default 6)
membatasi jumlah alert pasar yang dikirim per jam.

## Linux desktop atau laptop 24/7

Di laptop Linux (contoh: Linux Mint di Lenovo Z480 sejak 2026-12-08), pastikan mesin tidak tidur:
`systemctl is-enabled docker` harus `enabled`, `sleep.target`/`suspend.target` di-mask atau aksi tutup layar
di `/etc/systemd/logind.conf` diset `ignore`, dan charger terpasang. Di mesin itu semua sudah terpenuhi.

## Localhost 24/7 di WSL2

Secara default WSL mematikan distro saat tidak ada sesi aktif. Itu menghentikan Docker dan semua container
tanpa graceful shutdown. Untuk berjalan terus di localhost, tambahkan ke `%USERPROFILE%\.wslconfig`
(sudah diterapkan di mesin pengembangan ini pada 2026-12-08):

```ini
[general]
instanceIdleTimeout=-1

[wsl2]
vmIdleTimeout=-1
```

lalu jalankan `wsl --shutdown` sekali dari PowerShell. Stack otomatis naik lagi karena Docker di-enable di
systemd dan container memakai `restart: unless-stopped`. Setelah Windows reboot, WSL perlu dijalankan sekali
(misalnya lewat Task Scheduler saat logon: `wsl -d Ubuntu-24.04 --exec true`).

Untuk produksi 24/7, VPS lebih disarankan daripada laptop/PC.

## Memperbarui ke versi baru

[`infrastructure/scripts/deploy.sh`](../infrastructure/scripts/deploy.sh) memperbarui stack di mesin ini dan
mengirim hasilnya ke Telegram. Jalankan sebagai user biasa (anggota grup `docker`), bukan dengan `sudo`.

```bash
bash infrastructure/scripts/deploy.sh            # ambil origin/master, lalu deploy
bash infrastructure/scripts/deploy.sh --no-pull  # deploy kode yang sudah di-checkout (setelah git pull)
bash infrastructure/scripts/deploy.sh --check    # hanya cek apakah deploy bisa jalan
```

| Langkah | Isi |
|---|---|
| Pemeriksaan | Docker, `.env`, tidak ada perubahan lokal pada file yang dilacak git, ruang disk minimal ukuran database + 2 GiB |
| 1/6 | Dump penuh database yang sedang jalan ke `backups/predeploy/` (3 terbaru disimpan) |
| 2/6 | Kode baru: fast-forward ke `origin/master`, atau kode yang sudah di-checkout (`--no-pull`) |
| 3/6 | Kunci rahasia baru ditambahkan ke `.env` (`init_env.py --add-missing`) |
| 4/6 | Build image. Image sebelumnya disimpan sebagai `crypto-intel/backend:rollback` dan `crypto-intel/backup:rollback` |
| 5/6 | `docker compose up -d`: backup pra-migrasi, `migrate`, lalu semua service. Ditunggu sampai semua sehat, maksimal 5 menit |
| 6/6 | Uji rantai backup (`backup-smoke.sh`), lalu pesan Telegram "✅ Deploy … selesai" |

Build berjalan saat stack lama masih hidup. Container baru menggantikan yang lama dalam sekitar 1 menit;
candle yang terlewat diambil ulang otomatis oleh perbaikan gap. Uji backup membuat satu salinan terenkripsi,
dan notifier mengirimnya ke chat sebagai "SALINAN BACKUP MINGGUAN". Itu normal.

### Bila deploy gagal

Bila satu langkah gagal, skrip mengembalikan commit dan image sebelumnya lalu menjalankan stack lama lagi.
Pesan Telegram: "❌ Deploy … gagal: …; kembali ke versi …". Bila kegagalan terjadi sebelum container diganti,
stack yang berjalan tidak tersentuh sama sekali. Setelah rollback, folder repo berada di commit lama; ulangi
deploy setelah masalahnya diperbaiki.

Pengecualian: bila versi skema database (`alembic_version`) sudah berubah, kode lama tidak boleh jalan di
skema baru. Skrip berhenti dan melapor "Tidak di-rollback otomatis karena skema database sudah berubah".
Pilihan pertama: perbaiki kode dan deploy ulang. Bila harus kembali ke versi lama, pulihkan dump pra-deploy:

```bash
dump=$(ls -1t backups/predeploy/*.dump | head -n 1)
docker compose stop ingestor analysis notifier backup
docker compose exec -T timescaledb psql -U postgres \
  -c "DROP DATABASE crypto_intel WITH (FORCE)" -c "CREATE DATABASE crypto_intel OWNER crypto_intel_owner"
docker compose exec -T timescaledb psql -U postgres -d crypto_intel \
  -c "CREATE EXTENSION IF NOT EXISTS timescaledb" -c "SELECT timescaledb_pre_restore()"
docker compose exec -T timescaledb pg_restore -U postgres -d crypto_intel < "$dump"
docker compose exec -T timescaledb psql -U postgres -d crypto_intel -c "SELECT timescaledb_post_restore()"
git reset --keep "$(cat logs/running-commit)"
docker tag crypto-intel/backend:rollback crypto-intel/backend:local
docker tag crypto-intel/backup:rollback crypto-intel/backup:local   # bila tag ini ada
docker compose up -d --remove-orphans
```

Data yang masuk setelah dump pra-deploy hilang (untuk candle: diambil ulang dari Binance). Langkah restore
ini sudah diuji ke database sementara: 0 error, 4 hypertable, versi skema sama.

### Deploy terjadwal (sekali)

Untuk deploy pada jam tertentu, misalnya dini hari setelah uji stabilitas selesai:

```bash
git pull --ff-only
bash infrastructure/scripts/schedule-deploy.sh "2026-12-12 03:30"   # waktu WIB; tanpa argumen: 2026-12-12 03:30
```

[`schedule-deploy.sh`](../infrastructure/scripts/schedule-deploy.sh):

- mencatat commit yang sedang jalan di `logs/running-commit` (target rollback). Dari `ORIG_HEAD` setelah
  `git pull`, atau tentukan sendiri dengan `--rollback <commit>`. Periksa baris "running now" di output;
- menambah kunci rahasia baru ke `.env` dan menjalankan `deploy.sh --check`;
- memasang satu baris cron untuk user ini. Pada waktunya cron menjalankan `deploy.sh --no-pull`, dan baris itu
  menghapus dirinya sendiri. Bila mesin mati atau tidur dan deploy baru mulai lebih dari 6 jam terlambat,
  deploy dibatalkan dan bot mengirim pesan.

Cek: `crontab -l | grep crypto-intel`. Batalkan: `bash infrastructure/scripts/schedule-deploy.sh --cancel`.
Ganti jam: jalankan lagi dengan waktu baru.

Selama menunggu, folder repo sudah berisi kode baru tetapi container masih versi lama. Sampai deploy selesai,
jangan jalankan `docker compose up`, `build`, atau `run`, dan jangan jalankan skrip `*-smoke.sh`.
`status.sh`, `market-status.sh`, `docker compose ps`, `logs`, dan `exec` aman.

### Masalah umum

| Pesan | Solusi |
|---|---|
| `no access to Docker for <user>` | `sudo usermod -aG docker $USER`, lalu logout dan login lagi. Jangan menjalankan skrip dengan `sudo` |
| `tracked files have local changes` | `git status` dan `git diff`; simpan dengan `git stash` atau buang perubahan yang tidak perlu |
| `the cron service is not running` | `sudo systemctl enable --now cron` |
| `backups/predeploy is not writable` | Folder pernah dibuat Docker sebagai root: `sudo chown $USER backups backups/predeploy` |
| `not enough free disk space` | Kosongkan disk, misalnya `docker image prune` (hanya image tanpa tag yang tidak dipakai container) |

### File

- `logs/deploy-*.log`: log setiap deploy (git-ignored).
- `logs/running-commit`: commit yang sedang jalan, diperbarui setiap deploy sukses.
- `backups/predeploy/`: dump penuh sebelum setiap deploy, 3 terbaru, hanya bisa dibaca user yang menjalankan
  deploy.

## Backup

Backup otomatis, salinan terenkripsi ke Telegram, dan cara memulihkan: [`BACKUP.md`](BACKUP.md).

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
4. Isi `TELEGRAM_CHAT_ID` di `.env`, lalu `docker compose up -d notifier`.
5. Uji: `docker compose run --rm --no-deps notifier python -m app.cli send-test-message`

Tanpa `TELEGRAM_CHAT_ID`, notifier berjalan dalam mode jeda: event sistem tetap disimpan, pesan menunggu di
stream dan dikirim setelah chat ID diisi (pesan yang lebih tua dari 1 jam ditandai `expired`).

Mengganti token (misalnya setelah token terekspos): di @BotFather kirim `/revoke`, pilih bot, salin token baru
ke `.env`, lalu `docker compose up -d notifier`.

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
| Update kode | `docker compose up -d --build` (menjalankan `migrate` ulang sebelum service) |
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

## Backup

Backup terjadwal dibangun di Fase 6. Sampai saat itu, backup manual:

```bash
docker compose exec -T timescaledb pg_dump -U postgres -Fc crypto_intel > backup_$(date +%F).dump
```

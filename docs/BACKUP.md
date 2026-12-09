# Backup database

Service `backup` menyimpan salinan database secara otomatis. Image-nya `crypto-intel/backup`: image
TimescaleDB yang sama dengan server ditambah `openssl`, jadi versi `pg_dump` selalu cocok dengan server.
Skrip: [`infrastructure/backup/backup.sh`](../infrastructure/backup/backup.sh).

## Apa yang disimpan

| Jenis | Isi | Jadwal (WIB) | Disimpan | Folder |
|---|---|---|---|---|
| Penting (`critical`) | Skema + data semua tabel yang bukan hypertable: aset, market, watchlist, notifikasi, alert, job, versi migrasi, dan nanti tabel portofolio serta Telegram | setiap hari 03:00 | 14 terakhir | `backups/daily` |
| Penuh (`full`) | Seluruh database, termasuk candle dan order book | Minggu 03:30 | 8 terakhir | `backups/weekly` |
| Pra-migrasi | Sama dengan "penting" | sebelum setiap `alembic upgrade` | 30 hari | `backups/premigrate` |
| Pra-deploy | Seluruh database, ditulis oleh `deploy.sh` ([`DEPLOYMENT.md`](DEPLOYMENT.md#memperbarui-ke-versi-baru)) | sebelum setiap deploy | 3 terakhir | `backups/predeploy` |
| Salinan luar laptop | Dump "penting" terbaru, dienkripsi AES-256, lalu dikirim notifier ke chat Telegram pribadi | Minggu 03:30 | 4 terakhir | `backups/offsite` |
| Uji restore | Dump harian terbaru dipulihkan ke database sementara lalu dibandingkan | tanggal 1, 04:00 | - | - |

- Jam bisa diubah dengan `BACKUP_HOUR_WIB` di `.env`. Job yang terlewat (misalnya laptop mati pukul 03:00)
  tetap berjalan pada hari itu begitu service hidup. Job yang gagal dicoba lagi setelah 30 menit, maksimal
  3 kali per hari.
- Dump ditulis dengan nama sementara, diperiksa dengan `pg_restore --list`, baru diganti nama. File yang
  setengah jadi tidak pernah terlihat sebagai backup.
- Setiap file punya pasangan `.sha256`. Cek dari folder backup: `sha256sum -c NAMA.dump.sha256`.
- `backups/` di-ignore oleh git. Folder itu dan `backups/predeploy` milik user yang menjalankan deploy. Isi
  folder lain ditulis service backup sebagai root dan hanya bisa dibaca root (`sudo`), kecuali
  `backups/offsite` yang isinya terenkripsi dan bisa dibaca semua user.
- `migrate` menunggu backup pra-migrasi. Bila backup itu gagal, migrasi tidak jalan dan service lain tidak
  start. Hanya untuk darurat: `BACKUP_PREMIGRATE_SKIP=1` di `.env`.

## Pemantauan

- Notifier membaca `job_runs`. Alert **BACKUP BERMASALAH** dikirim bila sebuah job backup gagal, atau bila
  tidak ada backup harian yang sukses selama 26 jam. Pesan **BACKUP KEMBALI NORMAL** dikirim setelah pulih.
- Laporan kesehatan harian menampilkan backup harian terakhir, backup penuh, uji restore, dan pengiriman
  salinan ke Telegram.
- Status kapan saja:

  ```bash
  docker compose run --rm --no-deps notifier python -m app.cli backup-status
  ```

## Perintah manual

```bash
bash infrastructure/scripts/backup-now.sh critical      # backup penting sekarang (default)
bash infrastructure/scripts/backup-now.sh full          # backup penuh sekarang
bash infrastructure/scripts/backup-now.sh restore-test  # uji restore sekarang
bash infrastructure/scripts/backup-now.sh offsite       # buat salinan terenkripsi sekarang
bash infrastructure/scripts/backup-now.sh list          # daftar file
bash infrastructure/scripts/backup-smoke.sh             # uji rantai backup lengkap (aman, tidak mengubah data)
docker compose run --rm --no-deps notifier python -m app.cli send-backup-copy   # kirim salinan sekarang
```

Sebelum portfolio memory pertama kali dipakai (milestone M2), jalankan `backup-now.sh full`.

## Kunci enkripsi

- `BACKUP_ENCRYPTION_PASSPHRASE` di `.env`. Untuk `.env` yang sudah ada:
  `python infrastructure/scripts/init_env.py --add-missing`.
- **Simpan kunci ini juga di password manager.** Kalau laptop hilang atau rusak, salinan di Telegram hanya
  bisa dibuka dengan kunci itu.
- Tanpa kunci, job salinan mingguan gagal dan notifier mengirim alert.

## Salinan manual ke USB atau PC

Pelengkap salinan di Telegram. Salinan terenkripsi bisa disalin tanpa `sudo`:

```bash
cp backups/offsite/*.enc /media/$USER/NAMA_USB/
```

Dump penuh mingguan tidak terenkripsi. Bila ikut disalin, simpan USB-nya di tempat aman:

```bash
sudo cp backups/weekly/*.dump backups/weekly/*.dump.sha256 /media/$USER/NAMA_USB/
```

## Membuka salinan dari Telegram

Unduh file `.enc` dari chat, lalu (Linux/macOS, atau Git Bash di Windows):

```bash
openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 \
  -in crypto_intel-critical-YYYYMMDDTHHMMSSWIB.dump.enc -out crypto_intel-critical.dump
pg_restore --list crypto_intel-critical.dump | head    # cek isinya
```

## Memulihkan

Selalu ambil backup baru sebelum memulihkan apa pun (`backup-now.sh full`), supaya keadaan sekarang tidak
hilang bila pemulihan salah.

### Melihat isi backup tanpa menyentuh database utama

```bash
docker compose exec timescaledb createdb -U postgres -O crypto_intel_owner crypto_intel_inspect
docker compose run --rm -T --entrypoint sh backup -c '
  f=$(ls -1t /backups/daily/*.dump | head -n 1)
  pg_restore --list "$f" | awk "!((\$4 == \"SCHEMA\" && \$6 == \"public\") || (\$4 == \"COMMENT\" && \$6 == \"SCHEMA\"))" > /tmp/toc
  pg_restore --no-owner --no-privileges --use-list=/tmp/toc --dbname=crypto_intel_inspect "$f"'
# selesai: docker compose exec timescaledb dropdb -U postgres crypto_intel_inspect
```

### Pemulihan penuh (database hilang atau rusak)

Memakai dump penuh mingguan. Versi TimescaleDB harus sama (sekarang 2.32.2).

```bash
docker compose stop ingestor analysis notifier backup
docker compose exec timescaledb psql -U postgres -c "DROP DATABASE crypto_intel WITH (FORCE)"
docker compose exec timescaledb psql -U postgres -c "CREATE DATABASE crypto_intel OWNER crypto_intel_owner"
docker compose exec timescaledb psql -U postgres -d crypto_intel \
  -c "CREATE EXTENSION IF NOT EXISTS timescaledb" -c "SELECT timescaledb_pre_restore()"
docker compose run --rm -T --entrypoint sh backup -c '
  f=$(ls -1t /backups/weekly/*.dump | head -n 1)
  PGUSER=postgres PGPASSWORD="$BACKUP_SUPERUSER_PASSWORD" pg_restore --dbname=crypto_intel "$f"'
docker compose exec timescaledb psql -U postgres -d crypto_intel -c "SELECT timescaledb_post_restore()"
docker compose up -d
```

Data yang lebih baru dari dump penuh (misalnya transaksi setelah Minggu) ada di dump harian. Cara
menggabungkannya untuk tabel portofolio ditulis di milestone M2, setelah tabel itu ada. Latihan pemulihan
penuh dijadwalkan di Phase 6 pada PC dev.

## Catatan

- Uji restore membandingkan tabel referensi (aset, market, watchlist, versi migrasi) secara persis: jumlah
  baris dan checksum isi. Tabel lain terus bertambah setelah dump dibuat, jadi syaratnya: baris di hasil
  restore tidak boleh lebih banyak dari database aktif.
- Uji restore memakai superuser hanya untuk membuat dan menghapus database sementara.
- Di drive Windows lewat WSL (PC dev) izin file tidak bisa diatur; di laptop Linux izinnya `600`.
- Container backup berjalan sebagai root tanpa capability kecuali `DAC_OVERRIDE`, supaya bisa menulis ke
  `backups/` milik user. Diuji di ext4 dengan user non-root: dump, uji restore, salinan terenkripsi, dan
  pengiriman salinan oleh notifier berjalan.

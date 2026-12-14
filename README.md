# Crypto Market Intelligence & Risk Monitoring

Layanan latar belakang 24/7 yang memantau pasar kripto dan berita, lalu mengirim laporan berbasis data ke
Telegram. Arahnya: asisten pribadi lewat Telegram untuk catatan portofolio dan manajemen risiko. **Sistem ini
informational: tidak pernah mengeksekusi transaksi dan tidak menyimpan API key exchange.**

Status per 10 Des 2026: M0 (backup, deploy), M1 (perintah Telegram `/status`, `/help`), M2 (ledger portofolio:
`/beli`, `/jual`, `/riwayat`, dan lainnya), dan inti M3 (nilai pasar: `/portfolio`, `/profit`, `/detail`)
selesai. Aturan sinyal BELI/JUAL v1 hanya berjalan sebagai paper trading karena gagal uji, jadi tidak dikirim.
Berikutnya M4 (Notification Orchestrator). Status lengkap, mesin yang dipakai, dan cara melanjutkan:
[`docs/HANDOFF.md`](docs/HANDOFF.md).

Rencana upgrade: [`docs/upgrade/IMPLEMENTATION_PLAN.md`](docs/upgrade/IMPLEMENTATION_PLAN.md). Rencana awal:
[`docs/blueprint/01-implementation-blueprint.md`](docs/blueprint/01-implementation-blueprint.md).

## Komponen

| Service | Fungsi saat ini |
|---|---|
| `timescaledb` | PostgreSQL 16 + TimescaleDB |
| `redis` | Redis Streams (event bus), state circuit breaker dan rate limiter bersama |
| `backup-premigrate` | Job sekali jalan: dump penting sebelum setiap migrasi. Bila gagal, migrasi tidak jalan |
| `migrate` | Job sekali jalan: migrasi database + seed watchlist |
| `backup` | Backup penting harian, backup penuh mingguan, salinan terenkripsi mingguan, uji restore bulanan |
| `ingestor` | Candle Binance 7 timeframe (backfill, WebSocket live, perbaikan gap otomatis); order book Binance (sampel 30 detik, snapshot dalam 5 menit); candle IDR dari Indodax (polling tiap menit); cek silang harga dengan OKX (30 detik) dan CoinGecko (5 menit) |
| `analysis` | Alert #2 pergerakan harga signifikan dan #3 anomali volume, dengan konfirmasi multi-timeframe, cooldown, dan shadow mode. Mencatat sinyal BELI/JUAL v1 untuk paper trading (tidak dikirim) |
| `notifier` | Satu-satunya pengirim pesan Telegram: antrean notifikasi, alert service, sumber data, database, dan backup, laporan kesehatan harian 07:00 WIB, salinan backup mingguan |
| `bot` | Satu-satunya penerima pesan Telegram: `/status`, `/help`, dan perintah portofolio (catat beli/jual, nilai pasar, P/L) dari chat pribadi |
| `news` | Ringkasan berita tiap 15 menit, mati secara default selama uji paper trading (`NEWS_DIGEST_ENABLED`). Gemini hanya meringkas judul; angka pasar dihitung dari candle |
| `paper` | Uji paper trading 30 hari dengan uang virtual Rp500.000: keputusan tiap 4 jam, benchmark, laporan harian dan mingguan, pemeriksaan ulang otomatis |

## Menjalankan (localhost dengan Docker di WSL2, atau VPS Linux)

```bash
python infrastructure/scripts/init_env.py   # sekali: membuat .env dengan password acak
docker compose up -d --build
bash infrastructure/scripts/status.sh       # status container, migrasi, watchlist, event terakhir
bash infrastructure/scripts/market-status.sh # candle, lubang, order book, alert 24 jam, heartbeat sumber
```

Docker Engine dipasang dengan `sudo bash infrastructure/scripts/install-docker-ubuntu.sh`. Satu token bot
Telegram hanya untuk satu stack yang berjalan ([`docs/HANDOFF.md` §3](docs/HANDOFF.md#3-mesin-dan-bot)).
Detail deployment: [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md).

## Pengujian

```bash
# Unit test (tanpa Docker), dari folder backend/
python -m pytest

# Unit + integration test dengan TimescaleDB dan Redis sementara
docker compose -f compose.test.yaml run --rm --build tests
docker compose -f compose.test.yaml down -v

# Uji pemulihan terhadap stack yang sedang berjalan (graceful stop, crash, restart Redis)
sudo bash infrastructure/scripts/recovery-smoke.sh
```

Detail: [`docs/TESTING.md`](docs/TESTING.md). Pemeriksaan lengkap sebelum commit:
[`docs/HANDOFF.md` §5](docs/HANDOFF.md#5-pemeriksaan-sebelum-commit).

## Dokumentasi

- [Handoff: status dan cara melanjutkan](docs/HANDOFF.md)
- [Arsitektur](docs/ARCHITECTURE.md)
- [Database](docs/DATABASE.md)
- [Deployment](docs/DEPLOYMENT.md)
- [Backup](docs/BACKUP.md)
- [Bot Telegram](docs/BOT.md)
- [Portofolio lewat Telegram](docs/PORTFOLIO.md)
- [Paper trading 30 hari](docs/paper-trading/BLUEPRINT.md) dan [cara menjalankannya](docs/paper-trading/OPERATIONS.md)
- [Sinyal BELI/JUAL dan paper trading](docs/SIGNALS.md)
- [Testing](docs/TESTING.md)
- [Rencana upgrade](docs/upgrade/IMPLEMENTATION_PLAN.md) dan [catatan kerja](docs/upgrade/PHASE5_WORKLOG.md)
- [Assessment kode lama](docs/blueprint/00-architecture-assessment.md)

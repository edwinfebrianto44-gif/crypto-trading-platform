# Crypto Market Intelligence & Risk Monitoring

Layanan latar belakang 24/7 yang memantau pasar kripto, berita, dan sentimen komunitas, lalu mengirim laporan
berbasis data ke Telegram. **Sistem ini informational: tidak pernah mengeksekusi transaksi dan tidak menyimpan
API key exchange.**

Status: **Fase 0 selesai; konstruksi Fase 1 selesai**: notifikasi Telegram, candle Binance, order book (spread dan
depth), pasangan IDR dari Indodax, cek silang harga dengan OKX dan CoinGecko, serta alert pergerakan harga dan
anomali volume dalam shadow mode berjalan. Sisa Fase 1: uji stabilitas 72 jam (sedang berjalan). Progres:
[`docs/blueprint/03-phase1-worklog.md`](docs/blueprint/03-phase1-worklog.md).
Rencana lengkap: [`docs/blueprint/01-implementation-blueprint.md`](docs/blueprint/01-implementation-blueprint.md).

## Komponen

| Service | Fungsi saat ini |
|---|---|
| `timescaledb` | PostgreSQL 16 + TimescaleDB |
| `redis` | Redis Streams (event bus), state circuit breaker dan rate limiter bersama |
| `migrate` | Job sekali jalan: migrasi database + seed watchlist |
| `ingestor` | Candle Binance 7 timeframe (backfill, WebSocket live, perbaikan gap otomatis); order book Binance (sampel 30 detik, snapshot dalam 5 menit); candle IDR dari Indodax (polling tiap menit); cek silang harga dengan OKX (30 detik) dan CoinGecko (5 menit) |
| `analysis` | Alert #2 pergerakan harga signifikan dan #3 anomali volume, dengan konfirmasi multi-timeframe, cooldown, dan shadow mode |
| `notifier` | Satu-satunya yang bicara ke Telegram: antrean notifikasi, alert service/sumber data mati dan pulih, laporan kesehatan harian 07:00 WIB |

## Menjalankan (localhost dengan Docker di WSL2, atau VPS Linux)

```bash
python infrastructure/scripts/init_env.py   # sekali: membuat .env dengan password acak
docker compose up -d --build
bash infrastructure/scripts/status.sh       # status container, migrasi, watchlist, event terakhir
bash infrastructure/scripts/market-status.sh # candle, lubang, order book, alert 24 jam, heartbeat sumber
```

Docker Engine dipasang dengan `sudo bash infrastructure/scripts/install-docker-ubuntu.sh`.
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

Detail: [`docs/TESTING.md`](docs/TESTING.md).

## Dokumentasi

- [Arsitektur](docs/ARCHITECTURE.md)
- [Database](docs/DATABASE.md)
- [Deployment](docs/DEPLOYMENT.md)
- [Testing](docs/TESTING.md)
- [Assessment kode lama](docs/blueprint/00-architecture-assessment.md)

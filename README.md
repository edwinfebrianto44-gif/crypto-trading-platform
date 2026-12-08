# Crypto Market Intelligence & Risk Monitoring

Layanan latar belakang 24/7 yang memantau pasar kripto, berita, dan sentimen komunitas, lalu mengirim laporan
berbasis data ke Telegram. **Sistem ini informational: tidak pernah mengeksekusi transaksi dan tidak menyimpan
API key exchange.**

Status: **Fase 0 selesai; Fase 1 sebagian** (notifikasi Telegram dan candle Binance berjalan). Order book,
pasangan IDR, dan alert pergerakan harga/volume menyusul. Progres: [`docs/blueprint/03-phase1-worklog.md`](docs/blueprint/03-phase1-worklog.md).
Rencana lengkap: [`docs/blueprint/01-implementation-blueprint.md`](docs/blueprint/01-implementation-blueprint.md).

## Komponen

| Service | Fungsi saat ini |
|---|---|
| `timescaledb` | PostgreSQL 16 + TimescaleDB |
| `redis` | Redis Streams (event bus), state circuit breaker dan rate limiter bersama |
| `migrate` | Job sekali jalan: migrasi database + seed watchlist |
| `ingestor` | Candle Binance 7 timeframe untuk watchlist: backfill riwayat, WebSocket live, perbaikan gap otomatis |
| `analysis` | Placeholder dengan runtime lengkap; agen analisis menyusul di Fase 2 |
| `notifier` | Satu-satunya yang bicara ke Telegram: antrean notifikasi, alert service/sumber data mati dan pulih, laporan kesehatan harian 07:00 WIB |

## Menjalankan (localhost dengan Docker di WSL2, atau VPS Linux)

```bash
python infrastructure/scripts/init_env.py   # sekali: membuat .env dengan password acak
docker compose up -d --build
bash infrastructure/scripts/status.sh       # status container, migrasi, watchlist, event terakhir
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

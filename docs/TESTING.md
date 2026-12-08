# Testing

| Lapisan | Perintah | Butuh |
|---|---|---|
| Lint, format, tipe | `ruff format --check app alembic tests`, `ruff check app alembic tests`, `mypy` (dari `backend/`) | Python 3.12 |
| Unit | `python -m pytest` (dari `backend/`) | Python 3.12 |
| Unit + integration | `docker compose -f compose.test.yaml run --rm --build tests` | Docker |
| Recovery (stack berjalan) | `sudo bash infrastructure/scripts/recovery-smoke.sh` | Docker, root |
| Supply chain | `pip-audit -r requirements.txt` | Python 3.12 |

Test bertanda `integration` otomatis dilewati kecuali `RUN_INTEGRATION=1` (di-set oleh `compose.test.yaml`).
Stack test memakai TimescaleDB dan Redis sendiri di tmpfs, tanpa port host, dan dihapus dengan
`docker compose -f compose.test.yaml down -v`. Fixture menolak berjalan bila nama database tidak berakhiran
`_test` atau Redis bukan DB 15, agar test tidak pernah menyentuh data nyata.

## Hasil Fase 1 slice 2a: candle Binance (2026-12-08)

| Suite | Hasil |
|---|---|
| Unit (Windows, lokal) | 153 passed, 18 skipped |
| Unit + integration (container) | 202 passed |
| Baru | timeframe dan alignment mingguan, validasi candle (payload asli Binance, termasuk candle 2018-02-08 yang berakhir lebih awal), klien REST (weight, 429/418/5xx, circuit breaker, baris rusak dilewati), stream WebSocket dengan server palsu (hanya candle tertutup, reconnect, `serverShutdown`, koneksi diam, rotasi 24 jam), backfill dan perbaikan gap terhadap database nyata (lubang di tengah, backfill terputus, outage melebihi jendela, gap exchange, listing baru, candle live sebelum backfill) |
| Uji ujung ke ujung | `alert-smoke.sh` (service mati/pulih), `source-failure-smoke.sh` (sumber data gagal/pulih + perbaikan gap), `recovery-smoke.sh` |

Skrip ujung ke ujung mengirim pesan Telegram sungguhan.

## Hasil Fase 1 slice 1: notifikasi Telegram (2026-12-08)

| Suite | Hasil |
|---|---|
| Unit (Windows, lokal) | 115 passed, 37 skipped (varian integration) |
| Unit + integration (container) | 152 passed |
| Baru | klien Telegram (HTTP mock: 429 + `retry_after`, 5xx, 4xx permanen, timeout, token tidak bocor di error), template (escape HTML, WIB, pemotongan 4096), health monitor (restart singkat diam, alert sekali, pulih, restart notifier), delivery terhadap database nyata (idempoten, expired, ditolak permanen, transien lalu menyerah), query laporan harian |

## Hasil Fase 0 (2026-12-08)

| Suite | Hasil |
|---|---|
| Unit (Windows, lokal) | 80 passed, 31 skipped (varian integration) |
| Unit + integration (container) | 111 passed |
| Recovery smoke | graceful stop, crash SIGKILL, restart Redis: semua lulus |
| ruff, mypy `--strict` | bersih |
| pip-audit | tidak ada kerentanan yang diketahui |

## Cakupan per kategori wajib

| Kategori (brief §11) | Fase 0 | Fase berikutnya |
|---|---|---|
| Unit tests | config, logging/redaksi, backoff, circuit breaker, rate limiter, watchdog, heartbeat, envelope, lifecycle, schema watchlist | indikator, agen, template |
| Integration tests | migrasi naik/turun, hypertable + retensi, hak akses role, drift model vs migrasi, seed idempoten, bus (ack, redelivery, DLQ, reclaim), persistensi event notifier | pipeline market → analisis → alert |
| API failure tests | retry dan backoff, klasifikasi error startup | konektor Binance/RSS/Bluesky dengan server palsu |
| Rate limit tests | token bucket (memori dan Redis), `Retry-After` | weight Binance, `retry_after` Telegram |
| Data validation tests | envelope, watchlist, konfigurasi | invarian OHLC, alignment waktu, gap |
| Notification tests | – | Fase 1 |
| Backtesting indikator | – | Fase 2 |
| False positive analysis | – | Fase 3 |
| System recovery tests | `recovery-smoke.sh`, lifecycle (crash, loop macet, batas waktu shutdown) | reconnect WebSocket, gap repair |

Skenario circuit breaker dan rate limiter dijalankan terhadap dua implementasi (memori dan skrip Lua di Redis)
untuk memastikan keduanya menjalankan state machine yang sama.

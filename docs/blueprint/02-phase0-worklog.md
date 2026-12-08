# Fase 0: Worklog

## Keputusan (jawaban user, 2026-12-08)

| ID | Jawaban | Dampak ke implementasi |
|---|---|---|
| D1 | Ya | Bangun di working tree kosong, porting selektif. Tidak ada kode trading. |
| D2 | Sementara localhost, nanti VPS | Docker Engine di WSL2 (Ubuntu 24.04). Compose harus portable ke VPS Linux. |
| D3 | Ya | Watchlist awal BTC, ETH, SOL, BNB, XRP vs USDT; pasangan IDR menyusul di Fase 1 setelah sumber IDR diverifikasi. |
| D4 | Gratis saja | Bluesky Jetstream + Fear & Greed. X tidak dibangun. |
| D5 | LLM untuk ringkasan berita, budget minim | Fase 4. Provider via API kompatibel OpenAI, hard cap bulanan kecil. |
| D6 | Chat pribadi | Satu chat ID tujuan + allowlist user ID. |
| D7 | Tidak perlu frontend | Tidak ada service `api`/dashboard. Healthcheck via heartbeat file; status via Telegram (Fase 1). |
| D8 | Ya, ada deployment lama | Isolasi total: project name `crypto-intel`, volume sendiri, tanpa port host. Port lokal yang sudah terpakai: 80 (httpd), 3000 (node), 6379 (memurai). |
| Docker | Boleh dipasang | Docker Engine 29.10.1 + Compose v5.8.1 terpasang di WSL Ubuntu-24.04 (lisensi Apache 2.0; Docker Desktop tidak dipakai karena syarat lisensi perusahaan besar). |

## Lingkungan

- Windows 11 Home, RAM 15,6 GB, shell tidak elevated.
- WSL2 Ubuntu-24.04, systemd aktif, VM 7,7 GB RAM, 12 CPU.
- Python lokal 3.12.10 (untuk unit test). Integration test berjalan di container.
- Catatan: WSL mematikan distro saat idle. Untuk 24/7 di localhost perlu `instanceIdleTimeout=-1` di `%USERPROFILE%\.wslconfig` (belum diubah, perlu persetujuan user).

## Versi yang dipin

| Komponen | Versi |
|---|---|
| Image Python | `python:3.12.16-slim-bookworm` |
| TimescaleDB | `timescale/timescaledb:2.32.2-pg16` |
| Redis | `redis:7.4.12-alpine` |
| sqlalchemy[asyncio] | 2.1.10 |
| asyncpg | 0.32.0 |
| alembic | 1.20.1 |
| redis (redis-py) | 8.2.0 |
| pydantic / pydantic-settings | 2.14.4 / 2.16.4 |
| structlog | 26.1.0 |
| pyyaml | 6.0.4 |
| pytest / pytest-asyncio | 9.2.0 / 1.5.0 |
| ruff / mypy | 0.17.6 / 2.4.1 |
| pip-audit | 2.10.1 |

## File Fase 0

- [x] `.gitattributes`, `.gitignore`, `.env.example`, `README.md`, `compose.yaml`, `compose.test.yaml`
- [x] `infrastructure/db/init/10-roles.sh`, `infrastructure/scripts/` (`install-docker-ubuntu.sh`, `init_env.py`, `status.sh`, `recovery-smoke.sh`)
- [x] `config/watchlist.yaml`
- [x] `backend/`: `pyproject.toml`, `requirements*.txt`, `Dockerfile` (target `runtime` dan `dev`), `.dockerignore`, `alembic.ini`
- [x] `backend/app/core`: config, logging, clock, db, redis, events, bus, heartbeat, lifecycle
- [x] `backend/app/core/resilience`: backoff, circuit_breaker (perbaikan B7), rate_limiter, watchdog
- [x] `backend/app/models`, `repositories`, `schemas`, `services` (idle + notifier), `cli.py`
- [x] `backend/alembic/env.py` (async) + migrasi `0001_foundation`
- [x] `backend/tests`: unit + integration
- [x] `.github/workflows/ci.yml` (branch `master`)
- [x] Dokumen: blueprint §0a, `docs/ARCHITECTURE.md`, `docs/DATABASE.md`, `docs/DEPLOYMENT.md`, `docs/TESTING.md`

## Hasil kriteria selesai

| # | Kriteria | Hasil |
|---|---|---|
| 1 | Unit test lokal | 80 passed, 31 skipped (varian integration) |
| 2 | Integration test di `compose.test.yaml` | 111 passed |
| 3 | `docker compose up` sehat, event tersimpan | semua service healthy; `migrate` exit 0; 5 aset ter-seed; event `service_started` tersimpan |
| 4 | Graceful stop exit 0 | lulus (`recovery-smoke.sh` langkah 1), plus crash SIGKILL → restart otomatis, plus restart Redis |
| 5 | ruff + mypy strict | bersih; pip-audit tanpa kerentanan |

## Catatan teknis

- CI (`ci.yml`) belum pernah berjalan di GitHub; baru tervalidasi lokal dengan perintah yang sama.
- Aksi GitHub `actions/checkout@v5` dan `actions/setup-python@v6` dipilih karena berjalan di Node 24.

## Item terbuka

| Item | Butuh |
|---|---|
| WSL mati saat idle sehingga stack berhenti tanpa graceful shutdown (terlihat 2× selama pengujian) | Persetujuan user untuk menambah `instanceIdleTimeout=-1` dan `vmIdleTimeout=-1` di `%USERPROFILE%\.wslconfig` |
| Token GitHub plaintext di `.git/config` (S1) | User me-revoke token; persetujuan untuk mengganti URL remote |
| Fase 1 butuh token bot Telegram dan chat ID | User membuat bot via @BotFather |
| Sumber pasangan IDR (D3) | Verifikasi akses dari host di awal Fase 1 |
| Folder sementara analisis: `%TEMP%\ctp-snapshot-2b25546`, `%TEMP%\ctp-venv` | Persetujuan untuk menghapus |

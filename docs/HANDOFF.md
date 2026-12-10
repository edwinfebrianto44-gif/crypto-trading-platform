# Handoff: melanjutkan project di PC lain

Dokumen ini cukup untuk melanjutkan pekerjaan tanpa riwayat chat sebelumnya. Terakhir diperbarui 2026-12-08
malam, di laptop Linux (PC kedua), setelah slice 2b Fase 1. Slice 2b ada di commit `eed1722` (healthcheck) dan commit fitur sesudahnya.

## 1. Ringkasan proyek

Layanan latar belakang 24/7 yang memantau pasar kripto dan mengirim laporan ke Telegram. **Informational:
tidak mengeksekusi transaksi dan tidak menyimpan API key exchange.** Rencana lengkap ada di
[`blueprint/01-implementation-blueprint.md`](blueprint/01-implementation-blueprint.md). Bagian §0a di dokumen itu
memuat keputusan Anda yang berlaku (mengalahkan opsi lain di dokumen).

Keputusan yang berlaku:

| ID | Keputusan |
|---|---|
| D1 | Dibangun dari nol di repo ini; kode trading lama hanya ada di commit `2b25546` |
| D2 | Localhost dulu, nanti VPS. Sejak 2026-12-08 berjalan di laptop Linux Mint (Lenovo Z480) |
| D3 | Watchlist BTC, ETH, SOL, BNB, XRP / USDT, plus pasangan IDR (dari Indodax, lihat worklog Fase 1) |
| D4 | Hanya sumber gratis (Bluesky + Fear & Greed; tanpa X dan Reddit) |
| D5 | LLM hanya untuk ringkasan berita HIGH/CRITICAL, budget sangat kecil |
| D6 | Telegram ke chat pribadi |
| D7 | Tanpa frontend/dashboard; status lewat Telegram dan skrip |
| D8 | Ada deployment lama di mesin pertama; stack ini terisolasi (project Compose `crypto-intel`) |

## 2. Status per 2026-12-08 malam

**Selesai dan berjalan (laptop Linux):**
- Fase 0: runtime service, event bus Redis Streams, circuit breaker/rate limiter/backoff, logging dengan redaksi
  rahasia, migrasi Alembic (0001-0006), Docker Compose, CI.
- Fase 1: notifikasi Telegram (antrean, retry, alert service dan sumber data mati/pulih, laporan kesehatan
  harian 07:00 WIB); candle Binance (5 pasangan x 7 timeframe); order book Binance (spread, depth ±1%/±2%);
  candle IDR Indodax (5 pasangan x 6 timeframe); cek silang harga dengan OKX dan CoinGecko
  (`PRICE_DIVERGENCE`); alert #2 pergerakan harga dan #3 anomali volume dalam shadow mode (service `analysis`).
- 302 test lulus (unit + integration di container). ruff, mypy `--strict`, dan pip-audit bersih.

**Belum dikerjakan:**

| Urutan | Pekerjaan | Rujukan |
|---|---|---|
| 1 | Uji stabilitas 72 jam tanpa gap yang tidak terperbaiki (kriteria selesai Fase 1); dimulai 2026-12-09 03:22 WIB, selesai paling cepat 2026-12-12 03:22 WIB. Cek dengan `market-status.sh` | Blueprint §14 |
| 2 | Setelah sekitar 2 minggu shadow mode: tinjau tabel `alerts` (`metrics.detector_version = 2`), kalibrasi ambang, lalu `ALERT_SHADOW_MODE=false` | Blueprint §7, worklog Fase 1 |
| 3 | Fase 2: Technical Analysis Agent | Blueprint §6B |
| 4 | Fase 3-6: Risk, Audit, News, Sentiment, laporan mingguan, backup, runbook | Blueprint §14 |

Stack di PC pertama (Windows/WSL) harus tetap mati selama laptop ini memakai bot yang sama (lihat bagian 3).

## 3. Menyiapkan PC baru

Prasyarat: Git, Python 3.12, Docker Engine + Compose v2. Di Windows, Docker Engine dipasang di WSL2 Ubuntu
(`sudo bash infrastructure/scripts/install-docker-ubuntu.sh`). Docker Desktop tidak dipakai karena lisensinya.

```bash
git clone https://github.com/edwinfebrianto44-gif/crypto-trading-platform.git
cd crypto-trading-platform
python3 infrastructure/scripts/init_env.py        # membuat .env dengan password acak (git-ignored)
```

Lalu isi dua nilai Telegram di `.env`. **File `.env` tidak ada di git dan tidak ikut berpindah**, jadi buat ulang:

| Variabel | Cara mengisi |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Token **baru** dari @BotFather (`/revoke` lalu salin token baru). Token lama pernah dikirim lewat chat, anggap sudah bocor. |
| `TELEGRAM_CHAT_ID` | `248936256` (chat pribadi Anda dengan bot). Kalau bot diganti: tekan Start di bot baru, lalu jalankan `docker compose run --rm --no-deps notifier python -m app.cli telegram-chats`. |

Jalankan dan verifikasi:

```bash
bash infrastructure/scripts/check-sources.sh   # sumber data mana yang terjangkau dari jaringan ini
docker compose up -d --build
bash infrastructure/scripts/status.sh          # container, migrasi, watchlist, event, notifikasi
bash infrastructure/scripts/market-status.sh   # cakupan candle dan jumlah lubang (harus 0)
```

Backfill riwayat butuh beberapa menit dan otomatis (35 hari 1m sampai 10 tahun 1d/1w). Data di PC pertama
tersimpan di volume Docker lokal dan **tidak ikut** ke PC baru; PC baru mengambilnya ulang dari Binance.

**Penting: jangan menjalankan stack di dua PC sekaligus dengan bot yang sama.** Keduanya akan mengirim alert
dan laporan harian ganda. Service `bot` di kedua PC juga berebut pesan masuk, dan masing-masing mengirim alert
"BOT TIDAK BISA MENERIMA PERINTAH" ([`BOT.md`](BOT.md)). Hentikan stack di PC pertama (`docker compose stop`)
sebelum menyalakan yang baru.

## 4. Hal yang perlu dicek di jaringan baru

- `check-sources.sh` harus menunjukkan `data-api.binance.vision`, `data-stream.binance.vision`, dan Telegram
  terjangkau. Di jaringan pertama, sebagian besar domain kripto (Binance utama, CoinGecko, Indodax, Kraken,
  Coinbase, OKX, Bybit, KuCoin) dicegat firewall FortiGate (penerbit sertifikat: Fortinet). Jangan melewati
  kontrol seperti itu; pakai jaringan lain.
- Kalau di jaringan baru exchange pembanding dan CoinGecko terjangkau, fitur pembanding harga bisa dibangun
  (Blueprint §4.3, deviasi antar-exchange).
- Untuk 24/7 di Windows/WSL, perlu `%USERPROFILE%\.wslconfig` dengan `instanceIdleTimeout=-1` dan
  `vmIdleTimeout=-1` (lihat `docs/DEPLOYMENT.md`). File itu ada di luar repo, jadi atur ulang di PC baru.

## 5. Perintah yang sering dipakai

| Tujuan | Perintah |
|---|---|
| Unit test lokal | `cd backend && python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt && .venv/bin/python -m pytest` (Windows: `.venv\Scripts\python.exe`) |
| Unit + integration test | `docker compose -f compose.test.yaml run --rm --build tests` lalu `docker compose -f compose.test.yaml down -v` |
| Lint, format, tipe | dari `backend/`: `ruff format app alembic tests`, `ruff check app alembic tests`, `mypy` |
| Log satu service | `docker compose logs -f --tail 100 ingestor` |
| Deploy versi baru (dengan rollback otomatis) | `bash infrastructure/scripts/deploy.sh` ([`DEPLOYMENT.md`](DEPLOYMENT.md#memperbarui-ke-versi-baru)) |
| Paper trading sinyal BELI/JUAL | `docker compose run --rm --no-deps analysis python -m app.cli signals-report` ([`SIGNALS.md`](SIGNALS.md)) |
| Status sistem dari HP | kirim `/status` ke bot ([`BOT.md`](BOT.md)) |
| Kirim pesan uji Telegram | `docker compose run --rm --no-deps notifier python -m app.cli send-test-message` |
| Uji alert service mati/pulih | `bash infrastructure/scripts/alert-smoke.sh` (mengirim 2 pesan nyata) |
| Uji alert sumber data gagal | `bash infrastructure/scripts/source-failure-smoke.sh` (2 pesan nyata, sekitar 7 menit) |
| Uji pemulihan (stop, crash, restart Redis) | `sudo bash infrastructure/scripts/recovery-smoke.sh` |
| Ubah watchlist | edit `config/watchlist.yaml`, lalu `docker compose run --rm migrate` dan `docker compose restart ingestor analysis` |
| Status data pasar | `bash infrastructure/scripts/market-status.sh` |
| Alert pasar terakhir | `docker compose exec -T timescaledb psql -U postgres -d crypto_intel -c "SELECT created_at, asset, kind, timeframe, severity, status, suppression_reason FROM alerts ORDER BY created_at DESC LIMIT 20"` |

## 6. Peta kode

```
backend/app/
  core/            config, logging, bus (Redis Streams), lifecycle (runtime service), resilience/, heartbeat
  market/          timeframes, candles (validasi), sync (backfill + perbaikan gap), orderbook, books (sampling),
                   crosscheck + price_checker (PRICE_DIVERGENCE)
  connectors/binance/   rest.py (klines, depth), stream.py (kline dan depth20)
  connectors/indodax/   rest.py (OHLC history untuk pasangan IDR)
  connectors/okx/, connectors/coingecko/   harga pembanding
  analysis/        detectors (#2, #3), gate (konfirmasi, cooldown, shadow mode), engine
  notifier/        telegram client, templates, delivery (outbox), health (monitor service dan sumber), reports
  services/        ingestor.py, analysis.py, notifier.py, idle.py (dipakai test runtime), __main__.py
  models/ repositories/ schemas/   tabel, query, validasi file konfigurasi
  cli.py           healthcheck, seed-watchlist, telegram-chats, send-test-message, check-config
backend/alembic/versions/          0001 foundation, 0002 notifications, 0003 candles, 0004 orderbook,
                                   0005 candles optional fields, 0006 alerts, 0007 price checks
backend/tests/{unit,integration}/
config/watchlist.yaml              aset dan market yang dipantau
infrastructure/                    skrip operasional, init database
```

Pola untuk menambah fitur baru:
- Producer mengirim `NotificationRequest` ke stream `alerts.outbox` lewat `request_notification(...)`; template
  dan escape HTML ada di `notifier/templates.py` (tambahkan jenis di `NotificationKind` dan renderer-nya).
- Sumber data baru: tulis heartbeat Redis `src:<nama>` (field `ts`) dan daftarkan nama di
  `NOTIFY_MONITORED_SOURCES`; alert gagal dan pulih otomatis.
- Loop baru di service wajib mendaftar ke watchdog (`ctx.watchdog.register/beat`).
- Tabel time-series baru: hypertable lewat migrasi manual (autogenerate tidak mengenali objek TimescaleDB).
  Tambahkan nama tabel ke `APP_TABLES` di `tests/integration/conftest.py`.

## 7. Jebakan yang sudah ditemui

- **Kutip bertingkat PowerShell ke WSL ke bash gagal.** Taruh logika di file `.sh` dan panggil
  `wsl ... -- bash infrastructure/scripts/<skrip>.sh`.
- **Kode keluar dari `wsl` lewat pipa bisa salah.** Simpan output ke variabel dulu, baca `$LASTEXITCODE` sesudahnya.
- **`.env` harus berakhiran baris LF.** `init_env.py` sudah menulis LF; hindari mengedit dengan editor yang
  mengubahnya ke CRLF.
- **Candle bisa berakhir lebih awal dari periodenya** (contoh BTCUSDT 1d, 2018-02-08, trading dihentikan).
  Itu data nyata dan disimpan apa adanya (`is_complete=False`); jangan ditolak.
- **Candle live bisa tersimpan sebelum backfill.** Logika sync memakai kondisi seluruh riwayat, bukan hanya
  candle terbaru.
- **Pengecekan lubang candle** dengan `market-status.sh` harus selalu 0 di semua seri.
- **Redis uji memakai DB 15 dan database uji berakhiran `_test`.** Fixture menolak berjalan di tempat lain.
- **Aturan lint:** panjang baris 110, aturan `TC` (import type-checking) sengaja tidak dipakai karena SQLAlchemy
  dan pydantic membutuhkan import saat runtime.
- **Alert sumber data** dikirim sekitar 2,5 menit setelah candle 1m terakhir, dan ditahan saat ingestor sendiri
  mati supaya satu gangguan tidak menghasilkan dua alert.
- **Pesan "Crypto Intel aktif"** dikirim setiap notifier start, maksimal sekali per 10 menit. Untuk deploy yang
  tidak mengubah notifier, pakai `docker compose up -d --build ingestor analysis` agar notifier tidak restart.
- **Healthcheck database lewat TCP.** `pg_isready` lewat socket melapor sehat saat server init sementara masih
  berjalan, sehingga `migrate` gagal pada start pertama dengan volume kosong.
- **Indodax membatasi rentang waktu per respons** (9 hari untuk 1m-15m, 27 hari untuk 1h) dan mengembalikan bagian
  terbaru saja. Jendela request harus di bawah batas itu (`MAX_SPAN_MS`), kalau tidak terjadi lubang.
- **Sumber data yang dipantau** (`NOTIFY_MONITORED_SOURCES`, default
  `binance.ws,binance.book,indodax.rest,okx.rest,coingecko`) harus sesuai watchlist. Sumber yang tidak pernah menulis heartbeat akan memicu alert "DATA SOURCE FAILURE".
- **Kolom `quote_volume`, `trades`, `taker_buy_*` NULL untuk candle Indodax.** Kode analisis tidak boleh
  menganggapnya selalu ada.

## 8. Tindakan manual yang masih menunggu Anda

1. Revoke token GitHub lama di GitHub (Settings, Developer settings, Personal access tokens). URL remote sudah
   bersih, tetapi tokennya masih berlaku sampai di-revoke.
2. Buat token bot Telegram baru lewat @BotFather (`/revoke`) dan isi ke `.env` PC baru, kalau belum. Di laptop
   ini `.env` sudah berisi token dan chat ID, dan pengiriman berhasil; saya tidak bisa memastikan apakah token itu
   sudah yang baru.
3. Opsional: Task Scheduler Windows agar WSL dan stack jalan otomatis saat login.
4. CI di GitHub hijau untuk `762f60c` dan `ec36261` (dicek 2026-12-08). Cek lagi tab Actions untuk commit slice 2b setelah push.

## 9. Prompt untuk melanjutkan bersama asisten AI

Salin ke sesi baru:

> Saya melanjutkan project `crypto-trading-platform`. Baca `docs/HANDOFF.md`, `docs/blueprint/01-implementation-blueprint.md`
> (terutama §0a dan §14), dan `docs/blueprint/03-phase1-worklog.md`. Lanjutkan Fase 1 dari "Belum dikerjakan"
> urutan 1: periksa hasil uji stabilitas 72 jam, lalu lanjut ke Fase 2 (Technical Analysis Agent).
> Jangan commit atau push tanpa saya minta. Jangan mengubah konfigurasi produksi tanpa persetujuan. Setiap
> perubahan harus punya test, dan jalankan `ruff`, `mypy`, serta test container sebelum melapor selesai.

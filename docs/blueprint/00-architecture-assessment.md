# Architecture Assessment: `crypto-trading-platform`

| | |
|---|---|
| Tanggal | 2026-12-08 |
| Basis analisis | commit `2b25546` "feat: complete production-ready crypto trading platform (phases 1-8)", 136 file |
| HEAD saat ini | `7b29708` "chore: remove all project contents for rebuild" (lokal, belum di-push) |
| Metode | membaca seluruh file, lalu verifikasi runtime di virtualenv sementara di luar repo (lihat Lampiran A) |

Legenda verifikasi: **✅** = dibuktikan dengan menjalankan kode, **📖** = dari pembacaan kode.

---

## 1. Ringkasan temuan

1. **Working tree saat ini kosong.** Commit `7b29708` menghapus semua file. Branch `master` lebih maju 1 commit dari `origin/master`, jadi penghapusan itu belum ada di GitHub. Isi lama masih utuh di commit `2b25546`.
2. **Project lama adalah bot eksekusi order**, bukan sistem market intelligence: TradingView webhook → Celery → order ke Binance Spot/Futures atau paper trading. Tidak ada modul berita, sentimen, indikator teknikal, analisis risiko pasar, atau Telegram.
3. **Kode lama tidak bisa di-build dan tidak bisa berjalan apa adanya** (✅):
   - `ccxt==4.4.54` tidak tersedia di PyPI, sehingga `pip install -r requirements.txt` gagal dan image Docker backend tidak bisa dibuat.
   - Konfigurasi mapper SQLAlchemy gagal (`NoForeignKeysError` pada `User.sessions`). Akibatnya setiap query ORM (register, login, strategi, webhook) akan error 500.
   - `alembic/env.py` mengganti driver ke `psycopg2`, yang tidak ada di requirements, sehingga `alembic upgrade head` gagal.
4. **Test:** 17 unit test lulus, semuanya untuk fungsi murni (risk calculation, decimal, state machine, circuit breaker). Tidak ada test API, database, worker, atau integrasi exchange.
5. **CI tidak pernah berjalan.** Workflow hanya terpicu di branch `main`/`develop`, sedangkan repo memakai `master`. Jika dijalankan, langkah `ruff check app/` gagal dengan 128 temuan.
6. **Bagian yang layak dipakai ulang:** pola Pydantic Settings, structlog dengan redaksi field sensitif, utilitas Decimal, pola repository, kerangka Docker Compose dan Alembic. Circuit breaker bisa dipakai setelah bug HALF_OPEN diperbaiki.
7. **Temuan keamanan paling mendesak ada di konfigurasi git lokal, bukan di kode:** URL remote `origin` di `.git/config` memuat token GitHub (`ghp_…`) dalam plaintext.

---

## 2. Stack teridentifikasi

| Lapisan | Teknologi (versi di requirements / package.json) | Catatan |
|---|---|---|
| Bahasa backend | Python 3.12 | |
| Web API | FastAPI 0.115.6, Uvicorn 0.34.0 | 26 endpoint di bawah `/api/v1` (30 route termasuk halaman docs) |
| ORM / migrasi | SQLAlchemy 2.0.36 (async) + asyncpg 0.30.0, Alembic 1.14.1 | 1 file migrasi |
| Validasi / konfigurasi | Pydantic 2.10.4, pydantic-settings 2.7.1 | |
| Background processing | Celery 5.4.0 + Redis 7 (broker db1, result db2) | hanya 2 task |
| Exchange | CCXT (pin 4.4.54, tidak ada di PyPI) | Binance Spot, USD-M Futures, paper trading |
| Keamanan | python-jose (JWT HS256), passlib + argon2, cryptography (Fernet) | |
| Logging | structlog 24.4.0 | redaksi field sensitif |
| Frontend | Next.js 16.3.3, React 19.2.8, TanStack Query, Zustand, Tailwind v4 | README menyebut Next.js 15 |
| Infrastruktur | Docker Compose (6 service), Nginx, GitHub Actions | mode development (`--reload`, `npm run dev`) |

---

## 3. Struktur database

Migrasi `001_initial_schema` membuat **16 tabel** (docstring-nya menyebut 17):

| Kelompok | Tabel |
|---|---|
| Identitas dan akses | `users`, `user_sessions`, `exchange_credentials`, `subscriptions`, `payments` |
| Trading | `strategies`, `strategy_rules`, `webhook_events`, `trading_signals`, `orders`, `order_executions`, `positions`, `trades`, `risk_settings`, `paper_accounts` |
| Audit | `audit_logs` |

Karakteristik: primary key UUID, `created_at`/`updated_at`, soft delete, payload JSONB. Semua nilai uang disimpan sebagai `VARCHAR(30)`, sehingga tidak bisa diagregasi di SQL tanpa cast.

Untuk sistem baru tidak ada tabel yang relevan: tidak ada market history, indikator, berita, sentimen, risk assessment, riwayat notifikasi, atau kesehatan sumber data. Yang relevan hanya polanya (UUID, timestamp, audit log).

---

## 4. Integrasi API yang ada

| Integrasi | Implementasi | Catatan |
|---|---|---|
| Binance Spot (trading) | `ccxt.async_support.binance`, `defaultType=spot` | butuh API key user; koneksi ditutup setelah setiap call |
| Binance USD-M Futures | sama, plus set leverage dan margin mode sebelum order | |
| Paper trading | ticker publik Binance via CCXT | fallback harga palsu 65000 bila gagal (B5) |
| TradingView webhook | `POST /api/v1/webhooks/tradingview` | validasi secret, toleransi timestamp, idempotensi `signal_id` |
| WebSocket | tidak ada | semua data lewat REST |
| Telegram, berita, media sosial, CoinGecko | tidak ada | |

---

## 5. Mekanisme background processing

- Celery prefork dengan 5 antrean (`high_priority`, `default`, `sync`, `low_priority`, `notifications`), tetapi hanya 2 task yang ada: `process_trading_signal` dan `execute_order`. Modul `sync_tasks`, `performance_tasks`, dan `notification_tasks` yang dirujuk routing (dan disebut di `docs/ARCHITECTURE.md`) tidak ada.
- Kode async dijalankan di task sinkron lewat `asyncio.get_event_loop().run_until_complete(...)` dengan engine asyncpg global per proses.
- Tidak ada scheduler (Celery beat tidak dikonfigurasi), tidak ada proses yang berjalan terus-menerus, dan tidak ada WebSocket consumer.
- Circuit breaker disimpan di memori per proses worker, jadi tidak dibagi antarproses.

Model "task pendek yang dipicu request" ini tidak cocok untuk monitoring 24/7 berbasis WebSocket dan polling adaptif.

---

## 6. Implementasi Telegram

Tidak ada. Satu-satunya jejak adalah antrean `notifications` di konfigurasi Celery yang merujuk modul yang tidak ada.

---

## 7. Bug dan technical debt

Severity: **Kritis** = mencegah sistem berjalan atau menghasilkan transaksi salah. **Tinggi** = hasil salah atau data hilang. **Sedang** dan **Rendah** sesuai dampak.

| ID | Severity | Lokasi | Masalah | Dampak | Verifikasi |
|---|---|---|---|---|---|
| B1 | Kritis | `backend/requirements.txt` | `ccxt==4.4.54` tidak ada di PyPI (yang tersedia 4.4.53 dan 4.4.57) | install dan Docker build gagal | ✅ |
| B2 | Kritis | `models/user.py` | `UserSession.user_id` tidak punya `ForeignKey` (migrasinya punya) | `configure_mappers()` → `NoForeignKeysError`; semua query ORM gagal | ✅ |
| B3 | Kritis | `alembic/env.py` | URL diubah ke driver `psycopg2` yang tidak ada di requirements | migrasi tidak bisa dijalankan | ✅ |
| B4 | Tinggi | `services/webhook_service.py`, `services/signal_service.py` | task Celery di-enqueue sebelum transaksi database di-commit | worker bisa membaca sebelum data ada, mengembalikan "not found" tanpa retry, sinyal hilang | 📖 |
| B5 | Tinggi | `integrations/exchange/paper_trading.py` | `get_price` mengembalikan 65000 untuk simbol apa pun saat API gagal | harga palsu dipakai sebagai harga fill | ✅ |
| B6 | Tinggi | `engine/order_engine.py` + paper trading | limit order dengan `filled=0.0` dianggap terisi penuh (`0.0 or order.quantity`) | order dan posisi palsu tercatat | ✅ input, 📖 alur |
| B7 | Tinggi | `engine/circuit_breaker.py` | `record_half_open_request()` tidak pernah dipanggil | HALF_OPEN meloloskan semua request (10 dari 10 dalam uji) | ✅ |
| B8 | Tinggi | `services/signal_service.py` | aksi `CLOSE` selalu dipetakan ke `SELL` | arah salah untuk posisi SHORT | 📖 |
| B9 | Sedang | `services/signal_service.py` | ukuran posisi hardcode US$100; `RiskEngine` dan `risk_settings` tidak dipakai | fitur position sizing di README tidak terhubung | 📖 |
| B10 | Sedang | `engine/order_engine.py` | transisi PROCESSING → FILLED mem-bypass state machine | state machine tidak ditegakkan | 📖 |
| B11 | Sedang | `services/strategy_service.py` | `total = repo.count()` tanpa filter user | paginasi salah dan jumlah strategi seluruh sistem bocor | 📖 |
| B12 | Sedang | `services/webhook_service.py` | cek duplikat lalu insert, tanpa penanganan race | dua webhook identik bersamaan → `IntegrityError` → 500 | 📖 |
| B13 | Sedang | `api/middleware/rate_limit.py` | kunci rate limit memakai `request.client.host` | di belakang Nginx semua klien berbagi IP proxy, sehingga limit berlaku global (5 login/menit untuk semua orang) | 📖 |
| B14 | Sedang | `.github/workflows/*.yml` | trigger `main`/`develop`, repo memakai `master` | CI tidak pernah berjalan | 📖 |
| B15 | Sedang | lint | 128 temuan ruff (45 B008, 32 F821, 23 F401, 12 B904, 6 UP035, 4 A002, 2 I001, 2 F811, 1 SIM102, 1 SIM110) | langkah lint CI akan gagal | ✅ |
| B16 | Sedang | `docker-compose.yml` | backend `uvicorn --reload` + `DEBUG=true`, frontend `npm run dev`, mount `./frontend/src` yang tidak ada | bukan konfigurasi produksi meskipun didokumentasikan "production-ready" | 📖 |
| B17 | Rendah | `frontend/components/layout/dashboard-layout.tsx` | badge "Engine Online" dan "Binance Testnet: Active" hardcode | status di UI menyesatkan | 📖 |
| B18 | Rendah | `services/strategy_service.py` | update `metadata` memakai `setattr(strategy, "metadata", …)`, padahal atribut kolomnya `metadata_json` | perubahan tidak tersimpan | 📖 |
| B19 | Rendah | `services/exchange_credential_service.py` | validasi koneksi mengabaikan `BINANCE_TESTNET` | key testnet divalidasi ke mainnet | 📖 |
| B20 | Rendah | `README.md`, `docs/` | klaim "production-ready", "17 tabel", "Next.js 15", worker sync/performance | dokumentasi tidak sesuai kode | 📖 |

---

## 8. Temuan keamanan

| ID | Risiko | Temuan | Rekomendasi |
|---|---|---|---|
| S1 | Tinggi | Token GitHub `ghp_…` plaintext di URL remote `origin` (`.git/config`). Token ini juga ikut tampil di output perintah selama analisis ini. | Revoke token di GitHub (Settings → Developer settings), lalu ganti URL remote tanpa token dan pakai Git Credential Manager atau SSH. |
| S2 | Tinggi, kemungkinan rendah | `PATCH /strategies/{id}` menerima `credential_id` milik user lain tanpa cek kepemilikan. Setelah `trading_mode=REAL` dan activate, order dikirim memakai API key user lain. Penyerang perlu tahu UUID credential. | Tidak relevan jika fitur trading tidak dibawa. Jika dibawa, wajib cek kepemilikan. |
| S3 | Sedang | Port PostgreSQL 5432 dan Redis 6379 dipublikasikan ke semua interface; Redis tanpa password. Port yang dipublikasikan Docker melewati aturan UFW. | Jangan publish port DB/Redis, aktifkan `requirepass`, pakai jaringan internal Docker. |
| S4 | Sedang | Compose memberi nilai default untuk rahasia (`JWT_SECRET_KEY:-change_this…`, `ENCRYPTION_KEY:-…`), sehingga aplikasi tetap jalan dengan rahasia default. | Fail-fast saat startup bila rahasia tidak diset. |
| S5 | Rendah | Perbandingan webhook secret tidak constant-time; email dicatat di log gagal login; JWT disimpan di `localStorage`. | `hmac.compare_digest`, kurangi PII di log, cookie httpOnly bila ada auth web. |

---

## 9. Evaluasi terhadap kebutuhan baru

### 9.1 Dipakai ulang atau tidak

| Komponen lama | Keputusan | Alasan |
|---|---|---|
| `core/config.py` (Pydantic Settings) | Port, lalu ubah | tambah fail-fast untuk rahasia, hapus field trading |
| `core/logging.py` (structlog + redaksi) | Port, lalu perluas | tambah redaksi token Telegram, output JSON di semua environment |
| `utils/decimal_utils.py` | Port seperlunya | untuk tampilan; analitik memakai float64 |
| `engine/circuit_breaker.py` | Port, lalu perbaiki | bug HALF_OPEN (B7); state dibagi lewat Redis |
| Pola repository, `models/base.py` | Port | |
| Alembic | Tulis ulang `env.py` dengan template async | menghilangkan ketergantungan pada psycopg2 (B3) |
| Docker Compose | Tulis ulang | service baru, healthcheck, tanpa port DB/Redis publik |
| Order engine, state machine order, adapter exchange untuk trading, paper trading, alur strategi/webhook → order, penyimpanan API key exchange | Tidak dibawa | sistem baru tidak mengeksekusi transaksi; tidak menyimpan API key berarti satu kelas risiko hilang |
| Auth JWT multi-user, subscription, payment | Tidak dibawa | sistem personal; dashboard cukup diproteksi di belakang tunnel/proxy |
| Frontend Next.js | Tidak dibawa (lihat keputusan D7 di blueprint) | halaman trading tidak relevan |
| Celery | Diganti | service asyncio jangka panjang + Redis Streams lebih cocok untuk WebSocket dan polling adaptif |

### 9.2 Evaluasi database

| Komponen | Penilaian | Rekomendasi |
|---|---|---|
| PostgreSQL 16 | Cocok untuk data relasional (aset, berita, notifikasi, audit) | Pertahankan |
| Penyimpanan time-series | Tidak ada. Candle 7 timeframe dan snapshot order book menghasilkan puluhan juta baris per tahun. | Tambahkan ekstensi TimescaleDB (hypertable, kompresi, retensi) |
| Redis 7 | Sudah dipakai untuk broker Celery dan rate limit | Pertahankan untuk cache, cooldown, dedupe, dan Redis Streams |
| Message queue | Celery di atas Redis | Ganti dengan Redis Streams (consumer group, ack, replay, dead-letter) tanpa infrastruktur baru |

---

## 10. Kesimpulan

Selain fungsi murni yang sudah teruji, kode lama tidak memiliki fungsi yang benar-benar berjalan untuk dipertahankan. Tujuan intinya (eksekusi order) juga bertentangan dengan sistem baru yang bersifat informational. Rekomendasi saya: bangun di working tree yang sekarang kosong, dengan porting selektif modul fondasi dari `2b25546`, bukan me-restore seluruh kode lama. Desain dan rencana bertahap ada di [`01-implementation-blueprint.md`](01-implementation-blueprint.md).

---

## Lampiran A: Cara verifikasi

Semua verifikasi dilakukan di luar repo. Repo tidak diubah.

| Langkah | Hasil |
|---|---|
| `git archive 2b25546` diekstrak ke `%TEMP%\ctp-snapshot-2b25546` | 136 file |
| Virtualenv `%TEMP%\ctp-venv`, Python 3.12.10, `pip install -r requirements.txt` | gagal: `No matching distribution found for ccxt==4.4.54` |
| Install ulang dengan ccxt 4.4.57 (hanya agar dependensi lain terpasang) | berhasil |
| `pytest tests/unit` | 17 passed |
| `import app.models; sqlalchemy.orm.configure_mappers()` | `NoForeignKeysError` pada relationship `User.sessions` |
| Cek paket `psycopg2` di virtualenv | tidak terpasang |
| `ruff check app/ --statistics` (ruff 0.8.6) | 128 temuan |
| Skrip uji circuit breaker | HALF_OPEN: 10 dari 10 request lolos (seharusnya 1) |
| Skrip uji paper trading dengan ticker yang gagal | harga ETH/USDT = 65000; limit order mengembalikan `filled=0.0` |

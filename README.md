# 🚀 Crypto Trading Platform (TradingView to Binance Bot)

Platform automasi trading crypto *fullstack* tingkat produksi (*production-ready*) yang menghubungkan sinyal alert dari **TradingView** via Webhook secara otomatis ke **Binance (Spot & USD-M Futures)**, dilengkapi dengan mode **Paper Trading (simulasi tanpa risiko)** dan **Risk Management Engine**.

---

## 🌟 Fitur Utama

### 1. ⚡ Webhook Engine (Anti-Duplikasi & Replay Attack)
- **Validasi 8 Tahap**: Memvalidasi skema payload, *idempotency key* (`signal_id`), toleransi waktu timestamp (maksimal 300 detik), kecocokan *secret token*, dan status aktif strategi.
- **Asinkron & Cepat**: Webhook langsung merespon `200 OK` secara instan; eksekusi order diproses di latar belakang menggunakan **Celery + Redis Worker**.

### 2. 📈 Trading Engine & Dukungan Exchange
- **Binance Spot**: Eksekusi market & limit order otomatis via CCXT.
- **Binance USD-M Futures**: Pengaturan *leverage* otomatis (1x–125x), *isolated/cross margin*, dan mode *hedge position side* (LONG/SHORT).
- **Paper Trading**: Uji strategi tanpa modal menggunakan harga pasar riil (*real-time ticker*) dari Binance.
- **Circuit Breaker & Auto-Retry**: Memproteksi akun saat API exchange mengalami kendala dan otomatis mengulang order yang gagal dengan *exponential backoff* (2s, 5s, 15s, 30s).

### 3. 🛡️ Risk Management Engine
- **Position Sizing Fleksibel**: 
  - *Fixed Amount* (nominal USD tetap)
  - *Percentage Balance* (% dari saldo portofolio)
  - *Risk-Based Sizing* (kalkulasi ukuran posisi berdasarkan jarak Stop Loss)
- **Multi-Level Take Profit (TP)**: Eksekusi penutupan posisi bertahap (contoh: TP1 tutup 50%, TP2 tutup 50%).
- **Stop Loss Otomatis & Estimasi Harga Likuidasi**: Melindungi modal dan menampilkan perkiraan harga likuidasi secara instan sebelum order dikirim.

### 4. 🔒 Keamanan Tingkat Enterprise
- **Enkripsi Kunci API**: Kunci API Binance disimpan terenkripsi menggunakan algoritma **Fernet (AES-128-CBC + HMAC)**.
- **Masking Kunci**: Kunci API hanya menampilkan 4 digit terakhir di tampilan antarmuka (`************abcd`).
- **Autentikasi Aman**: Password di-hash menggunakan **Argon2id** dan sistem sesi menggunakan **JWT Access Token (15 menit) + Rotasi Refresh Token (7 hari)**.
- **Log Terproteksi**: Sistem *logging* otomatis menyensor data rahasia (*password*, *api_secret*, *token*) menjadi `[REDACTED]`.

### 5. 💻 Dashboard & Antarmuka Modern
- Dibangun dengan **Next.js 15 (App Router)**, **Tailwind CSS v4**, dan **Lucide Icons** bertema *dark glassmorphism*.
- Fitur lengkap: **Ringkasan Portofolio Live**, **Strategy Builder & Salin JSON Alert**, **Tabel Posisi Aktif & PnL**, **Riwayat Order**, dan **Manajemen Kunci API dengan Tombol Tes Koneksi**.

---

## 🏗️ Arsitektur Teknologi

```
┌─────────────────────────────────────────────────────────────┐
│                    Frontend (Next.js 15)                    │
│             React 19 + TypeScript + Tailwind CSS            │
└──────────────────────────────┬──────────────────────────────┘
                               │ HTTPS / REST API
┌──────────────────────────────▼──────────────────────────────┐
│                    Nginx (Reverse Proxy)                    │
└──────────────┬──────────────────────────────┬───────────────┘
               │ /api/*                       │ /*
┌──────────────▼──────────────┐      ┌────────▼───────────────┐
│   Backend FastAPI (Python)  │      │     Next.js SSR UI     │
└──────────────┬──────────────┘      └────────────────────────┘
               │
        ┌──────┴─────────────┐
        │                    │
┌───────▼────────┐   ┌───────▼────────┐
│  PostgreSQL 16 │   │    Redis 7     │
│   (Database)   │   │(Queue & Cache) │
└────────────────┘   └───────┬────────┘
                             │
                     ┌───────▼────────┐
                     │ Celery Workers │
                     └───────┬────────┘
                             │ CCXT
                     ┌───────▼────────┐
                     │  Binance API   │
                     │ (Spot/Futures) │
                     └────────────────┘
```

---

## 📁 Struktur Direktori

```
crypto-trading-platform/
├── backend/                        # Backend REST API (Python / FastAPI)
│   ├── alembic/                    # Skrip migrasi database (17 tabel)
│   ├── app/
│   │   ├── api/                    # Endpoint API, Middleware, Rate Limiting
│   │   ├── core/                   # Konfigurasi, Database, Redis, Celery, Keamanan
│   │   ├── engine/                 # Order Engine, Risk Engine, State Machine, Circuit Breaker
│   │   ├── integrations/exchange/  # Adapter Binance Spot, Futures, & Paper Trading
│   │   ├── models/                 # Model ORM SQLAlchemy
│   │   ├── repositories/           # Repository Pattern (Data Access Layer)
│   │   ├── schemas/                # Skema validasi Pydantic DTO
│   │   ├── services/               # Business Logic Layer (Auth, Strategy, Webhook, dll.)
│   │   └── workers/                # Background Worker Celery (Signal & Order tasks)
│   └── tests/                      # Unit test suite
│
├── frontend/                       # Web Application (Next.js 15 + TypeScript)
│   ├── app/                        # Halaman (Landing, Dashboard, Strategies, Orders, Settings)
│   ├── components/                 # Komponen UI & Layout
│   ├── lib/                        # Axios API Client & Query Client
│   ├── services/                   # Frontend API Services
│   ├── stores/                     # Zustand State Management
│   └── types/                      # Definisi tipe TypeScript
│
├── docs/                           # Dokumentasi Lengkap
│   ├── ARCHITECTURE.md             # Arsitektur sistem detail
│   ├── DATABASE.md                 # ERD & referensi skema database
│   ├── API.md                      # Dokumentasi endpoint REST API
│   ├── WEBHOOK.md                  # Panduan payload & integrasi TradingView
│   ├── SECURITY.md                 # Standar enkripsi & keamanan
│   ├── DEPLOYMENT.md               # Panduan deployment VPS / Server
│   └── DEVELOPMENT.md              # Panduan pengembangan lokal
│
├── infrastructure/nginx/           # Konfigurasi Nginx Reverse Proxy
└── docker-compose.yml              # Konfigurasi orkestrasi 6 kontainer Docker
```

---

## ⚡ Panduan Memulai (Quick Start)

### Prasyarat
- [Docker](https://docs.docker.com/get-docker/) & Docker Compose
- Git

### 1. Salin File Konfigurasi Environment
```bash
cp .env.example .env
```
*(Buka file `.env` dan sesuaikan kunci enkripsi atau password database jika diperlukan).*

### 2. Jalankan Semua Service Menggunakan Docker Compose
```bash
docker-compose up -d --build
```
Perintah ini akan menyalakan 6 service secara otomatis:
1. `ctp-postgres` (Database PostgreSQL di port 5432)
2. `ctp-redis` (Cache & Antrean Celery di port 6379)
3. `ctp-backend` (FastAPI Server di port 8000)
4. `ctp-worker` (Celery Background Worker)
5. `ctp-frontend` (Next.js Dashboard di port 3000)
6. `ctp-nginx` (Reverse Proxy di port 80)

### 3. Jalankan Migrasi Database
```bash
docker-compose exec backend alembic upgrade head
```

### 4. Buka Antarmuka Aplikasi
- 🌐 **Frontend Dashboard**: [http://localhost:3000](http://localhost:3000) *(atau `http://localhost`)*
- 📚 **Swagger API Docs**: [http://localhost:8000/docs](http://localhost:8000/docs)
- 🔔 **Webhook URL**: `http://localhost/api/v1/webhooks/tradingview`

---

## 🔔 Panduan Integrasi Alert TradingView

1. Buat strategi baru di menu **Strategies** pada Dashboard aplikasi.
2. Salin **Webhook Secret** atau gunakan tombol **"Copy JSON Alert"**.
3. Di **TradingView Chart**, buat Alert baru pada indikator Anda.
4. Pada tab **Alert Actions**, centang opsi **Webhook URL** dan masukkan URL webhook Anda:
   ```
   http://IP_ATAU_DOMAIN_SERVER_ANDA/api/v1/webhooks/tradingview
   ```
5. Pada kotak **Message**, masukkan format JSON berikut:

```json
{
  "strategy_id": "MASUKKAN_STRATEGY_UUID_ANDA",
  "symbol": "BTCUSDT",
  "action": "BUY",
  "price": {{close}},
  "timestamp": {{time}},
  "secret": "MASUKKAN_WEBHOOK_SECRET_ANDA",
  "signal_id": "tv_{{ticker}}_{{time}}"
}
```

> **Catatan:** Variabel `{{close}}`, `{{time}}`, dan `{{ticker}}` akan otomatis diisi oleh TradingView saat sinyal terpicu.

---

## 🧪 Menjalankan Pengujian (Testing)

Untuk menjalankan seluruh unit test backend (State Machine, Circuit Breaker, Decimal Calculations, dan Risk Engine):

```bash
docker-compose exec backend pytest tests/unit -v
```

---

## 📖 Dokumentasi Lanjutan

Untuk membaca dokumentasi teknis yang lebih terperinci, silakan buka dokumen di direktori `docs/`:

- 📐 [Arsitektur Sistem (ARCHITECTURE.md)](docs/ARCHITECTURE.md)
- 🗄️ [Struktur Database & ERD (DATABASE.md)](docs/DATABASE.md)
- 🔌 [Spesifikasi REST API (API.md)](docs/API.md)
- 🔒 [Kebijakan Keamanan & Enkripsi (SECURITY.md)](docs/SECURITY.md)
- 📨 [Panduan Lengkap Webhook (WEBHOOK.md)](docs/WEBHOOK.md)
- 🚀 [Panduan Deployment VPS (DEPLOYMENT.md)](docs/DEPLOYMENT.md)
- 💻 [Panduan Development Lokal (DEVELOPMENT.md)](docs/DEVELOPMENT.md)

---

## ⚖️ Lisensi & Disclaimer

*Aplikasi ini dibuat untuk tujuan otomasi trading. Selalu gunakan mode **Paper Trading** terlebih dahulu untuk menguji strategi sebelum mengaktifkan mode **Real Trading**. Perdagangan aset crypto memiliki risiko pasar yang tinggi.*

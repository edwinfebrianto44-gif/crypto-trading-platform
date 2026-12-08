# Arsitektur

Dokumen ini menjelaskan apa yang **sudah dibangun**. Desain target lengkap (agen A–F, anti-panic, Telegram)
ada di [`blueprint/01-implementation-blueprint.md`](blueprint/01-implementation-blueprint.md) §2.

## Service

```mermaid
flowchart LR
  subgraph net[jaringan internal Docker, tanpa port host]
    M["migrate<br/>(sekali jalan)"]
    I["ingestor"]
    A["analysis"]
    N["notifier"]
    R[("redis<br/>Streams + state")]
    DB[("timescaledb")]
  end
  M -- "alembic upgrade + seed<br/>(role owner)" --> DB
  I -- "system.health" --> R
  A -- "system.health" --> R
  N -- "system.health" --> R
  R -- "consumer group notifier" --> N
  N -- "system_events<br/>(role app)" --> DB
```

Urutan start: `timescaledb` dan `redis` healthy → `migrate` selesai dengan exit 0 → `ingestor`, `analysis`,
`notifier` start. Jika migrasi gagal, service tidak dijalankan.

## Alur data pasar dan notifikasi (Fase 1, sudah berjalan)

```mermaid
flowchart LR
  WS["Binance WebSocket<br/>data-stream.binance.vision<br/>35 stream kline"] --> SR["ingestor: stream reader<br/>hanya candle tertutup"]
  SR --> Q["antrean di memori<br/>(maks 10.000)"]
  Q --> W["ingestor: writer<br/>batch upsert"]
  REST["Binance REST<br/>data-api.binance.vision"] --> SY["ingestor: sync<br/>backfill + perbaikan gap"]
  W --> DB[("candles")]
  SY --> DB
  W -- "md.kline.closed" --> R[("Redis Streams")]
  W -- "heartbeat src:binance.ws" --> R
  R --> HM["notifier: health monitor<br/>service + sumber data"]
  HM -- "alerts.outbox" --> R
  R --> OD["notifier: outbox delivery<br/>rate limit, retry, idempoten"]
  OD --> TG(["Telegram<br/>chat pribadi"])
  OD --> N[("notifications")]
```

- Reader WebSocket tidak pernah menunggu database, sehingga ping Binance selalu dijawab. Jika antrean penuh
  atau database lama tidak tersedia, candle live dibuang dan perbaikan gap mengisinya lagi dari REST.
- Perbaikan gap berjalan saat start, setelah setiap reconnect, dan setiap 10 menit. Lubang di mana pun dalam
  1.000 candle terakhir ikut diperiksa, bukan hanya setelah candle terbaru.
- REST memakai bucket weight bersama di Redis (600 dari batas 6.000 per menit per IP) dan circuit breaker.
- Alert sumber data (#8) dikirim sekitar 2,5 menit setelah candle 1m terakhir. Selama ingestor sendiri mati,
  alert sumber data ditahan supaya satu gangguan hanya menghasilkan satu alert.

## Runtime service (`app/core/lifecycle.py`)

Setiap service long-running memakai runtime yang sama:

| Fungsi | Perilaku |
|---|---|
| Startup | Membuka Redis dan database dengan retry (backoff 1–10 detik, 10 percobaan). Password salah atau database tidak ada langsung gagal tanpa retry. |
| Lifecycle event | `system.service_started` dan `system.service_stopped` (dengan `exit_code`) dikirim ke stream `system.health`. |
| Heartbeat | File `/tmp/heartbeat` (dibaca healthcheck Docker) dan hash Redis `hb:<service>` (TTL 3× interval), diperbarui setiap 10 detik **hanya jika** semua loop yang diawasi masih bergerak. |
| Watchdog | Loop kritis mendaftar dan memanggil `beat` setiap iterasi. Loop yang diam lebih dari batasnya (default 120 detik) membuat proses keluar dengan kode 1 sehingga Docker me-restart container. |
| Graceful shutdown | SIGTERM/SIGINT → event `stopping` → service menyelesaikan pekerjaan berjalan → maksimal 25 detik, lalu dibatalkan. Docker memberi 30 detik sebelum SIGKILL. |
| Exit code | 0 = berhenti normal; 1 = crash, loop macet, atau melewati batas waktu shutdown; 2 = konfigurasi tidak valid. |

## Event bus (`app/core/bus.py`)

- Publisher: `XADD` envelope JSON ke stream, dipangkas kira-kira ke 100.000 entri.
- Consumer: consumer group, `XACK` hanya setelah handler sukses. Pesan gagal tetap pending dan diambil ulang
  dengan `XAUTOCLAIM` setelah 60 detik, termasuk pesan milik consumer yang mati.
- Setelah 5 kali delivery gagal, atau envelope tidak valid, pesan dipindah ke `<stream>.dlq` lalu di-ack.
- Saat Redis tidak tersedia, consumer menunggu dengan backoff dan tidak crash.
- Handler harus idempoten. Contoh: `system_events` memakai indeks unik `(event_id, ts)` dan `ON CONFLICT DO NOTHING`.

Format envelope: `event_id`, `type`, `schema_version`, `produced_at` (UTC), `producer`, `correlation_id`, `payload`.

## Resiliensi (`app/core/resilience/`)

| Modul | Fungsi |
|---|---|
| `backoff.py` | Retry dengan exponential backoff + full jitter; menghormati `Retry-After`; berhenti bila server meminta menunggu lebih dari 300 detik. |
| `circuit_breaker.py` | CLOSED → OPEN setelah N kegagalan beruntun; cooldown berlipat ganda sampai batas; HALF_OPEN mengizinkan **tepat satu** probe (perbaikan bug B7). State bisa di memori atau di Redis (skrip Lua atomik) sehingga semua proses melihat status yang sama. |
| `rate_limiter.py` | Token bucket dengan biaya per request (cocok untuk weight Binance); varian Redis dibagi antarproses. |
| `watchdog.py` | Deteksi loop yang berhenti bergerak. |

## Konfigurasi dan rahasia (`app/core/config.py`)

- Semua konfigurasi dari environment variable; rahasia tidak punya nilai default.
- Konfigurasi tidak valid menghasilkan pesan yang menyebut nama variabel, tidak pernah nilainya.
- Dengan `APP_ENV=production`, password pendek (< 16 karakter) atau placeholder ditolak saat startup.

## Logging (`app/core/logging.py`)

- Satu baris JSON per event di stdout, baik dari structlog maupun dari library (asyncpg, SQLAlchemy, Alembic).
- Redaksi berdasarkan nama key (`password`, `*_token`, `api_key`, ...) dan pola nilai (token bot Telegram,
  kredensial di URL, header Authorization, token GitHub), termasuk di dalam traceback.
- Rotasi log oleh Docker: 10 MB × 5 file per container.

## Hardening container

`read_only: true` (hanya `/tmp` tmpfs yang bisa ditulis), `cap_drop: [ALL]`, `no-new-privileges`, user non-root
`app`, `init: true` untuk penanganan sinyal, batas memori per service, tanpa port host.

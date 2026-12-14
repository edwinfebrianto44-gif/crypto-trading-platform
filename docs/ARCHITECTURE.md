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
  WS["Binance WebSocket<br/>35 stream kline"] --> SR["ingestor: kline reader<br/>hanya candle tertutup"]
  WSB["Binance WebSocket<br/>5 stream depth20"] --> BR["ingestor: book reader<br/>buku terbaru per pasangan"]
  SR --> Q["antrean di memori<br/>(maks 10.000)"]
  Q --> W["ingestor: writer<br/>batch upsert"]
  REST["Binance REST<br/>data-api.binance.vision"] --> SY["ingestor: sync<br/>backfill + perbaikan gap"]
  REST --> DS["ingestor: depth snapshot<br/>tiap 5 menit"]
  BR --> BS["ingestor: book sampler<br/>tiap 30 detik"]
  IDX["Indodax REST<br/>OHLC history"] --> IS["ingestor: idr sync<br/>tiap menit"]
  OKX["OKX REST ticker<br/>CoinGecko simple/price"] --> PC["ingestor: price check<br/>30 detik / 5 menit"]
  BR --> PC
  PC --> PCT[("price_checks")]
  PCT --> AE
  W --> DB[("candles")]
  SY --> DB
  IS --> DB
  BS --> OB[("orderbook_snapshots")]
  DS --> OB
  W -- "md.kline.closed" --> R[("Redis Streams")]
  W & BS & IS -- "heartbeat src:*" --> R
  R --> AE["analysis: alert engine<br/>detektor + konfirmasi + gate"]
  DB --> AE
  AE --> AL[("alerts")]
  AE -- "alerts.outbox" --> R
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
- Alert sumber data (#8) dikirim sekitar 2,5 menit setelah data terakhir dari sumber itu. Selama ingestor
  sendiri mati, alert sumber data ditahan supaya satu gangguan hanya menghasilkan satu alert.

### Order book (`app/market/orderbook.py`, `app/market/books.py`)

| Sampel | Sumber | Isi |
|---|---|---|
| `ws`, tiap 30 detik | stream `<pair>@depth20@1000ms` | bid/ask terbaik, spread (bps), notional 20 level per sisi |
| `rest`, tiap 5 menit | `GET /api/v3/depth` | sama, ditambah depth dalam ±1% dan ±2% dari mid |

- Buku divalidasi: harga dan jumlah positif dan finite, bid turun, ask naik, tidak bersilangan (crossed).
- Depth sebuah pita hanya diisi bila snapshot mencapai tepi pita atau berisi seluruh sisi buku. Snapshot yang
  terpotong di dalam pita menghasilkan NULL, bukan angka yang terlalu kecil.
- Ukuran snapshot REST dipilih per pasangan: 1.000 level (weight 50) bila sudah mencapai ±2%, selain itu 5.000
  level (weight 250). BTCUSDT dan ETHUSDT butuh 5.000; SOL, BNB, XRP cukup 1.000.
- Sampel `ws` memakai waktu terima buku sebagai kunci, sehingga stream yang macet tidak menghasilkan baris ganda.
  Heartbeat `src:binance.book` hanya diperbarui saat ada buku segar (< 10 detik).

### Pasangan IDR (`app/connectors/indodax/rest.py`)

- Sumber: Indodax `GET /tradingview/history_v2` (OHLC). Indodax tidak punya stream kline publik, jadi
  backfill dan perbaikan gap yang sama dengan Binance (`CandleSync`) dijalankan tiap menit, 5 detik setelah
  pergantian menit. Candle baru tersimpan sekitar 5 detik setelah ditutup.
- Timeframe 1m, 5m, 15m, 1h, 4h, 1d. Candle 1w Indodax mulai hari Kamis (Binance: Senin), jadi tidak diambil.
- Indodax tidak melaporkan quote volume, jumlah trade, dan taker volume; kolom itu NULL, tidak diperkirakan.
- Periode tanpa trade dikirim Indodax sebagai candle volume 0, sehingga seri yang sehat tidak punya lubang.
- Batas API publik 180 request/menit; bucket memakai 90/menit. Heartbeat `src:indodax.rest` diperbarui
  setiap ada candle 1m baru.
- Tokocrypto (pilihan awal) tidak dipakai: endpoint kline dan trade publiknya kosong untuk pasangan IDR.

### Cek silang harga (`app/market/crosscheck.py`, `app/market/price_checker.py`)

| Sumber | Frekuensi | Harga yang dibandingkan |
|---|---|---|
| OKX `GET /api/v5/market/ticker` | tiap 30 detik | mid bid/ask `<ASET>-USDT` |
| CoinGecko `GET /api/v3/simple/price` | tiap 5 menit, satu request untuk semua aset | harga USD dibagi harga USDT dari CoinGecko |

- Pembanding: mid buku Binance terbaru dari stream (maksimal 10 detik). Tanpa buku segar tidak ada pengecekan.
- `PRICE_DIVERGENCE` bila `|selisih| > max(minimum, 3 × spread tipikal Binance)`. Minimum 0,5% (OKX) dan 1%
  (CoinGecko, karena agregatnya di-cache dan bisa berumur sampai sekitar 100 detik). Spread tipikal = median
  spread sampel stream 24 jam terakhir. Diukur 2026-12-09 di pasar tenang: OKX dalam 2,5 bps, CoinGecko dalam 16 bps.
- Hasil ke tabel `price_checks`. Heartbeat `src:okx.rest` dan `src:coingecko`; CoinGecko memakai jendela alert
  sumber 15 menit (`NOTIFY_SOURCE_WINDOWS=coingecko=900`) karena hanya diminta tiap 5 menit.
- Saat alert pasar diputuskan, cek silang terbaru per sumber (OKX ≤ 2 menit, CoinGecko ≤ 15 menit) dibaca. Bila
  ada yang divergen, severity diturunkan satu tingkat (EXTREME → HIGH → MODERATE) sebelum gate, dan pesan memuat
  "PRICE DIVERGENCE". Bila tidak ada pembanding, pesan mencatat "sumber pembanding tidak tersedia".

### Alert pasar #2 dan #3 (`app/analysis/`, service `analysis`)

Semua perhitungan deterministik; tidak ada LLM. Angka di bawah adalah nilai awal untuk dikalibrasi.

| Langkah | #2 Pergerakan harga signifikan | #3 Anomali volume |
|---|---|---|
| Pemicu | candle 5m, 15m, 1h tertutup (event `md.kline.closed`) | sama |
| Ukuran | log return dibagi volatilitas EWMA (λ 0,94) dari ≥ 200 candle sebelumnya | robust z dari **log** volume, `(ln v − median) / (1,4826 × MAD)`, terhadap candle pada jam yang sama dalam minggu (±1 jam), 8 minggu terakhir |
| Ambang | MODERATE 3σ, HIGH 4,5σ, EXTREME 6σ, dan gerak minimum 0,75% (5m), 1% (15m), 1,5% (1h) | MODERATE z ≥ 4, HIGH z ≥ 7, dan minimal 3× median; hanya volume tinggi |
| Konfirmasi | candle 15m (untuk 5m) atau 1h (untuk 15m) yang memuatnya ditutup searah, atau ≥ 50% gerakan bertahan; untuk 1h dipakai candle 1h berikutnya | harga candle yang sama bergerak ≥ 3σ, atau volume candle berikutnya tetap z ≥ 3 |

Gate: tidak terkonfirmasi → `SUPPRESSED`; cooldown per (aset, jenis) MODERATE 2 jam, HIGH 30 menit, EXTREME
10 menit, kecuali eskalasi severity (dikirim sebagai UPDATE); maksimal 6 pesan per jam. Alert dengan jenis,
timeframe, dan candle yang sama (gerakan seluruh pasar) digabung menjadi satu pesan setelah ditunggu 15 detik,
dan budget per jam menghitung pesan, bukan pasangan. **Shadow mode** (default
aktif, `ALERT_SHADOW_MODE`): semua alert disimpan di tabel `alerts`, hanya HIGH dan EXTREME yang dikirim;
MODERATE yang lolos gate berstatus `SHADOW`. Kandidat yang candle konfirmasinya tidak datang dalam 10 menit
setelah jatuh tempo ditandai `SUPPRESSED`. Candle yang ditutup lebih dari 15 menit lalu (backlog setelah
gangguan) tidak dianalisis.

Konfirmasi dibaca dari database, bukan dari urutan event, karena candle dasar dan candle timeframe di atasnya
bisa tiba dalam urutan mana pun. Keputusan `SENT` menetapkan ID event outbox di transaksi yang sama; pengiriman
ke `alerts.outbox` diulang sampai berhasil, dan notifier menolak ID yang sama dua kali.

### Sinyal BELI/JUAL (`app/ta/`, `app/research/`, service `analysis`)

Aturan v1 dijalankan di kode, tanpa LLM. Angka-angkanya, hasil uji 12 bulan, dan cara membaca paper trading ada
di [`SIGNALS.md`](SIGNALS.md).

- Loop `signal_runner` di `analysis` membaca candle 4 jam yang tutup dari database setiap 60 detik.
- Keputusan per aset disimpan di `ta_signals`. Posisi virtual disimpan di `paper_trades`, dengan fill di
  harga open candle berikutnya dan biaya asumsi Ajaib.
- Semua ini mode bayangan: tidak ada pesan yang dikirim.
- `python -m app.cli signals-backtest` menguji aturan pada candle yang tersimpan dan menyimpan hasilnya di
  `signal_stats`. `signals-report` menampilkan paper trading.
- Backtest dan paper trading memakai fungsi yang sama, sehingga hasil live sama persis dengan simulasi (diuji).

### Perintah Telegram (service `bot`)

- `bot` adalah satu-satunya service yang memanggil `getUpdates` (long polling). Perintah: `/status`, `/start`,
  `/help` ([`BOT.md`](BOT.md)) dan perintah portofolio ([`PORTFOLIO.md`](PORTFOLIO.md)).
- Portofolio: ledger append-only di `portfolio_transactions`, posisi rata-rata tertimbang yang dihitung ulang
  dalam transaksi database yang sama (`app/portfolio`). Kalimat dibaca dengan pola tetap dan selalu
  dikonfirmasi lewat tombol. Perubahan dan balasannya disimpan bersama, jadi update yang datang lagi tidak
  mencatat dua kali.
- Valuasi: harga Indodax IDR (candle 1m) dan Binance USDT × USDT/IDR (book ticker Binance `USDTIDR`, diambil
  saat dibutuhkan, disimpan di `fx_rates`). Harga yang dipakai disimpan di `portfolio_price_history`.
- Hanya chat pribadi `TELEGRAM_CHAT_ID` yang dijawab. Setiap update dicatat di `telegram_updates`, dan offset
  disimpan di `bot_state`.
- Balasan lewat `alerts.outbox` dengan ID event yang diturunkan dari ID update, jadi update yang terkirim
  ulang tidak menghasilkan balasan ganda.
- HTTP 409 (ada poller lain atau webhook pada token yang sama) menghentikan polling dengan satu alert, dan
  satu pesan pulih setelah polling berjalan 15 menit tanpa 409.

### Paper trading 30 hari (service `paper`)

- Uji forward dengan uang virtual Rp500.000; tidak ada order ke exchange. Rancangan dan cara menjalankan:
  [`paper-trading/`](paper-trading/BLUEPRINT.md).
- Ingestor mengambil candle Binance `USDTIDR` (1m, 1h, 1d) lewat loop `fx_sync`; heartbeat `src:binance.fx`.
  Market ini tidak masuk watchlist, jadi analisis dan alert tidak memakainya.
- Engine (`app/paper/engine.py`) mengambil keputusan tiap candle 4 jam tutup dari candle yang sudah tutup saja,
  mengisi order simulasi di open menit berikutnya (harga Binance USDT × USDT/IDR, biaya `ajaib_assumed_v1`),
  dan mencatat nilai semua akun tiap jam. Semua tulisan idempoten, jadi restart tidak menggandakan apa pun.
- Konfigurasi dan file kode yang menentukan keputusan dibekukan dengan hash. Bila berubah, engine berhenti
  dan mengirim satu insiden.
- Pesan Telegram: laporan harian 07:05 WIB, transaksi (ditahan saat jam tenang 23:00–06:00), laporan mingguan,
  insiden, dan `/paper`. Pemeriksaan ulang otomatis (`app/paper/verify.py`) tiap 06:30 WIB.

### Pesan berita (service `news`)

- Mati secara default sejak uji paper trading (`NEWS_DIGEST_ENABLED=false`,
  [`BLUEPRINT.md` §11](paper-trading/BLUEPRINT.md#11-telegram-selama-uji)). Service tetap jalan dan sehat, tetapi
  tidak mengambil atau mengirim apa pun. Berita akan masuk laporan harian. `NEWS_DIGEST_ENABLED=true` di `.env`
  menyalakan lagi perilaku di bawah.
- Setiap 15 menit service ini mengambil judul dari CoinDesk, Cointelegraph, Decrypt, dua forum Reddit, dan
  Fear & Greed.
- Pesan dikirim bila ada judul baru, atau sekali per jam bila tidak ada.
- Angka pasar (harga, 24 jam, RSI dan tren 4 jam) dihitung dari candle di database, dan jam datanya ditulis.
- Gemini hanya meringkas judul berita dan tidak memberi keputusan. Tanpa `GEMINI_API_KEY`, judul berita
  ditampilkan apa adanya.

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

# Implementation Blueprint: Crypto Market Intelligence & Risk Monitoring

| | |
|---|---|
| Status | **DISETUJUI 2026-12-08.** Fase 0 selesai (lihat [`02-phase0-worklog.md`](02-phase0-worklog.md)). |
| Tanggal | 2026-12-08 |
| Dasar | [`00-architecture-assessment.md`](00-architecture-assessment.md) |
| Cakupan | Sistem informational 24/7. Tidak ada eksekusi transaksi dan tidak ada penyimpanan API key exchange. |

---

## 0a. Keputusan yang disetujui

Keputusan ini mengalahkan opsi di §0 dan bagian lain dokumen yang bertentangan dengannya.

| ID | Keputusan | Akibat pada desain |
|---|---|---|
| D1 | Bangun di working tree kosong, porting selektif | Tidak ada kode trading. |
| D2 | Localhost dulu (Docker Engine di WSL2), nanti VPS | Satu `compose.yaml` untuk keduanya; tanpa port host. Untuk 24/7 di localhost, WSL harus dicegah mati saat idle. |
| D3 | Watchlist BTC, ETH, SOL, BNB, XRP / USDT; pasangan IDR ya | Pasangan IDR ditambahkan di Fase 1 setelah sumber IDR diverifikasi dari host. |
| D4 | Sumber gratis saja | Bluesky Jetstream + Fear & Greed. X API tidak dibangun. |
| D5 | LLM untuk ringkasan berita, budget minim | Fase 4: hanya cluster HIGH/CRITICAL, hard cap biaya bulanan kecil, tidak memengaruhi skor. |
| D6 | Telegram ke chat pribadi | Satu chat tujuan; perintah bot hanya dari user ID di allowlist. Jadwal dan jam tenang memakai rekomendasi (daily 07:00 WIB, weekly Senin 07:00 WIB) sampai Anda mengubahnya. |
| D7 | Tanpa frontend/dashboard | Service `api` dan halaman dashboard dihapus dari rencana. Status sistem lewat Telegram (`/status`, `/health`, System Health Report) dan `infrastructure/scripts/status.sh`. Healthcheck container memakai file heartbeat, bukan HTTP. Deliverable #8 "Monitoring dashboard" diganti laporan status Telegram + skrip status. |
| D8 | Deployment lama masih ada | Stack baru terisolasi penuh: project `crypto-intel`, volume dan jaringan sendiri, tanpa port host. Stack lama tidak disentuh. |

## 0. Keputusan awal (arsip)

Tabel ini adalah pertanyaan awal sebelum persetujuan; jawaban finalnya ada di §0a.

| ID | Keputusan | Opsi | Dampak |
|---|---|---|---|
| D1 | Basis kode | **(R) A.** Bangun di working tree yang sekarang kosong, porting selektif modul fondasi dari `2b25546`. **B.** Restore `2b25546` (revert `7b29708`) lalu kembangkan. | A tidak membawa kode trading yang tidak berjalan (B1–B3) dan bertentangan dengan mandat informational. B mewajibkan perbaikan sekitar 20 bug sebelum ada fondasi yang stabil. |
| D2 | Target deployment | **(R)** VPS Linux, minimal 2 vCPU / 4 GB RAM / 40 GB SSD, Docker Engine + Compose v2. Region: mohon diinformasikan. | Akses ke endpoint Binance harus dicek dari host itu sendiri (§4.2). Mesin pengembangan ini (Windows, tanpa Docker) tidak cocok sebagai host 24/7. |
| D3 | Watchlist awal | Contoh: BTC, ETH, SOL, BNB, XRP terhadap USDT. Perlu pasangan IDR (Indodax/Tokocrypto)? | Menentukan konektor market dan jumlah stream. |
| D4 | Sumber komunitas | **(R)** Bluesky Jetstream (gratis) + Fear & Greed Index. X API opsional dengan batas biaya. Reddit hanya jika Anda sudah punya app terdaftar. | Akses Reddit untuk developer baru sedang ditutup dan X berbayar per request (§4.1). Cakupan sentimen akan lebih sempit dari yang Anda bayangkan. |
| D5 | Pemakaian LLM | **(R)** Nonaktif secara default. Jika diaktifkan: hanya untuk meringkas cluster berita HIGH/CRITICAL, dengan batas biaya bulanan. | Semua indikator, skor, dan klasifikasi tetap deterministik di Python. |
| D6 | Telegram | Chat pribadi atau grup? Bahasa alert: **(R)** Indonesia dengan istilah teknis Inggris. Zona waktu: WIB. Jam tenang? Daily summary **(R)** 07:00 WIB; weekly report **(R)** Senin 07:00 WIB. | Menentukan template dan scheduler. |
| D7 | Dashboard | **(R) A.** FastAPI + Jinja2 + HTMX, read-only. **B.** Grafana di atas TimescaleDB. **C.** Pakai ulang Next.js lama. | A: satu stack Python, ringan. B: grafik bagus, tanpa kode UI, tetapi kurang cocok untuk daftar berita/audit. C: menambah stack Node dan halaman perlu ditulis ulang. |
| D8 | Deployment lama | Apakah ada server atau database versi lama yang masih berjalan? | Jika ada: saya tidak akan menyentuhnya. Backup dilakukan sebelum ada perubahan apa pun. |
| S1 | Token GitHub di `.git/config` | Tindakan Anda: revoke token. Setelah Anda setuju, saya bisa mengganti URL remote menjadi tanpa token. | Token sudah terekspos dalam plaintext. |

---

## 1. Prinsip desain

1. **Deterministik lebih dulu.** Indikator, statistik, skor risiko, dan confidence dihitung di Python (numpy). LLM tidak pernah menghitung atau memutuskan apa pun.
2. **Setiap kesimpulan membawa bukti.** Setiap faktor menyimpan objek bukti: metrik, nilai, baseline, persentil atau z-score, timeframe, sumber, dan waktu data.
3. **Kegagalan harus terlihat.** Data yang hilang atau basi menghasilkan `INSUFFICIENT DATA`, bukan nilai default. Ini pelajaran dari bug B5 (harga palsu 65000).
4. **Agen adalah worker async independen.** Agen berkomunikasi lewat kontrak pesan bertipe (Pydantic) di Redis Streams. Kegagalan satu agen tidak menghentikan pengumpulan data.
5. **Threshold dinormalisasi terhadap volatilitas aset itu sendiri** (σ, persentil), bukan persentase tetap. Gerak 3% pada BTC tidak setara dengan 3% pada altcoin kecil.
6. **Informational only.** Tidak ada endpoint order, tidak ada API key exchange, dan bahasa alert netral (tidak ada "BELI/JUAL").

---

## 2. Arsitektur target

### 2.1 Service (container)

| Service | Tanggung jawab | Alasan dipisah |
|---|---|---|
| `timescaledb` | PostgreSQL 16 + TimescaleDB | |
| `redis` | Streams (antrean), cache, cooldown, dedupe, state rate limit dan circuit breaker. AOF aktif. | |
| `ingestor` | Konektor: Binance WebSocket + REST backfill, exchange pembanding, CoinGecko, RSS/sumber resmi, Bluesky/X, Fear & Greed | Loop WebSocket harus membalas ping Binance dalam 1 menit. Komputasi berat (NLP, backfill indikator) di proses yang sama berisiko memblokir event loop dan memutus koneksi. |
| `analysis` | Agen A–F dan Alert Gate (anti-panic). Komputasi CPU dijalankan di process pool. | Crash model NLP tidak menghentikan ingest. |
| `notifier` | Outbox Telegram, perintah bot, scheduler laporan, health monitor | Pengiriman tetap berjalan (termasuk alert "analysis down") saat analysis bermasalah. |
| `migrate` | Job sekali jalan: migrasi Alembic (role owner) + seed watchlist; service lain menunggu job ini sukses | |
| `backup` | `pg_dump` terjadwal + retensi (Fase 6) | |

Tidak ada service `api`/dashboard (D7). Healthcheck container membaca file heartbeat yang hanya diperbarui selama semua loop yang diawasi masih berjalan.

### 2.2 Data flow

```mermaid
flowchart LR
  subgraph SRC[Sumber eksternal]
    BWS["Binance WebSocket<br/>kline 7 TF, bookTicker, depth20"]
    BREST["Binance REST<br/>klines, depth snapshot"]
    EX2["Exchange pembanding<br/>CCXT public"]
    CG["CoinGecko Demo"]
    NEWS["RSS dan sumber resmi"]
    SOC["Bluesky Jetstream<br/>X opsional"]
    FNG["Fear & Greed Index"]
  end

  subgraph ING[ingestor]
    MC["Market collector<br/>validasi + gap repair"]
    NC["News collector<br/>conditional GET"]
    SC["Social collector<br/>filter cashtag"]
  end

  subgraph BUS[Redis Streams]
    S1["md.kline.closed<br/>md.book, md.quality"]
    S2["news.raw"]
    S3["social.raw"]
    S4["ta.updated, market.anomaly<br/>news.enriched, sentiment.updated"]
    S5["risk.assessed, audit.completed"]
    S6["alerts.outbox, system.health"]
  end

  subgraph ANA[analysis]
    A["A. Market Intelligence"]
    B["B. Technical Analysis"]
    C["C. News Intelligence"]
    D["D. Community Sentiment"]
    E["E. Risk Intelligence"]
    F["F. Decision Audit"]
    G["Alert Gate<br/>anti-panic"]
  end

  subgraph NOT[notifier]
    O["Outbox + rate limiter"]
    SCH["Scheduler<br/>daily, weekly, health"]
    HM["Health monitor"]
  end

  DB[("TimescaleDB")]
  TG(["Telegram"])

  BWS --> MC
  BREST --> MC
  EX2 --> MC
  CG --> MC
  NEWS --> NC
  SOC --> SC
  FNG --> SC
  MC --> S1
  NC --> S2
  SC --> S3
  MC --> DB
  S1 --> A
  S1 --> B
  S2 --> C
  S3 --> D
  A --> S4
  B --> S4
  C --> S4
  D --> S4
  S4 --> E
  E --> S5
  S5 --> F
  F --> S5
  S5 --> G
  G --> S6
  S6 --> O
  S6 --> HM
  O --> TG
  SCH --> O
  HM --> O
  A --> DB
  B --> DB
  C --> DB
  D --> DB
  E --> DB
  F --> DB
  G --> DB
  O --> DB
```

### 2.3 Interaksi agen (satu siklus alert)

```mermaid
sequenceDiagram
  autonumber
  participant MC as Market collector
  participant A as A. Market Intel
  participant B as B. Technical
  participant C as C. News
  participant D as D. Community
  participant E as E. Risk
  participant F as F. Audit
  participant G as Alert Gate
  participant N as Notifier
  participant T as Telegram

  MC->>A: md.kline.closed (BTCUSDT 15m)
  MC->>B: md.kline.closed (BTCUSDT 15m)
  B->>E: ta.updated (state per TF, confluence, konflik)
  A->>E: market.anomaly (volume z=4.6, spread 1.9x)
  C->>E: news.enriched (cluster, impact, verifikasi)
  D->>E: sentiment.updated (shift z, porsi bot)
  E->>E: hitung level per family + bukti
  E->>F: risk.assessed (level kandidat)
  F->>F: kualitas data, konflik, bias, confidence
  F->>G: audit.completed (OK / DOWNGRADED / INSUFFICIENT_DATA)
  G->>G: konfirmasi MTF, persistensi, cooldown, dedupe
  alt lolos gate
    G->>N: alerts.outbox
    N->>T: sendMessage (rate limited, retry 429)
  else ditahan
    G->>G: simpan alert SUPPRESSED + alasan
  end
```

### 2.4 Kontrak agen

| Agen | Input | Pemicu | Output |
|---|---|---|---|
| A. Market Intelligence | candle tertutup, snapshot order book, harga pembanding | setiap candle tertutup; snapshot book setiap 30 detik | `market.anomaly`, tabel `market_metrics` |
| B. Technical Analysis | candle tertutup 7 TF | candle tertutup pada TF tersebut | `ta.updated`, tabel `indicator_values` dan `ta_states` |
| C. News Intelligence | `news.raw` | item baru | `news.enriched`, tabel `news_items` dan `news_clusters` |
| D. Community Sentiment | `social.raw`, Fear & Greed | setiap post; agregasi per 15 menit | `sentiment.updated`, tabel `sentiment_aggregates` |
| E. Risk Intelligence | keluaran A–D | perubahan level family atau delta signifikan; re-evaluasi tiap 5 menit untuk decay | `risk.assessed`, tabel `risk_assessments` |
| F. Decision Audit | `risk.assessed` + metadata kualitas data | setiap assessment | `audit.completed`, tabel `audit_reports` |
| Alert Gate | `audit.completed`, `market.anomaly`, `news.enriched`, `sentiment.updated`, `system.health` | setiap kandidat alert | `alerts.outbox`, tabel `alerts` |

Format envelope pesan: `{event_id, type, schema_version, produced_at, producer, correlation_id, payload}`. Correlation ID diteruskan dari candle atau berita pemicu sampai pesan Telegram, sehingga setiap alert bisa ditelusuri ke data mentahnya.

---

## 3. Struktur repository

```
crypto-trading-platform/
├── backend/
│   ├── app/
│   │   ├── core/            config, logging, db, redis, bus (streams), clock, health, metrics
│   │   │   └── resilience/  retry+backoff, circuit_breaker, token_bucket, watchdog
│   │   ├── models/          SQLAlchemy models
│   │   ├── schemas/         kontrak event + DTO API
│   │   ├── repositories/
│   │   ├── connectors/
│   │   │   ├── market/      binance_ws, binance_rest, ccxt_public, coingecko
│   │   │   ├── news/        rss, official_sources
│   │   │   └── social/      bluesky_jetstream, x_api (opsional), fear_greed
│   │   ├── agents/
│   │   │   ├── market_intel/
│   │   │   ├── technical/   indicators/ (fungsi numpy murni), mtf, confluence, levels
│   │   │   ├── news_intel/  normalize, dedupe, classify, impact, credibility, verify
│   │   │   ├── community/   spam_bot, sentiment, trends, fud_fomo
│   │   │   ├── risk/        factors/, classifier
│   │   │   └── audit/       checks, confidence
│   │   ├── alerting/        gate, cooldown, dedupe, history_context
│   │   ├── notifier/        telegram_client, outbox, bot_commands, scheduler, templates/
│   │   ├── backtest/        replay engine, metrik, CLI
│   │   └── services/        entrypoint: ingestor, analysis, notifier, api
│   ├── alembic/             template async
│   └── tests/               unit/ integration/ resilience/ backtest/
├── infrastructure/          compose.yaml, compose.dev.yaml, Dockerfile, skrip backup
├── config/                  watchlist.yaml, sources.yaml, thresholds.yaml
└── docs/
```

Dependensi utama (versi dipin saat implementasi setelah cek rilis stabil): `websockets`, `httpx`, `ccxt`, `sqlalchemy[asyncio]` + `asyncpg`, `alembic`, `redis`, `pydantic` + `pydantic-settings`, `structlog`, `numpy`, `pandas` (backtest), `feedparser`, `aiogram` 3.x, `apscheduler` 3.x, `psutil`, `prometheus-client`, `jinja2`, `fastapi` + `uvicorn`. Dev: `pytest`, `pytest-asyncio`, `respx`, `time-machine`, `hypothesis`, `testcontainers`, `ruff`, `mypy`, `pip-audit`.

---

## 4. Sumber data dan integrasi API

### 4.1 Daftar sumber

| Domain | Sumber | Mekanisme | Batas yang diketahui | Biaya | Status |
|---|---|---|---|---|---|
| Market utama | Binance Spot public market data. WebSocket `wss://data-stream.binance.vision` (khusus market data), REST klines/depth/ticker | WebSocket combined streams; REST untuk backfill dan snapshot depth | Koneksi WS valid 24 jam; server mengirim ping tiap 20 detik dan memutus bila pong tidak diterima dalam 1 menit; maks 1024 stream per koneksi; maks 5 pesan masuk per detik; 300 koneksi per 5 menit per IP ([Binance WS docs](https://github.com/binance/binance-spot-api-docs/blob/master/web-socket-streams.md)). REST berbasis weight, dibaca dari header `X-MBX-USED-WEIGHT-1M` dan `exchangeInfo`. | Gratis, tanpa API key | Akses dari host harus dicek (§4.2) |
| Pembanding harga | Satu exchange lain via CCXT public (dipilih setelah cek akses dari host) | Polling ticker setiap 30–60 detik, depth setiap 5 menit | Rate limit bawaan CCXT | Gratis | |
| Agregat | CoinGecko Demo API, `/simple/price` batch | Polling | 100 call/menit, 10.000 call/bulan ([CoinGecko](https://www.coingecko.com/learn/best-free-crypto-api)), sekitar 13 call per jam | Gratis (penggunaan non-komersial) | |
| Historis | data.binance.vision (dump kline harian/bulanan) | Unduh file zip | Tidak memakai kuota REST | Gratis | Untuk backfill awal dan backtest |
| Berita | RSS media utama (CoinDesk, Cointelegraph, The Block, Decrypt), pengumuman resmi exchange/proyek (blog, GitHub releases), regulator (rilis pers SEC/CFTC, OJK), makro (rilis pers The Fed, jadwal rilis BLS) | Polling dengan ETag/If-Modified-Since | Mengikuti server; default 2–10 menit per feed | Gratis | Daftar final disepakati di Fase 4 |
| Berita, opsional | CryptoPanic API | REST | Paket API saat ini belum bisa saya verifikasi | ? | Opsional |
| Komunitas | Bluesky Jetstream (firehose JSON publik) | WebSocket, filter cashtag dan keyword | Tanpa API key ([Bluesky](https://docs.bsky.app/blog/jetstream)) | Gratis | Rekomendasi |
| Komunitas, opsional | X API pay-per-use | REST search | US$0,005 per post read, maks 3 juta post read per bulan ([docs.x.com](https://docs.x.com/x-api/getting-started/pricing)). Contoh: 20.000 read/bulan ≈ US$100. | Berbayar | Hanya bila ada budget; dengan hard cap |
| Komunitas | Reddit Data API | | Menurut beberapa laporan 2026: permintaan akses baru dihentikan 31 Okt 2026, app yang belum terdaftar mulai dicabut 12 Jan 2027, akses publik ditutup Maret 2027, RSS dihentikan 13 Nov 2026 ([octolens](https://octolens.com/blog/reddit-api-pricing), [bigideasdb](https://bigideasdb.com/reddit-api-pricing), [launchclub](https://launchclub.ai/blog/reddit-api-pricing/)). Belum saya cocokkan dengan pengumuman resmi Reddit. | | Tidak direncanakan |
| Sentimen agregat | Alternative.me Fear & Greed, `https://api.alternative.me/fng/` | REST harian | Tanpa key | Gratis | |
| Notifikasi | Telegram Bot API | Long polling (tanpa port masuk) + `sendMessage` | Sekitar 1 pesan/detik per chat, 20 pesan/menit per grup, sekitar 30 pesan/detik global ([Telegram Bots FAQ](https://core.telegram.org/bots/faq)) | Gratis | |

### 4.2 Verifikasi akses dari host (langkah pertama Fase 1)

Dari VPS target: `curl -s https://data-api.binance.vision/api/v3/ping` dan uji koneksi WebSocket ke `wss://data-stream.binance.vision`. Jika diblokir dari lokasi host, exchange pembanding dijadikan sumber utama. Desain konektor tidak terikat pada Binance.

### 4.3 Aturan kualitas data market

| Aturan | Tindakan bila gagal |
|---|---|
| Invarian OHLC: `high ≥ max(open, close)`, `low ≤ min(open, close)`, harga > 0, volume ≥ 0 | Candle ditolak, flag `md.quality` |
| `open_time` sejajar batas timeframe (UTC; candle 1w mulai Senin 00:00 UTC) | Ditolak |
| Kontinuitas: urutan `open_time` tanpa lubang | Backfill REST, tandai `is_repaired` |
| Kesegaran: candle 1m tertutup terakhir berumur < 150 detik | Flag `STALE`; analisis simbol itu menjadi `INSUFFICIENT DATA` |
| Antarsumber: selisih harga Binance vs pembanding vs CoinGecko > max(0,5%, 3× spread tipikal) | Flag `PRICE_DIVERGENCE`; alert simbol itu diturunkan dan diberi catatan |
| Setelah reconnect: N candle terakhir direkonsiliasi dengan REST (REST dianggap otoritatif) | Upsert |

---

## 5. Continuous monitoring dan resiliensi

| Mekanisme | Desain |
|---|---|
| Adaptive polling | `interval = clamp(base × activity × health, min, max)`. `activity` < 1 saat aset berada di status risiko tinggi (contoh: berita dipoll tiap 1 menit, bukan 5), > 1 saat pasar tenang. `health` > 1 setelah error. Sumber berkuota bulanan (CoinGecko) memakai alokator budget harian. RSS memakai conditional GET sehingga respons 304 nyaris tanpa biaya. |
| WebSocket | Maksimal sekitar 200 stream per koneksi (jauh di bawah 1024) untuk membatasi dampak putus. Reconnect proaktif sekitar 23 jam 50 menit dengan overlap (koneksi baru dibuka sebelum yang lama ditutup). Menangani event `serverShutdown`. Pesan subscribe ≤ 5/detik. Backoff reconnect 1, 2, 4 … maks 60 detik dengan jitter. Gap repair via REST setelah reconnect. |
| Retry dan backoff | Exponential backoff dengan full jitter (dasar 1 detik, maks 60 detik), menghormati `Retry-After`. Status 4xx tidak di-retry kecuali 408/429. Binance 418 (IP ban) membuka circuit selama durasi ban. |
| Circuit breaker | Per sumber. CLOSED → OPEN setelah 5 kegagalan beruntun atau error rate > 50% dari 20 call. Cooldown OPEN 30 detik naik eksponensial sampai 10 menit. HALF_OPEN mengizinkan tepat 1 probe (perbaikan B7). State disimpan di Redis agar semua proses melihat status yang sama. |
| Rate limit | Token bucket per (sumber, kelas endpoint) di Redis lewat skrip Lua atomik, dipakai bersama antarproses. Target utilisasi 50–70% dari batas resmi. Batas Binance dibaca dari `exchangeInfo`, tidak di-hardcode. |
| Caching | Redis: ticker/book terakhir (TTL 10 detik), state indikator per (simbol, TF), respons CoinGecko (60–300 detik), ETag RSS, set URL berita (30 hari), kunci cooldown. In-process: rolling window indikator. |
| Queue | Redis Streams + consumer group. `XACK` setelah commit database. `XAUTOCLAIM` untuk pesan macet lebih dari 60 detik. Setelah 5 kali delivery gagal → stream `*.dlq` + event health. `MAXLEN ~100k` per stream. Consumer idempoten (upsert dengan natural key). |
| Health monitoring | Heartbeat `hb:{service}` (TTL 30 detik), `/health/live` dan `/health/ready`, kesegaran data per simbol dan sumber, consumer lag, latensi tulis DB, disk, memori. |

---

## 6. Desain agen

### A. Market Intelligence Agent

| Metrik | Metode | Flag awal* |
|---|---|---|
| Volatilitas | Realized vol EWMA (λ = 0,94) pada 1m, 5m, 1h; persentil terhadap 90 hari | p90, p97, p99,5 |
| Anomali return | `r / σ_ewma` per TF | 3σ, 5σ |
| Anomali volume | Robust z musiman: `(v − median) / (1,4826 × MAD)` dengan baseline per jam-dalam-minggu dari 4–8 minggu | z ≥ 3, 4, 6 |
| Spread | `spread_bps = (ask − bid) / mid × 10⁴` dibanding median 7 hari | 2×, 3×, 5× |
| Likuiditas | Depth ±1% dan ±2% dari snapshot REST tiap 5 menit, ditambah notional top-20 dari WS tiap 30 detik, dibanding median 30 hari | −30%, −50%, −70% |
| Divergensi harga-volume | Harga membuat high 20-bar baru dengan volume < 0,5× median; atau lonjakan volume dengan \|return\| < 0,5σ | flag, persisten 3 bar |
| Deviasi antar-exchange | Selisih harga dalam bps dibanding baseline | 2×, 4×, 6× |
| Perubahan tren | Dari keluaran agen B: pergantian state EMA, cross MACD terkonfirmasi histogram, break swing high/low. Hanya dilaporkan bila terkonfirmasi pada candle tertutup di ≥ 2 TF. | |

\* Semua angka di bagian 6 adalah nilai awal dan dikalibrasi lewat backtest di Fase 3.

Penyimpanan historis: candle 7 TF, snapshot order book, dan `market_metrics`. Backfill awal memakai data.binance.vision untuk riwayat panjang dan REST untuk beberapa hari terakhir.

### B. Technical Analysis Agent

| Indikator | Parameter default | Catatan |
|---|---|---|
| RSI | 14, smoothing Wilder | |
| MACD | 12, 26, 9 | |
| EMA | 20, 50, 200 | |
| Bollinger Bands | 20, 2σ, plus bandwidth dan %B | |
| ATR | 14, Wilder; ATR% = ATR / close | |
| VWAP | Anchored harian 00:00 UTC untuk 1m–4h; rolling 20 bar untuk 1d/1w | Kripto 24/7 tidak punya sesi bursa, jadi anchor didefinisikan eksplisit |
| Volume Profile | 50 bin pada lookback per TF; volume tiap candle disebar merata antara low dan high | Aproksimasi tanpa data tick. Dinyatakan di output. POC, VAH/VAL (70%), HVN/LVN. |
| Support/Resistance | Swing pivot (fractal 5) dikelompokkan dalam 0,5×ATR. Kekuatan = jumlah sentuhan + volume VP + recency. | 3 level terdekat per sisi |

Timeframe: 1m, 5m, 15m, 1h, 4h, 1d, 1w. Semuanya tersedia native sebagai kline stream Binance, sehingga tidak ada agregasi lokal yang berisiko salah alignment.

**Kecukupan data.** Setiap indikator mendeklarasikan jumlah bar minimum. Contoh: EMA200 butuh ≥ 200 bar dan diberi flag `LOW_CONVERGENCE` sampai ≥ 600 bar. Untuk aset yang listing kurang dari sekitar 4 tahun, EMA200 di 1w menghasilkan `INSUFFICIENT_DATA`, bukan angka.

**Aturan konfluensi (bukan dari satu indikator).** Sinyal dikelompokkan ke 4 family independen:

| Family | Komponen |
|---|---|
| Tren | Susunan EMA 20/50/200 dan kemiringannya, harga vs EMA200, MACD vs 0 |
| Momentum | Zona RSI (≥ 70, ≤ 30, cross 50), slope dan cross histogram MACD |
| Volatilitas | Persentil bandwidth BB (squeeze atau ekspansi), persentil ATR% |
| Volume/lokasi | Harga vs VWAP, vs POC/value area, jarak ke S/R (dalam 0,5 ATR) |

State per TF (`BULLISH`, `BEARISH`, `NEUTRAL`) hanya ditetapkan bila ≥ 3 dari 4 family sepakat. Jika tidak, state-nya `MIXED`. Agregat MTF memakai bobot 1m 0,5 · 5m 0,75 · 15m 1 · 1h 1,5 · 4h 2 · 1d 2,5 · 1w 3, sehingga TF besar dominan. Konflik dicantumkan eksplisit, misalnya "15m bullish vs 4h bearish".

Komputasi: update inkremental O(1) saat candle tertutup untuk EMA, RSI, ATR, dan MACD. Recompute penuh setiap malam untuk mendeteksi drift. Validasi numerik ada di §13.

### C. News Intelligence Agent

Pipeline:

1. **Normalisasi.** URL kanonik (parameter tracking dibuang), `published_at` dalam UTC. Item tanpa sumber atau waktu publikasi ditolak. Waktu publikasi lebih dari 5 menit di masa depan diberi flag.
2. **Dedupe.** Duplikat persis lewat hash URL. Near-duplicate lewat SimHash 64-bit atas judul dan 300 karakter awal (Hamming ≤ 3, jendela 72 jam). Item yang sama dari beberapa sumber digabung menjadi satu cluster cerita.
3. **Entity linking.** Kamus ticker, nama, dan alias dari daftar koin CoinGecko. Ticker ambigu (ONE, GAS, dan sejenisnya) wajib disertai kecocokan nama.
4. **Klasifikasi.** Taksonomi: `REGULATION`, `EXCHANGE`, `SECURITY_INCIDENT`, `INSTITUTIONAL`, `MACRO`, `PROJECT_ANNOUNCEMENT`, `LISTING_DELISTING`, `MARKET_COMMENTARY`, `OTHER`. Berbasis aturan dan keyword berbobot.
5. **Sentimen.** Model finansial ringan di CPU (§11), dengan lexicon sebagai fallback.
6. **Impact** (`LOW`, `MEDIUM`, `HIGH`, `CRITICAL`) = prior kategori × relevansi aset × kata kunci magnitudo (hack, exploit, nominal dolar, ban, persetujuan ETF) × tier sumber.
7. **Kredibilitas sumber.** Prior per tier: T1 resmi/regulator 0,95; T2 media mapan 0,80; T3 media kecil/agregator 0,60; T4 sosial/tidak dikenal 0,30. Penyesuaian terpelajar maksimal ±0,15 dari tingkat korroborasi historis sumber itu (prior Beta). Disimpan di `source_reliability`.
8. **Status verifikasi.** `UNVERIFIED` (satu sumber), `CORROBORATED` (≥ 2 sumber independen), `CONFIRMED` (sumber resmi atau T1).
9. **Perbandingan historis.** Cluster serupa (kategori + aset) beserta median return dan volatilitas 1 jam dan 24 jam sesudahnya. Jika sampel < 5, hasilnya `INSUFFICIENT DATA`.

Setiap item menyimpan sumber, URL, `published_at`, dan `fetched_at`. Alert menampilkan nama sumber, tautan, dan waktu publikasi dalam WIB dan UTC.

### D. Community Sentiment Agent

| Tahap | Desain |
|---|---|
| Input | Post Bluesky yang memuat cashtag atau keyword watchlist; X bila diaktifkan; Fear & Greed harian |
| Spam/bot | Teks duplikat antarakun (SimHash), cashtag stuffing (> 5), pola referral/airdrop, akun baru dengan laju posting tinggi → `bot_score` 0–1. Post bot/spam dikeluarkan dari perhitungan sentimen, tetapi porsinya dilaporkan karena porsi bot sendiri adalah sinyal. |
| Sentimen | Probabilitas positif/netral/negatif per post |
| Agregasi | Per aset per bucket 15 menit dan 1 jam: jumlah post, akun unik, porsi pos/neu/neg, z volume musiman, z pergeseran sentimen |
| Trending topic | z-score frekuensi term/cashtag terhadap baseline 14 hari |
| FUD/FOMO | Pola leksikal (contoh FUD: "rug", "insolvent", "withdrawals halted"; contoh FOMO: "100x", "last chance"), dibobot oleh jumlah akun unik |
| Guardrail | Sampel minimal ≥ 30 post dari ≥ 15 akun unik; jika kurang, `INSUFFICIENT DATA`. Sentimen saja tidak pernah menaikkan risiko di atas MODERATE. Lonjakan komentar positif dengan porsi bot tinggi atau keragaman akun rendah ditandai sebagai potensi FOMO/manipulasi, bukan bukti kualitas aset. |

### E. Risk Intelligence Agent

Setiap family menghasilkan level 0–4 dengan bukti. Threshold relatif terhadap riwayat aset itu sendiri.

| Family | Metrik | L2 | L3 | L4 |
|---|---|---|---|---|
| Volatilitas | Persentil ATR% (1h, 4h), z return | p90 | p97 | p99,5 atau \|z\| ≥ 5 di 2 TF |
| Likuiditas | Depth ±1% vs median 30 hari; spread vs median 7 hari | −30% / 2× | −50% / 3× | −70% / 5× |
| Volume | Robust z musiman | 3 | 4 | 6 |
| Harga-volume | Aturan divergensi | flag | persisten 3 bar | + deviasi antar-exchange |
| Integritas pasar | Deviasi antar-exchange, lonjakan mirip wash trading | 2× baseline | 4× | 6× + depth turun |
| Berita | Impact × kredibilitas × verifikasi | MEDIUM terverifikasi | HIGH corroborated | CRITICAL confirmed |
| Sentimen | z pergeseran (non-bot) | 2,5 | 3,5 | dibatasi maks L3 |

| Klasifikasi | Aturan |
|---|---|
| NORMAL | Semua family ≤ 1 |
| LOW RISK | Satu family di level 2 |
| MODERATE RISK | Satu family di level 3, atau ≥ 2 family di level 2 |
| HIGH RISK | ≥ 2 family di level ≥ 3, atau satu family market di level 4 yang terkonfirmasi di ≥ 2 TF |
| EXTREME RISK | ≥ 2 family di level 4, atau Berita level 4 (CRITICAL confirmed) disertai ≥ 1 family market di level ≥ 3 |

Hysteresis: level baru turun setelah kondisi berada di bawah ambang bawah selama ≥ 30 menit. "Manipulasi" selalu diberi label **potensi, belum terkonfirmasi**.

### F. AI Decision Audit Agent

Agen ini deterministik dan tidak memerlukan LLM.

| Pemeriksaan | Aturan |
|---|---|
| Kualitas data | Umur setiap input, gap yang diperbaiki, kesepakatan harga antarsumber, flag riwayat tidak cukup |
| Konflik indikator | Daftar konflik dari agen B: momentum vs tren, antar-TF |
| Informasi belum terkonfirmasi | Berita `UNVERIFIED`, sentimen dari sampel berkeragaman rendah |
| Ketergantungan satu sumber | Bobot bukti dari satu sumber > 60% → flag |
| Bias recency | Kesimpulan hanya didorong data ≤ 15 menit sementara TF besar netral → label "jangka sangat pendek" |
| Herding | Eskalasi yang hanya didorong sentimen tanpa konfirmasi market/berita → diblokir |
| Konfirmasi sepihak | Bila bobot bukti yang bertentangan ≥ bobot bukti pendukung → level diturunkan satu |

Confidence (0–100):

```
confidence = 100 × (0,30·completeness + 0,25·freshness + 0,20·agreement
                    + 0,15·source_diversity + 0,10·history_depth)
```

| Komponen | Definisi |
|---|---|
| completeness | input tersedia / input yang dibutuhkan untuk jenis assessment ini |
| freshness | rata-rata `max(0, 1 − umur / umur_maks)` per input |
| agreement | 1 − bobot konflik ternormalisasi |
| source_diversity | 1 − indeks Herfindahl bobot bukti per sumber |
| history_depth | `min(1, riwayat tersedia / lookback yang dibutuhkan)` |

Gate: completeness < 0,6, atau data market basi, atau confidence < 40 → **INSUFFICIENT DATA**. Tidak ada level risiko yang dilaporkan dan pesan menyebutkan data apa yang kurang. Confidence 40–60 diberi label "LOW CONFIDENCE". Bobot di atas adalah nilai awal untuk dikalibrasi.

---

## 7. Anti-panic intelligence (Alert Gate)

Urutan pemeriksaan untuk setiap kandidat alert:

| # | Pemeriksaan | Aturan awal |
|---|---|---|
| 1 | Verdict audit | `INSUFFICIENT_DATA` → tidak ada alert pasar |
| 2 | Normalisasi volatilitas | Ambang dalam σ atau persentil per aset, ditambah lantai global (misalnya \|move\| ≥ 1%) agar perubahan kecil tidak pernah memicu alert |
| 3 | Candle tertutup | Alert berasal dari candle tertutup. Candle berjalan hanya dipakai jalur cepat EXTREME. |
| 4 | Konfirmasi multi-timeframe | Kejadian di TF dasar harus terkonfirmasi TF di atasnya. Contoh: kejadian 5m terkonfirmasi bila penutupan 15m searah atau ≥ 50% gerakan bertahan. Jalur cepat: \|z\| ≥ 6 yang terkonfirmasi exchange pembanding dalam 60 detik. |
| 5 | Persistensi dan hysteresis | Kondisi bertahan ≥ N evaluasi (per jenis alert) |
| 6 | Validasi silang | Alert sentimen butuh korroborasi market atau berita. Berita HIGH butuh minimal `CORROBORATED`. Berita `UNVERIFIED` diberi label "BELUM TERKONFIRMASI" dan severity maksimal MEDIUM. |
| 7 | Konteks historis | Persentil gerakan + statistik kejadian serupa (jumlah kejadian, median dan rentang perubahan 24 jam sesudahnya) |
| 8 | Dedupe | `fingerprint = hash(aset, jenis, arah, severity, cluster/bucket)` dengan Redis `SET NX EX` |
| 9 | Cooldown | Per (aset, jenis): LOW 6 jam, MODERATE 2 jam, HIGH 30 menit, EXTREME 10 menit. Eskalasi severity melewati cooldown dan dikirim sebagai "UPDATE" yang membalas pesan sebelumnya. |
| 10 | Digest dan jam tenang | Item LOW masuk ringkasan harian, bukan push. Saat jam tenang hanya HIGH/EXTREME yang dikirim. |
| 11 | Budget global | Maksimal 6 push per jam (dapat diatur). Kelebihannya digabung menjadi satu pesan digest. |

Setiap alert yang ditahan disimpan dengan alasannya (`SUPPRESSED`, `suppression_reason`) untuk analisis false positive.

**Shadow mode.** Selama 2 minggu pertama, semua alert dihitung dan disimpan, tetapi hanya HIGH/EXTREME dan alert sistem yang dikirim. Threshold dikalibrasi dari data ini sebelum semua jenis alert diaktifkan.

---

## 8. Telegram notification system

### 8.1 Pengiriman

- Library `aiogram` 3.x dengan long polling, sehingga tidak ada port masuk.
- Outbox (Redis Stream) → rate limiter (1 pesan/detik per chat, 20/menit per grup) → `sendMessage`. Error 429 di-retry sesuai `retry_after`; error 5xx memakai backoff. Setelah batas percobaan habis → DLQ + event health.
- Format HTML. Semua teks eksternal (judul berita, post) di-escape. Tautan dibatasi ke http/https. Pesan lebih dari 4096 karakter dipecah atau diringkas dengan tautan ke dashboard.
- Setiap pesan tercatat di `notifications`, termasuk `telegram_message_id`, sehingga eskalasi bisa membalas pesan aslinya.
- Template Jinja2 di `notifier/templates/` dengan snapshot test.

### 8.2 Jenis notifikasi

| # | Jenis | Pemicu | Severity |
|---|---|---|---|
| 1 | Market Daily Summary | Jadwal (D6) | info |
| 2 | Significant Price Movement | Return z ≥ ambang + konfirmasi MTF + lantai minimum | MODERATE+ |
| 3 | Volume Anomaly | Robust z ≥ 4 + persisten / terkonfirmasi harga | MODERATE+ |
| 4 | News Alert | Cluster impact ≥ HIGH (UNVERIFIED maks MEDIUM) | MEDIUM+ |
| 5 | Community Sentiment Alert | Shift z ≥ 3,5 non-bot + korroborasi | MODERATE |
| 6 | Volatility Alert | Family volatilitas ≥ L3 di ≥ 2 TF | MODERATE+ |
| 7 | High Risk Alert | Risk HIGH/EXTREME + verdict audit OK | HIGH+ |
| 8 | Data Source Failure | Circuit OPEN > 5 menit atau 3× dalam 1 jam; pesan pemulihan saat kembali normal | sistem |
| 9 | System Health Report | Harian + seketika bila service down atau disk < 15% | sistem |
| 10 | Weekly Market Intelligence Report | Jadwal (D6) | info |

### 8.3 Contoh template: High Risk Alert (ilustrasi, angka fiktif)

```
🚨 CRYPTO RISK ALERT — HIGH RISK
Aset: BTC/USDT (Binance) · Konfirmasi: 5m ✅ 15m ✅ 1h ⏳

Pergerakan Harga: −4,2% dalam 45 menit (−3,8σ; persentil 98 dari 90 hari)
Volume: 3,1× median musiman (z = 4,6)

Technical Analysis
• RSI(14): 1h 28,4 (oversold) · 4h 39,1
• MACD: histogram 1h negatif menguat; 4h baru cross turun
• EMA Trend: 1h harga < EMA20 < EMA50; 1d masih di atas EMA200
• Konflik: 1d bullish vs 1h bearish

News Intelligence
• "<judul berita>" — CoinDesk · 08 Des 2026 14:05 WIB (07:05 UTC)
  Status: CONFIRMED (3 sumber) · <tautan>

Community Sentiment (Bluesky, 1 jam, 412 post, 230 akun unik, bot 12%)
• Positif 18% · Netral 44% · Negatif 38% (pergeseran z = −3,1)

Risk Assessment
• Volatility: HIGH (ATR% 1h persentil 98)
• Liquidity: MODERATE (depth ±1% −42% vs median 30 hari; spread 1,9×)
• News Impact: HIGH (terverifikasi)
• Sentiment Change: MODERATE

Konteks historis: 9 kejadian serupa dalam 180 hari; median perubahan 24 jam
sesudahnya +0,6% (rentang −5,1% s.d. +4,0%).
Belum terkonfirmasi: lonjakan volume belum terlihat di exchange pembanding.

Analysis Confidence: 72/100 (input 9/10 lengkap, semua sumber segar)
Data Timestamp: 08 Des 2026 14:20 WIB (07:20 UTC)

ℹ️ Informasi ini merupakan pemantauan pasar, bukan instruksi transaksi.
```

### 8.4 Contoh template: Data Source Failure

```
⚠️ DATA SOURCE FAILURE
Sumber: Binance WebSocket (market data)
Status: OPEN sejak 14:02 WIB (18 menit) · 7 percobaan reconnect gagal
Error terakhir: timeout saat handshake
Dampak: analisis BTC, ETH, SOL ditandai INSUFFICIENT DATA;
        harga pembanding (exchange #2) tetap berjalan
Tindakan otomatis: backoff, percobaan berikutnya 14:21 WIB
Data Timestamp: 08 Des 2026 14:20 WIB (07:20 UTC)
```

Template lain mengikuti field yang sama: judul, aset, metrik dengan baseline, sumber dan waktu publikasi, konfirmasi, confidence, data timestamp, dan disclaimer. Semua template final adalah deliverable Fase 1–6.

### 8.5 Perintah bot

Hanya user ID yang ada di allowlist yang bisa memakai perintah. Pengirim lain diabaikan dan dicatat.

`/status`, `/health`, `/sources`, `/watchlist`, `/watch <aset>`, `/unwatch <aset>`, `/risk <aset>`, `/summary`, `/mute <durasi>`, `/unmute`, `/help`. Hanya watchlist dan mute yang mengubah state, dan keduanya dicatat di audit.

---

## 9. Data engineering

### 9.1 Evaluasi dan pilihan

| Kebutuhan | Pilihan | Alasan |
|---|---|---|
| Data utama | PostgreSQL 16 | sudah dipakai project; relasional |
| Time-series | Ekstensi TimescaleDB (image `timescale/timescaledb`, pg16, tag dipin) | hypertable, kompresi, retensi, `time_bucket`. Fitur kompresi berlisensi Timescale License, gratis untuk self-hosted internal. |
| Cache dan antrean | Redis 7, AOF aktif | sudah dipakai; Streams cukup untuk skala ini |
| Celery | Dihapus | tidak cocok untuk koneksi persisten; sumber bug event loop di kode lama |
| Tipe numerik analitik | `double precision` | 15–17 digit signifikan cukup untuk harga kripto. Lebih cepat dan lebih kecil daripada `numeric`. Nilai mentah sumber disimpan bila perlu audit. |
| Waktu | Semua disimpan dalam UTC (`timestamptz`), ditampilkan dalam WIB | |

### 9.2 Skema (draft)

```mermaid
erDiagram
  assets ||--o{ markets : "diperdagangkan di"
  assets ||--o| watchlist : "dipantau"
  markets ||--o{ candles : "punya"
  markets ||--o{ indicator_values : "punya"
  markets ||--o{ orderbook_snapshots : "punya"
  markets ||--o{ market_metrics : "punya"
  markets ||--o{ ta_states : "punya"
  data_sources ||--o{ news_items : "menerbitkan"
  data_sources ||--o{ source_reliability : "dinilai"
  data_sources ||--o{ source_health : "dipantau"
  news_clusters ||--o{ news_items : "mengelompokkan"
  assets ||--o{ sentiment_aggregates : "punya"
  assets ||--o{ risk_assessments : "dinilai"
  risk_assessments ||--o| audit_reports : "diaudit"
  risk_assessments ||--o{ alerts : "memicu"
  alerts ||--o{ notifications : "dikirim sebagai"
  alerts ||--o{ alert_outcomes : "dievaluasi"
  reports ||--o| notifications : "dikirim sebagai"
```

| Tabel | Jenis | Isi utama | Retensi / kompresi (awal) |
|---|---|---|---|
| `assets`, `markets`, `watchlist` | biasa | simbol, `coingecko_id`, simbol exchange, pengaturan per aset (override ambang, mute) | permanen |
| `data_sources` | biasa | jenis, URL, tier, kredibilitas dasar, konfigurasi polling, aktif/tidak | permanen |
| `candles` | hypertable | PK (market, timeframe, open_time); OHLCV, quote volume, jumlah trade, taker buy volume, `is_repaired`, `ingested_at` | 1m: 180 hari, 5m: 1 tahun, ≥ 15m: permanen. Kompresi setelah 7 hari. |
| `orderbook_snapshots` | hypertable | bid/ask terbaik, `spread_bps`, depth ±1% dan ±2%, notional top-20 | 90 hari |
| `market_metrics` | hypertable | return, z return, vol EWMA, z volume musiman, rasio spread, rasio depth, deviasi antar-exchange, flag | 1 tahun |
| `indicator_values` | hypertable | RSI, MACD (3 nilai), EMA 20/50/200, BB (4 nilai), ATR, ATR%, VWAP, POC/VAH/VAL, flag kualitas | mengikuti `candles` |
| `ta_states` | hypertable | state per TF dan MTF, confluence, family, level S/R, konflik | 1 tahun |
| `news_items` | biasa | `canonical_url` unik, judul, ringkasan, `published_at`, `fetched_at`, simhash, cluster, kategori, sentimen, impact, kredibilitas, aset terkait | permanen (teks mentah dipangkas) |
| `news_clusters` | biasa | judul utama, kategori, impact, status verifikasi, jumlah sumber dan sumber T1, reaksi harga sesudahnya | permanen |
| `social_posts` | hypertable | platform, post_id, `author_hash` (bukan handle), teks, bahasa, aset, sentimen, `bot_score`, spam | teks 14 hari, baris 30 hari |
| `sentiment_aggregates` | hypertable | per aset/platform/bucket: jumlah post dan akun, pos/neu/neg, z volume, z shift, porsi bot, FUD/FOMO, top terms | 2 tahun |
| `source_reliability` | biasa | per sumber per periode: jumlah item, terkorroborasi, ditarik, skor | permanen |
| `source_health` | hypertable | status, latensi, HTTP status, error, state circuit | 90 hari |
| `risk_assessments` | hypertable | level, skor, family (level + bukti), pemicu, `audit_id` | 2 tahun |
| `audit_reports` | biasa | verdict, confidence, komponen, daftar isu | 2 tahun |
| `alerts` | biasa | jenis, aset, severity, arah, fingerprint, status (`SENT`/`SUPPRESSED`/`FAILED`), alasan suppress, payload | permanen |
| `notifications` | biasa | chat, `telegram_message_id`, teks terkirim, percobaan, status, error, `sent_at` (riwayat notifikasi) | permanen |
| `alert_outcomes` | biasa | horizon (1h/4h/24h), return dan drawdown terealisasi, z vol terealisasi, label | permanen |
| `reports` | biasa | jenis (DAILY/WEEKLY/HEALTH), periode, konten | permanen |
| `job_runs`, `system_events` | hypertable | eksekusi job, restart, failover, backup (system execution log) | 90 hari |

Log aplikasi lengkap tidak disimpan di database. Log ditulis sebagai JSON ke stdout dengan rotasi Docker (`json-file`, 10 MB × 5 file). Hanya event penting yang masuk ke `job_runs` dan `system_events`.

Perkiraan kasar volume untuk 20 aset: sekitar 37 ribu candle per hari (≈ 13,5 juta per tahun) dan sekitar 58 ribu snapshot order book per hari. Ukuran sebenarnya diukur di Fase 1.

Migrasi memakai Alembic dengan template async (asyncpg). Hypertable, kompresi, dan retensi didefinisikan di file migrasi.

---

## 10. Infrastruktur background

| Kebutuhan | Desain |
|---|---|
| 24/7 dan auto restart | `restart: unless-stopped`, `init: true` (penanganan sinyal), batas memori per service |
| Self-healing | Docker tidak me-restart container yang hanya berstatus *unhealthy*. Karena itu setiap service punya watchdog internal: jika loop kritis tidak maju (misalnya WebSocket diam lebih dari 3 menit dan reconnect gagal), proses keluar dengan kode 1 dan Docker me-restart-nya. Container `autoheal` tidak dipakai karena butuh akses `docker.sock`, yang setara dengan akses root ke host. |
| Health check | Healthcheck Compose ke `/health/live`; readiness memeriksa koneksi DB dan Redis serta kesegaran data |
| Graceful shutdown | SIGTERM → berhenti mengambil pesan baru → selesaikan pesan berjalan (≤ 20 detik) → `XACK` → flush buffer tulis → tutup WS/HTTP → tutup pool DB/Redis → exit 0. `stop_grace_period: 30s`. |
| Structured logging | structlog JSON, correlation ID, redaksi field sensitif. Logger `httpx`/`httpcore` dinaikkan ke WARNING dan ada regex redaksi untuk pola `bot<id>:<token>`, karena URL Telegram API memuat token bot. |
| Monitoring resource | psutil per service (CPU, RSS, lag event loop), ukuran DB, disk bebas → `system_events` + endpoint `/metrics` (format Prometheus). Profil Compose `monitoring` (Prometheus + Grafana) opsional dan nonaktif secara default. |
| Backup | `pg_dump -Fc` harian pukul 02:00 WIB ke volume `/backups`, retensi 7 harian + 4 mingguan, checksum. Status backup dilaporkan di System Health Report. Uji restore bulanan didokumentasikan di runbook. Salinan off-site (misalnya rclone ke object storage) perlu keputusan Anda. |
| Alert sumber data | Dari circuit breaker dan pemeriksaan kesegaran data (§5, notifikasi #8) |
| Deployment | `infrastructure/compose.yaml` (mirip produksi) + `compose.dev.yaml` (override lokal). Saya tidak akan men-deploy atau mengubah server apa pun tanpa persetujuan. |

Estimasi memori (diukur ulang di Fase 1): timescaledb 300–600 MB, redis 50–100 MB, ingestor sekitar 150 MB, analysis sekitar 300 MB (+0,5–1 GB jika model transformer dimuat), notifier sekitar 100 MB, api sekitar 120 MB. Total sekitar 1,5–2,5 GB, sehingga VPS 4 GB memberi ruang aman.

---

## 11. NLP dan pemakaian AI

| Tugas | Metode | Biaya |
|---|---|---|
| Sentimen berita dan post | Model finansial/kripto berukuran sedang, dijalankan lewat ONNX Runtime di CPU dengan batching. Lexicon (VADER + kamus kripto) sebagai fallback bila model gagal dimuat. Model final dipilih di Fase 4 setelah evaluasi pada sampel berlabel. | Lokal |
| Klasifikasi, impact, dedupe, entity linking | Aturan, keyword berbobot, SimHash, kamus | Lokal |
| Ringkasan cluster berita HIGH/CRITICAL | LLM opsional (D5). Input dibatasi panjangnya; teks berita diperlakukan sebagai data tidak tepercaya; output hanya ditampilkan sebagai "ringkasan otomatis" beserta sumbernya; tidak memengaruhi skor. | Dibatasi budget bulanan |
| Indikator teknikal | numpy deterministik | Lokal |

---

## 12. Keamanan

| Area | Kontrol |
|---|---|
| Kredensial exchange | Tidak ada. Hanya data publik. |
| Rahasia | `.env` (izin 600) atau Docker secrets. Aplikasi gagal start bila rahasia wajib tidak diset (perbaikan S4). Rahasia tidak pernah dicatat di log. |
| Telegram | Token di env, allowlist user ID untuk perintah, long polling |
| Jaringan | DB dan Redis hanya di jaringan internal Docker; Redis `requirepass`. Tidak ada port yang dipublikasikan ke host (port yang dipublikasikan Docker melewati UFW). Telegram memakai long polling, jadi tidak perlu port masuk. |
| Database | Role terpisah: `crypto_intel_owner` (migrasi, pemilik skema) dan `crypto_intel_app` (baca/tulis data, tanpa DDL). Superuser `postgres` hanya dipakai container untuk inisialisasi. |
| Konten eksternal | Diperlakukan sebagai tidak tepercaya: escape HTML untuk Telegram, batas ukuran input, sanitasi feed |
| Supply chain | Dependensi dipin, `pip-audit` di CI, tag image dipin |
| Git | Selesaikan S1 |

---

## 13. Strategi testing

| Kategori wajib | Pendekatan | Dijalankan di |
|---|---|---|
| Unit tests | pytest untuk indikator, detektor anomali, aturan risk, audit, dedupe, template | lokal + CI |
| Integration tests | testcontainers (TimescaleDB + Redis): migrasi, pipeline stream end-to-end, idempotensi | CI (Docker tersedia di runner GitHub). Mesin ini belum punya Docker. |
| API failure tests | `respx` untuk 5xx, timeout, JSON rusak; server `websockets` lokal untuk disconnect, `serverShutdown`, ping tidak dibalas | lokal + CI |
| Rate limit tests | Token bucket dengan fake clock (`time-machine`), 429 + `Retry-After`, header weight Binance, `retry_after` Telegram | lokal + CI |
| Data validation tests | Pydantic + property test `hypothesis` (invarian OHLC, alignment timestamp, deteksi gap) | lokal + CI |
| Notification tests | Snapshot template, escape judul berbahaya, pemecahan 4096 karakter, cooldown/dedupe/eskalasi, retry outbox | lokal + CI |
| Backtesting validasi indikator | (1) Validasi numerik terhadap implementasi referensi (TA-Lib sebagai dependensi dev bila wheel tersedia, atau nilai referensi yang dipublikasikan) dengan toleransi 1e-8 setelah warm-up. (2) Replay kline data.binance.vision melalui pipeline dengan clock simulasi. | lokal + CI |
| False positive analysis | Setiap alert diberi label otomatis di `alert_outcomes`. Contoh: alert volatilitas dianggap terkonfirmasi bila realized vol 24 jam ≥ p90. Presisi per jenis alert dan jumlah alert per hari dilaporkan di weekly report dan dipakai untuk kalibrasi. | replay + produksi |
| System recovery tests | Skrip kill/restart Redis, DB, dan service, serta pemutusan jaringan container. Yang diperiksa: gap di-backfill, tidak ada alert ganda, pesan pemulihan terkirim. | CI / staging |

CI: GitHub Actions dengan trigger branch `master` (perbaikan B14). Langkah: ruff, mypy, unit, integration, pip-audit, docker build.

---

## 14. Rencana implementasi bertahap

Setiap fase diakhiri dengan test yang lulus, demo (contoh pesan Telegram dari staging), dan review Anda sebelum fase berikutnya. Saya tidak melakukan commit atau push; setiap fase saya serahkan dengan ringkasan perubahan untuk Anda commit.

| Fase | Isi | Kriteria selesai |
|---|---|---|
| 0. Fondasi | Skeleton backend; config dan logging (porting); pustaka resiliensi (retry, circuit breaker yang sudah diperbaiki, token bucket, watchdog); bus Redis Streams; Compose TimescaleDB + Redis; Alembic async + migrasi tabel referensi dan sistem; endpoint health; CI di `master` | `docker compose up` sehat; unit test resiliensi lulus; CI hijau |
| 1. Market Intelligence + Telegram MVP | Konektor Binance WS (7 TF, bookTicker, depth20) + REST backfill dan gap repair; exchange pembanding + CoinGecko; validasi kualitas data; penyimpanan; source health; outbox notifier; alert #2, #3, #8, #9 | 72 jam berjalan di staging tanpa gap yang tidak terperbaiki; uji reconnect lulus; jumlah alert pada hari normal terukur |
| 2. Technical Analysis | Indikator, MTF, konfluensi, S/R, volume profile, harness replay | Validasi numerik lulus; flag `INSUFFICIENT_DATA` benar untuk riwayat pendek |
| 3. Risk + Audit + gate lengkap | Agen E (family market dulu), agen F, Alert Gate penuh, alert #6, #7, #1, `alert_outcomes` | Kalibrasi awal dari shadow mode; laporan false positive pertama |
| 4. News Intelligence | Konektor RSS/sumber resmi, dedupe, klasifikasi, impact, kredibilitas, verifikasi, perbandingan historis, alert #4; integrasi ke Risk | Presisi dedupe dan klasifikasi diukur pada sampel berlabel |
| 5. Community Sentiment | Bluesky (+ X opsional), spam/bot, sentimen, trending, FUD/FOMO, alert #5; integrasi ke Risk | Guardrail sampel minimum teruji |
| 6. Laporan dan operasional | Weekly report (#10), laporan status via Telegram, service backup + uji restore, profil monitoring, runbook, dokumentasi final, recovery tests | 10 deliverable lengkap (§16) |

---

## 15. Risiko dan asumsi

| Risiko / asumsi | Mitigasi |
|---|---|
| Endpoint Binance tidak bisa diakses dari host | Endpoint `data-stream.binance.vision`; exchange pembanding bisa menjadi sumber utama |
| Cakupan sentimen terbatas (Reddit ditutup, X berbayar) | Bluesky + Fear & Greed; confidence sentimen lebih rendah dan dinyatakan di setiap alert |
| Model NLP terlalu berat untuk VPS kecil | Fallback lexicon; model bisa dimatikan lewat konfigurasi |
| Threshold awal belum terkalibrasi | Shadow mode 2 minggu + analisis false positive |
| Mesin pengembangan tanpa Docker | Unit test dijalankan lokal; integration dan recovery test di CI/staging. Opsi lain: pasang Docker Desktop/WSL2. |
| Lisensi TimescaleDB | Fitur kompresi dan retensi gratis untuk self-hosted internal; tidak boleh ditawarkan sebagai DBaaS |
| Jumlah aset watchlist bertambah besar | Desain stream (≤ 200 per koneksi) dan bucket rate limit sudah memperhitungkan puluhan aset; ratusan aset perlu evaluasi ulang |

---

## 16. Pemetaan ke deliverable akhir

| # | Deliverable | Lokasi | Fase |
|---|---|---|---|
| 1 | Architecture documentation | `docs/ARCHITECTURE.md` | 0, diperbarui tiap fase |
| 2 | Data flow diagram | `docs/ARCHITECTURE.md` (Mermaid, dari §2.2) | 0 |
| 3 | Agent interaction diagram | `docs/ARCHITECTURE.md` (Mermaid, dari §2.3) | 0 |
| 4 | Database schema | `docs/DATABASE.md` + migrasi Alembic | 0–5 |
| 5 | API integration documentation | `docs/INTEGRATIONS.md` (sumber, batas, kebijakan retry) | 1, 4, 5 |
| 6 | Telegram notification templates | `backend/app/notifier/templates/` + `docs/NOTIFICATIONS.md` | 1–6 |
| 7 | Docker deployment | `infrastructure/compose.yaml` + `docs/DEPLOYMENT.md` | 0, 6 |
| 8 | Monitoring (pengganti dashboard, D7) | Perintah Telegram `/status` `/health` `/sources`, System Health Report, `infrastructure/scripts/status.sh` | 1, 6 |
| 9 | Testing documentation | `docs/TESTING.md` | tiap fase |
| 10 | Operational runbook | `docs/RUNBOOK.md` (restart, reconnect, restore backup, rotasi token, insiden sumber data) | 6 |

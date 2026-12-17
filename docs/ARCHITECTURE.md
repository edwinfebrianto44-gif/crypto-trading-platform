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
- Saat alert pasar diputuskan, cek silang per sumber di sekitar close candle dibaca: yang terbaru antara close
  − 2 menit (OKX) atau close − 15 menit (CoinGecko) dan close + 60 detik (perbaikan R7). Bila ada yang divergen,
  severity diturunkan satu tingkat (EXTREME → HIGH → MODERATE) sebelum gate, dan pesan memuat "PRICE DIVERGENCE".
  Bila tidak ada pembanding, pesan mencatat "sumber pembanding tidak tersedia".

### Alert pasar #2 dan #3 (`app/analysis/`, service `analysis`)

Semua perhitungan deterministik; tidak ada LLM. Angka di bawah adalah nilai awal untuk dikalibrasi.

| Langkah | #2 Pergerakan harga signifikan | #3 Anomali volume |
|---|---|---|
| Pemicu | candle 5m, 15m, 1h tertutup (event `md.kline.closed`) | sama |
| Ukuran | log return dibagi volatilitas EWMA (λ 0,94) dari ≥ 200 candle sebelumnya | robust z dari **log** volume, `(ln v − median) / (1,4826 × MAD)`, terhadap candle pada jam yang sama dalam minggu (±1 jam), 8 minggu terakhir |
| Ambang | MODERATE 3σ, HIGH 4,5σ, EXTREME 6σ, dan gerak minimum 0,75% (5m), 1% (15m), 1,5% (1h) | MODERATE z ≥ 4, HIGH z ≥ 7, dan minimal 3× median; hanya volume tinggi |
| Konfirmasi | candle timeframe di atasnya yang pertama tutup setelah candle dasar (5m → 15m, 15m → 1h; untuk 1h: candle 1h berikutnya), dan ≥ 50% gerakan masih bertahan saat candle itu tutup | harga candle yang sama bergerak ≥ 3σ, atau volume candle berikutnya tetap z ≥ 3 |

Gate: tidak terkonfirmasi → `SUPPRESSED`; cooldown per (aset, jenis) MODERATE 2 jam, HIGH 30 menit, EXTREME
10 menit, kecuali eskalasi severity (dikirim sebagai UPDATE); maksimal 6 pesan per jam. Alert dengan jenis,
timeframe, dan candle yang sama (gerakan seluruh pasar) digabung menjadi satu pesan setelah ditunggu 15 detik,
dan budget per jam menghitung pesan, bukan pasangan. **Shadow mode** (default
aktif, `ALERT_SHADOW_MODE`): semua alert disimpan di tabel `alerts`, hanya HIGH dan EXTREME yang dikirim;
MODERATE yang lolos gate berstatus `SHADOW`. Kandidat yang candle konfirmasinya tidak datang dalam 10 menit
setelah jatuh tempo ditandai `SUPPRESSED`. Candle yang ditutup lebih dari 15 menit lalu (backlog setelah
gangguan) tidak dianalisis.

Konfirmasi dibaca dari database, bukan dari urutan event, karena candle dasar dan candle timeframe di atasnya
bisa tiba dalam urutan mana pun. ID event outbox ditetapkan di transaksi yang memilih grup pesan dan diturunkan
dari himpunan anggotanya; pengiriman ke `alerts.outbox` diulang sampai berhasil, dan notifier menolak ID yang sama
dua kali.

#### Perbaikan cacat alert (Des 2026, `611a432`)

Di-commit dan di-push 17 Des 2026, belum di-deploy ke laptop. Perbaikan ini tidak punya saklar (kecuali R14) dan
aktif sejak deploy yang membawanya. Setiap alert mencatat
`metrics.detector_version = 3` dan `confirmation.gate_version = 2`, jadi alert versi lama dan baru bisa dipisahkan
saat dinilai.

| ID | Perubahan |
|---|---|
| R1 | Grup pesan per kunci (jenis, timeframe, candle) dikirim setelah anggota tertuanya ditunggu 15 detik. Anggota yang datang setelah grup terkirim dihitung ke budget per jam |
| R2 | Pesan pergerakan harga memuat baris cek silang, seperti pesan anomali volume |
| R3 | Konfirmasi memakai candle timeframe di atas yang pertama tutup setelah candle dasar; aturan "ditutup searah" saja tidak cukup lagi (tabel di atas) |
| R4 | Gerakan yang sudah dikirim (atau `SHADOW`) di timeframe lebih rendah menahan alert timeframe lebih tinggi untuk gerakan yang sama (`same move already alerted on a lower timeframe`), kecuali severity-nya lebih tinggi |
| R7 | Cek silang dibaca di sekitar close candle, bukan saat keputusan |
| R8 | Label "naik dari" hanya dipakai bila alert sebelumnya benar-benar terkirim, bukan `SHADOW` |
| R11 | ID event grup diturunkan dari himpunan anggotanya: kirim ulang grup yang sama tidak menggandakan pesan, grup yang bertambah menjadi pesan baru |
| R14 | Candle yang diisi perbaikan gap diumumkan sebagai `md.kline.closed` dengan `repaired: true` bila tutup ≤ 2 jam lalu (`INGEST_REPAIRED_EVENTS`, default `true`). Aturan basi 15 menit tetap berlaku untuk alert |

`ALERT_ORCHESTRATOR_MODE` (service `analysis`) memilih jalur pesan alert pasar: `off` hanya jalur lama di atas
(nilai selama uji paper trading); `shadow` jalur lama tetap, ditambah satu request `market_move` (shadow) per alert
terkonfirmasi untuk dibandingkan; `on` hanya `market_move` lewat orchestrator
([Notification Orchestrator](#notification-orchestrator-m4-service-notifier)).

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
- Mesin TA M5 (20 pola dengan cek konteks) dan riset M6 memakai tabel yang sama dengan nama sinyal lain:
  [Mesin TA](#mesin-ta-m5-service-analysis) dan [Riset dan validasi](#riset-dan-validasi-m6).

### Perintah Telegram (service `bot`)

- `bot` adalah satu-satunya service yang memanggil `getUpdates` (long polling). Perintah: `/status`, `/start`,
  `/help`, `/contoh`, `/watchlist` ([`BOT.md`](BOT.md)) dan perintah portofolio ([`PORTFOLIO.md`](PORTFOLIO.md)).
  `/watchlist` hanya bekerja dengan `UNIVERSE_ENABLED=true`; selama saklar itu mati, bot menjawab bahwa perintah
  itu belum aktif. Pembacaan kalimat bebas dengan Gemini mati (`BOT_NL_LLM_FALLBACK=false`).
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
- Tahap observasi S7 (`app/paper/observations.py`): tiap hari pukul 06:45 WIB (`PAPER_OBSERVE_TIME`) service ini
  menyimpan observasi risiko akun `utama` di `paper_observations`, dan di hari 8–14 juga kualitas alert pasar.
  Laporan 07:05 membaca observasi itu ditambah data S6 (berita terverifikasi, Fear & Greed, Bluesky):
  [`OPERATIONS.md` §7](paper-trading/OPERATIONS.md#7-berita-sentimen-dan-risiko-di-laporan-harian). Observasi
  tidak mengubah keputusan strategi, dan 11 modul yang dibekukan tidak diubah.

### Pesan berita (service `news`)

Bagian ini menjelaskan digest berita lama. Runner berita S6/M9 di service yang sama dijelaskan di
[Berita](#berita-s6-m9-service-news).

- Digest mati secara default sejak uji paper trading (`NEWS_DIGEST_ENABLED=false`,
  [`BLUEPRINT.md` §11](paper-trading/BLUEPRINT.md#11-telegram-selama-uji)). Tanpa digest dan tanpa
  `INTEL_ENABLED`, service tetap jalan dan sehat tanpa mengambil atau mengirim apa pun.
  `NEWS_DIGEST_ENABLED=true` di `.env` menyalakan lagi perilaku di bawah.
- Setiap 15 menit digest mengambil judul dari CoinDesk, Cointelegraph, Decrypt, dan Fear & Greed. Dua forum
  Reddit dihapus sejak S6 (RSS Reddit berhenti 13 Nov 2026, dan Reddit bukan sumber yang dipakai).
- Pesan dikirim bila ada judul baru, atau sekali per jam bila tidak ada.
- Angka pasar (harga, 24 jam, RSI dan tren 4 jam) dihitung dari candle di database, dan jam datanya ditulis.
- Gemini hanya meringkas judul berita dan tidak memberi keputusan. Tanpa `GEMINI_API_KEY`, judul berita
  ditampilkan apa adanya.

## M4–M11 dan observasi S6/S7

Kode ini dibangun di PC dev pada 14–17 Des 2026, di-commit dan di-push 17 Des 2026 (`611a432`), dan belum
di-deploy ke laptop. Sebagian besar mati selama uji paper trading
(T0 Sab 19 Des 2026 07:00 WIB, selesai Sen 18 Jan 2027 07:00 WIB). Status per milestone:
[`upgrade/IMPLEMENTATION_PLAN.md`](upgrade/IMPLEMENTATION_PLAN.md#status-m4m11-per-17-des-2026). Hasil uji:
[`upgrade/VALIDATION_REPORT.md`](upgrade/VALIDATION_REPORT.md).

### Saklar fitur

| Saklar (`.env`) | Nilai selama uji | Service | Yang dinyalakan |
|---|---|---|---|
| `INTEL_ENABLED` | `true` | `news` | runner berita: sumber, Fear & Greed, reaksi harga, pembersihan 180 hari |
| (tanpa saklar) | aktif | `paper` | observasi risiko S7 pukul 06:45 WIB |
| `INTEL_JETSTREAM_ENABLED` | `false` | `news` | hitungan mention Bluesky dan label divergensi |
| `INTEL_LLM_ENABLED` | `false` | `news` | label berita dengan Gemini (butuh `GEMINI_API_KEY`) |
| `NOTIFY_ORCHESTRATOR_ENABLED` | `false` | `notifier` | orchestrator, loop `notify_release`, laporan C, catatan gangguan untuk laporan E |
| `NOTIFY_PUSH_KINDS` | kosong | `notifier` | jenis pesan baru yang boleh dikirim, dipisah koma |
| `ALERT_ORCHESTRATOR_MODE` | `off` | `analysis` | request `market_move` untuk orchestrator (`shadow` atau `on`) |
| `TA_ENABLED` | `false` | `analysis` | mesin TA: baris `ta20` di `ta_signals` dan loop `ta_catchup` |
| `RESEARCH_OUTCOMES_ENABLED` | `false` | `analysis` | loop `signal_outcomes` |
| `RISK_ENABLED` | `false` | `analysis` | loop `risk_runner` |
| `OPPORTUNITY_ENABLED` | `false` | `analysis` | scanner peluang dan loop `opportunity_lifecycle` |
| `UNIVERSE_ENABLED` | `false` | `ingestor`, `analysis`, `bot` | discovery harian, loop `watchlist_reload`, perintah `/watchlist` |
| `BOT_NL_LLM_FALLBACK` | `false` | `bot` | Gemini untuk kalimat bebas |

Mengubah saklar: ubah `.env`, lalu `docker compose up -d <service>`. Nilai di `.env` hanya sampai ke service bila
`compose.yaml` meneruskannya; kunci yang tidak diteruskan memakai default di `app/core/config.py`. Kode paper trading
yang dibekukan tidak tersentuh (hash kode `d5fac447…`, dijaga `backend/tests/unit/test_frozen_code_guard.py`). Jadwal
menyalakan: [`HANDOFF.md` §6](HANDOFF.md#6-pekerjaan-berikutnya-uji-paper-trading-30-hari-dan-saklar-m4m11).

Jenis pesan baru tidak pernah dikirim selama orchestrator mati: request-nya disimpan di `notifications` dengan
status `suppressed`. Setelah orchestrator menyala, jenis itu tetap shadow (disimpan beserta teksnya untuk `/contoh`)
sampai namanya masuk `NOTIFY_PUSH_KINDS`.

### Berita (S6, M9; service `news`)

Runner `app/intel/runner.py` berjalan bila `INTEL_ENABLED=true`. Ia menyimpan berita untuk laporan paper trading dan
menghitung prioritas untuk M9. Semua aturan deterministik (`rules_version` 1); Gemini opsional dan mati.

| Langkah | Isi |
|---|---|
| Sumber | `config/feeds.yaml`. Aktif (set S6): 11 feed RSS (Federal Reserve ×2, SEC, CoinDesk, CoinDesk lewat FeedBurner, Cointelegraph, Decrypt, DL News, Protos, Crypto Briefing, rekt), daftar siaran pers Bank Indonesia (HTML), dan 1 query GDELT (`gdelt_crypto`, tiap 15 menit, jeda ≥ 6 detik antar-request GDELT). 26 sumber M9 dan 2 query GDELT lain tercatat dengan `enabled: false`, termasuk siaran pers OJK (parsernya sudah ada) |
| Ambil | Loop `intel_feeds` memeriksa tiap 30 detik sumber yang jatuh tempo (180–900 detik per sumber), paling banyak 4 sekaligus, dengan GET bersyarat (ETag, Last-Modified). Body > 2 MB atau yang berisi `<!ENTITY`/`<!DOCTYPE` ditolak. Status per sumber di `news_sources` (`last_status`, `consecutive_failures`); heartbeat `src:news.feeds` |
| Normalisasi | URL kanonik (https, host huruf kecil, parameter pelacak dibuang). Waktu terbit hanya dari format yang punya zona waktu, tidak pernah ditebak. Judul ≤ 300 karakter. Item yang terbit lebih dari 2 hari sebelum pertama terlihat tidak disimpan |
| Dedupe | URL kanonik unik. Cluster = item paling awal dengan kemiripan judul (Jaccard token) ≥ 0,6 dalam 6 jam |
| Klasifikasi | 9 kategori (usulan, perlu dikonfirmasi pengguna), aset dari `config/asset_aliases.yaml` (26 aset), exchange, sentimen, relevansi, dampak 6 kelas, tingkat kepercayaan. Relevan bila menyebut aset, istilah kripto, atau exchange, atau masuk kategori suku bunga dan bank sentral atau inflasi. Nama tokoh atau perusahaan saja tidak cukup |
| Verifikasi | `official`: sumber resmi, atau pengumuman exchange yang disebut. `confirmed`: ≥ 2 pemilik media berbeda dalam 24 jam; artikel GDELT dipetakan ke pemilik sumber yang sama, jadi satu media tidak mengonfirmasi dirinya sendiri. Selain itu `unverified`. Dampak dinilai ulang bila verifikasi berubah |
| Reaksi harga | Loop `intel_reactions`, 4–6 jam setelah item relevan pertama terlihat: return 15 menit sebelum, serta 15 menit, 1 jam, dan 4 jam sesudah; rasio volume; tanda "harga bergerak sebelum berita" |
| Pembersihan | Loop `intel_cleanup` tiap 24 jam menghapus item yang lebih tua dari 180 hari (`INTEL_RETENTION_DAYS`) |
| Routing (M9) | P0 `news_critical`: relevan, VERY_*, `official` atau `confirmed`, dan menyentuh Anda (aset di posisi terbuka portofolio `utama`, exchange di `INTEL_USER_EXCHANGES` = `ajaib,indodax`, atau USDT). P2 `news_important`: relevan, menyentuh Anda, belum terverifikasi, dampak VERY_*, NEGATIVE, atau UNCERTAIN. Selain itu P3, hanya disimpan. Berita belum terverifikasi tidak pernah P0 |
| Request | Paling banyak satu P2 dan satu P0 per cluster, hanya dalam 2 jam (P2) atau 6 jam (P0) sejak waktu berita. ID event tetap per cluster dan prioritas, jadi restart tidak menggandakan request. Selama orchestrator mati, notifier menyimpannya sebagai `suppressed` |

- Laporan paper trading membaca tabel berita lewat `app/intel/queries.py` (hanya baca).
- CoinDesk, Cointelegraph, dan Decrypt diblokir di PC dev; parsernya diuji dengan rekaman. Pengambilan pertama yang
  sungguhan terjadi di laptop.
- Batas aturan v1: negasi tidak dikenali, dan kutipan antar-media tidak dideteksi (dua media yang mengutip satu
  sumber dihitung dua konfirmasi).
- CLI: `news-poll-once [--source KODE]` (mengambil sumber aktif sekarang; keluar 1 bila ada yang gagal),
  `news-label-export` dan `news-label-score` (Q4,
  [`OPERATIONS.md` §8](paper-trading/OPERATIONS.md#8-label-berita-untuk-q4)), `fng-backfill`, `llm-usage`.

### Komunitas (S6, M10; service `news`)

| Bagian | Saklar | Isi |
|---|---|---|
| Fear & Greed | `INTEL_ENABLED` | Loop `intel_fng`: nilai harian Alternative.me setelah 00:10 UTC (diulang tiap jam bila gagal) ke `fear_greed_daily`. Nilai sebuah hari baru dipakai 1 jam setelah 00:00 UTC. `fng-backfill` mengisi histori sejak 1 Feb 2018 |
| Bluesky | `INTEL_JETSTREAM_ENABLED` | Loop `intel_jetstream`: post Jetstream yang menyebut aset dihitung per 15 menit (`community_metrics`). Spam dibuang: teks sama dalam 1 jam, lebih dari 10 mention per penulis per aset per jam, dan post yang isinya hanya tautan. Baseline = jam yang sama pada 7 hari sebelumnya (≥ 20 sampel); z = (x − rata-rata) / max(simpangan baku, 1). Reconnect dengan cursor (mundur 5 detik, paling jauh 30 menit) dan backoff 1–60 detik. `INTEL_JETSTREAM_DUTY_CYCLE` membatasi bagian tiap jam yang terhubung. Perkiraan bandwidth 4–5 GB per hari, belum diukur |
| Divergensi | `INTEL_JETSTREAM_ENABLED` | Loop `intel_community` tiap 5 menit: `attention_without_price` (z ≥ 3 dan gerak 1 jam < 1 × ATR14(1h)) atau `price_without_attention` (gerak ≥ 2 × ATR dan z < 1). Bucket dengan z ≥ 3 menghasilkan request `community_spike` P3 yang tidak pernah dikirim (belum ada template) |

Komunitas tidak pernah memicu P0 atau P1 sendirian (property test 300 kombinasi).

### Notification Orchestrator (M4, service `notifier`)

Rancangan: [`upgrade/AGENT_DESIGN.md` §10](upgrade/AGENT_DESIGN.md#10-notification-orchestrator). Kode:
`app/orchestrator` (logika murni) dan `app/notifier/delivery.py` (jalur pengiriman).

`NOTIFY_ORCHESTRATOR_ENABLED=false` (selama uji) adalah kill switch: 32 jenis pesan lama dan semua balasan perintah
dikirim lewat jalur sebelum M4 (untuk jenis lama dengan teks dan opsi Telegram yang sama, diuji), dan jenis baru
lainnya disimpan `suppressed` (`orchestrator_disabled`). Dengan `true`, setiap request diklasifikasi lalu
diputuskan:

| Aturan | Isi |
|---|---|
| Jalur | P0 (selalu dikirim, juga saat jam tenang dan anggaran habis), balasan perintah (tidak pernah ditahan), P1, P2 (lewat digest), P3 (hanya laporan) |
| Jenis lama | 32 jenis yang sudah ada tetap dikirim langsung, termasuk pesan paper trading yang punya jam tenang sendiri |
| Shadow | Jenis baru disimpan dengan teksnya (`suppressed`, alasan `shadow`) kecuali tercantum di `NOTIFY_PUSH_KINDS` |
| Dedupe | Jendela per jenis, misalnya `news_critical` 6 jam, `market_move` 2 jam, laporan C 24 jam. Request dengan level lebih tinggi lolos sebagai eskalasi |
| Aset dipegang | `market_move` untuk aset di posisi terbuka `utama` naik dari P2 ke P1 |
| Korelasi | Satu gerakan di beberapa timeframe menjadi satu pesan: jendela P1 5 menit, P2 1 jam, ditambah aturan rentang candle. "Naik dari" hanya dihitung terhadap pesan yang benar-benar terkirim |
| Jam tenang | 23:00–06:00 WIB (`NOTIFY_QUIET_HOURS_WIB`). P2 ditahan sampai digest pertama sesudah 06:00. P1 ditahan sampai 06:00, kecuali untuk aset yang dipegang dan pesan sistem |
| Anggaran | 6 P1 per jam (`NOTIFY_P1_MAX_PER_HOUR`); kelebihannya digabung menjadi satu `p1_catchup` saat slot kosong. Pesan itu menyebut jumlah pesan yang ditahan dan mendaftar paling banyak 10 yang tertua, masing-masing dengan jam dan baris pertama isinya; sisanya ditulis "… dan N pesan lain" |
| Digest | Tiap jam pukul HH:00 dari 06:00 sampai 22:00 WIB, tanpa suara: 4 item lengkap (`NOTIFY_P2_MAX_PER_HOUR`), 20 item satu baris, sisanya dihitung |
| Kedaluwarsa | Per jenis dan prioritas; pesan yang lewat masa berlakunya ditandai `expired` |
| Tanpa template | `community_spike` dan `reply_chart` tidak pernah dikirim (alasan `no_renderer`) |

- Loop `notify_release` (tiap 15 detik, `NOTIFY_RELEASE_INTERVAL_S`) mengirim pesan yang ditahan. Satu kunci advisory
  PostgreSQL mencegah keputusan dan rilis berjalan bersamaan.
- Loop `portfolio_report`: laporan C (`report_portfolio_daily`) sekali per hari WIB mulai 07:10
  (`NOTIFY_PORTFOLIO_REPORT_TIME_WIB`), dengan snapshot `daily` di `portfolio_snapshots`. Shadow sampai tercantum di
  `NOTIFY_PUSH_KINDS`. Isinya: [`PORTFOLIO.md`](PORTFOLIO.md#laporan-portofolio-harian-laporan-c).
- Laporan E (07:00) punya dua baris baru, hanya saat orchestrator menyala (`NOTIFY_ORCHESTRATOR_ENABLED=true`):
  "Jalur notifikasi" (jumlah notifikasi 24 jam per jalur: P0, P1, P2, digest, ditahan, shadow, kedaluwarsa) dan
  "Ketersediaan sumber" (persen waktu tersedia per sumber data dalam 24 jam, dengan jumlah gangguan). Baris jalur
  tidak tampil bila tidak ada notifikasi dalam 24 jam. `/status` memakai isi yang sama. Selama orchestrator mati
  (selama uji paper trading), teks laporan E dan `/status` sama persis dengan sebelum M4, karena gangguan yang
  sudah selesai hanya dicatat saat orchestrator menyala.
- Setiap keputusan tercatat di `notifications`: prioritas, kunci dedupe dan grup, status (`queued`, `suppressed`,
  `aggregated`, dan lainnya), alasan, dan teks.
- CLI: `notify-replay --days 7 [--from YYYY-MM-DD --to YYYY-MM-DD] [--holdings BTC,ETH] [--json]` memutar ulang alert
  dan notifikasi tersimpan lewat orchestrator; `notify-samples --kind JENIS [--days 3] [--limit 10]` mencetak teks
  shadow.

### Mesin TA (M5, service `analysis`)

- `TA_ENABLED` (mati selama uji). Bila menyala, `TaRunner` menilai setiap candle 5m, 15m, 1h, dan 4h yang tutup
  (`TA_TIMEFRAMES`) dari market Binance USDT yang dipantau: 20 pola candlestick dengan 9 cek konteks (baris
  `pattern.<id>`), dan regime pada 1h, 4h, 1d (`TA_REGIME_TIMEFRAMES`, baris `regime.<state>`). Baris disimpan di
  `ta_signals` dengan detektor `ta20` versi 1, shadow. Tidak ada pesan.
- Jalur live berjalan di consumer `kline_consumer` setelah alert engine; kegagalan TA dicatat dan tidak menghentikan
  alert. Loop `ta_catchup` tiap 60 detik menilai candle yang terlambat (paling banyak 288 candle per seri per
  putaran, progres di `bot_state`). Kedua jalur menghasilkan baris yang sama (diuji). Frame 600 candle disimpan di
  memori.
- Definisi pola, cek konteks, level, dan regime: [`SIGNALS.md`](SIGNALS.md#mesin-ta-m5-shadow).
- CLI: `ta-scan --days 1 [--asset BTC] [--store]` dan `ta-bench --passes 5` (target satu putaran batas 4 jam < 5 detik).

### Riset dan validasi (M6)

- Perintah `research` (`backfill`, `event-study`, `walk-forward`, `report`, `repro-phase2`, `outcomes`, `weekly`)
  memakai candle bulanan data.binance.vision yang diperiksa checksum-nya, lalu menyimpan event study dan walk-forward
  di `signal_stats`. Rincian: [`SIGNALS.md`](SIGNALS.md#riset-dan-validasi-m6).
- Loop `signal_outcomes` (`RESEARCH_OUTCOMES_ENABLED`, mati selama uji, tiap 300 detik) mengisi `signal_outcomes`:
  hasil nyata setiap sinyal `ta20` yang stabil dan berarah setelah horizonnya lewat.
- Unduhan disimpan di `/tmp/research` (`RESEARCH_CACHE_DIR`). Di container folder itu tmpfs, jadi tanpa bind mount
  unduhan hilang saat container selesai dan diambil ulang di run berikutnya. Selama run paper trading berstatus
  `frozen` atau `running`, `research backfill --store` ditolak supaya candle yang dipakai run tidak berubah.
- Jadwal mingguan (Minggu 02:00 WIB): `infrastructure/scripts/research-weekly.sh`, dipasang dengan
  `schedule-research.sh` hanya setelah pengguna setuju.

### Risiko (S7, M7)

| Bagian | Service, saklar | Isi |
|---|---|---|
| S7 observasi paper | `paper`, tanpa saklar | Tiap hari 06:45 WIB: metrik risiko, skenario [`BLUEPRINT.md` §8.1](paper-trading/BLUEPRINT.md#81-skenario-risiko), dan 3 risiko utama akun simulasi `utama`; di hari 8–14 juga kualitas alert pasar. Ke `paper_observations` ([`OPERATIONS.md` §7](paper-trading/OPERATIONS.md#7-berita-sentimen-dan-risiko-di-laporan-harian)) |
| M7 agen risiko | `analysis`, `RISK_ENABLED` | Loop `risk_runner` tiap 60 detik untuk posisi terbuka portofolio `utama` (`RISK_PORTFOLIOS`): gerbang data, 10 pertanyaan, level dengan histeresis, skenario cut-loss. Perubahan ke `portfolio_alerts`; request `risk_level_changed` (CRITICAL P0, HIGH P1, WATCH dan ELEVATED P2) dan `risk_reminder` (P2), shadow sampai tercantum di `NOTIFY_PUSH_KINDS`. State histeresis di `bot_state` (`risk:state:<portofolio>:<aset>`). Presisi setelah 4 jam di `outcome_4h` |

Aturan, level, skenario, dan `/detail`: [`PORTFOLIO.md`](PORTFOLIO.md#risiko-posisi-m7). CLI: `risk-evaluate
[--portfolio utama]` (mencetak, tidak menyimpan), `risk-replay --days 30 [--asset BTC]`, `risk-precision --days 7`.

### Universe dan peluang (M8)

- `UNIVERSE_ENABLED` (mati selama uji):
  - Loop `universe_discovery` di `ingestor`, tiap hari 06:30 WIB (`UNIVERSE_DISCOVERY_TIME_WIB`). Pasangan USDT
    Binance difilter: status trading, spot, bukan stablecoin atau aset berpatok, bukan token saham, bukan token
    leverage, simbol valid, volume 24 jam ≥ US$10 juta, spread ≤ 10 bps, umur listing ≥ 30 hari. Lalu diambil 20
    teratas menurut volume (`UNIVERSE_TOP_N`). Hasil per hari di `universe_snapshots`, bersama filter pertama yang
    gagal.
  - Watchlist diperbarui dengan urutan sumber `user` > `holding` > `seed` > `universe`. Aset yang dipegang, aset
    seed, entri pengguna, dan aset run paper trading tidak pernah dimatikan. Aset baru mendapat market Binance
    `<ASET>USDT`.
  - Loop `watchlist_reload` di `ingestor` dan `analysis` tiap 60 detik (`UNIVERSE_RELOAD_INTERVAL_S`): bila versi
    watchlist berubah, loop market dijalankan ulang dengan daftar baru tanpa restart container. Tanpa saklar ini
    daftar market hanya dibaca saat start.
  - `/watchlist` di bot ([`BOT.md`](BOT.md#watchlist)).
- `OPPORTUNITY_ENABLED` (mati selama uji): scanner membaca baris `pattern.*` baru dari mesin TA, jadi butuh
  `TA_ENABLED`. Syarat: pola bullish reversal atau continuation di 1h atau 4h (`OPPORTUNITY_TIMEFRAMES`), warm-up
  stabil, dan cek regime tidak gagal. Setiap peluang punya zona pantau, harga invalidasi, batas kejar, R1/R2, biaya
  dan titik impas, serta masa berlaku 4 candle. Grade A–D dari `signal_stats` (aturan klaim) dan outcome live. A dan
  B menghasilkan request `opportunity_report` P2 (shadow); C dan D hanya disimpan di `opportunities`. Loop
  `opportunity_lifecycle` tiap 60 detik menutup peluang: `invalidated`, `reached_level`, atau `expired`.
- CLI: `universe-discover [--apply]` (tanpa `--apply` tidak menyimpan apa pun) dan
  `opportunity-replay --days 7 [--asset BTC] [--store]`.

### Gemini (M9, M11)

| Bagian | Saklar | Isi |
|---|---|---|
| Label berita | `INTEL_LLM_ENABLED` (service `news`) dan `GEMINI_API_KEY` | Loop `intel_llm` tiap 120 detik: item relevan berlabel NEUTRAL dari 6 jam terakhir dikirim per batch (`GEMINI_BATCH_SIZE`, default 25), paling banyak 4 batch per putaran. Hasilnya hanya memperhalus label aturan; Gemini tidak bisa membuat VERY_* atau P0 |
| Kalimat bebas | `BOT_NL_LLM_FALLBACK` (service `bot`) dan `GEMINI_API_KEY` | Kalimat yang tidak terbaca parser dibaca Gemini. Transaksi hasil bacaan itu tetap lewat tombol Konfirmasi (`parse_method = llm`) |

- Anggaran bersama: `GEMINI_DAILY_BUDGET` (default 300 request per hari UTC) dan `GEMINI_PER_MINUTE` (default 10),
  lewat Redis `rl:llm:gemini`. Setiap panggilan dicatat di `llm_calls`; `llm-usage --days 7` meringkasnya.
- Yang dikirim hanya ID, judul, dan ringkasan ≤ 300 karakter (berita), atau teks pesan ≤ 1.000 karakter (kalimat
  bebas). Data portofolio dan ID pengguna tidak pernah dikirim (test privasi).
- Key Gemini pernah ditempel di chat, jadi harus dirotasi sebelum salah satu saklar ini dinyalakan.

### Belum dibangun

- Grafik candle dengan Pillow (`/chart`, M11): butuh dependency baru.
- Ajaib API publik sebagai referensi harga: dari jaringan PC dev dijawab HTTP 403. Perlu dicoba dari laptop.
- Reddit: sumber ditolak.
- Modul kalender makro (agenda FOMC dan BLS): belum ada URL, bentuk data, dan pemakainya.
- Dari M8: paper trade otomatis untuk peluang A/B, cek 8 (candle timeframe di atas) di scanner, Indodax di
  discovery, dan pembatasan depth snapshot (`UNIVERSE_DEPTH_FOR`; loop depth masih mengambil semua market Binance).
- Dari M6: varian event study dengan syarat konteks (`+ctx>=N`).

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

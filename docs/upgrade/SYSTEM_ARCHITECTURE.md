# Arsitektur Sistem: Personal Crypto Intelligence Agent (Phase 4)

Tanggal: 9 Desember 2026 · Basis kode: `67df851` · Status: disetujui pengguna 9 Des 2026 ("setuju semua")

Dokumen ini menjelaskan bentuk sistem setelah upgrade: service apa saja, tanggung jawab masing-masing,
batas keamanan, dan cara sistem tetap jalan saat ada gangguan. Rinciannya ada di
[`DATA_FLOW.md`](DATA_FLOW.md), [`DATABASE_DESIGN.md`](DATABASE_DESIGN.md),
[`TELEGRAM_COMMAND_DESIGN.md`](TELEGRAM_COMMAND_DESIGN.md), [`AGENT_DESIGN.md`](AGENT_DESIGN.md), dan
[`IMPLEMENTATION_PLAN.md`](IMPLEMENTATION_PLAN.md).

## 1. Prinsip

1. **Informasional saja.** Sistem tidak pernah memasang order, tidak menyimpan API key exchange, dan tidak
   memanggil API trading mana pun. Pengguna bertransaksi manual di Ajaib. Pengecualian sejak 31 Des 2026, atas
   keputusan pengguna: modul order Indodax ([`TRADING.md`](../TRADING.md)), mati secara default dan tidak dipakai
   service mana pun.
2. **NO PANIC BUY. NO PANIC SELL. NO BLIND HOLDING.** Setiap peringatan penurunan melewati cek 10
   pertanyaan. Setiap laporan peluang menampilkan invalidasi, biaya, dan kualitas bukti. Posisi yang
   memburuk tidak didiamkan.
3. **Deterministik dulu.** Parser perintah, indikator, pola, risiko, dan akuntansi tidak butuh LLM.
   Gemini hanya membantu klasifikasi berita (dan, bila diaktifkan, kalimat bebas). Bila Gemini mati,
   sistem tetap lengkap.
4. **Tidak mengarang data.** Harga, kuantitas, dan fee yang tidak diberikan pengguna atau sumber data
   ditampilkan sebagai "belum diketahui". Asumsi (misalnya fee default untuk skenario) selalu berlabel.
5. **Klaim butuh bukti yang bisa diulang.** Angka akurasi hanya boleh muncul bila lolos aturan klaim di
   [`AGENT_DESIGN.md` §8](AGENT_DESIGN.md#8-research-validation-agent). Di bawah itu sistem menulis
   "belum cukup bukti".
6. **Satu pintu keluar.** Semua pesan ke Telegram, termasuk balasan perintah, lewat Notification
   Orchestrator.
7. **Upgrade di tempat.** Runtime, event bus, watchdog, konektor, dan outbox yang ada dipakai ulang.

## 2. Gambaran umum

```mermaid
flowchart LR
  subgraph EXT[Sumber luar, gratis]
    MKT[Binance data-api, Indodax, OKX, CoinGecko, JISDOR BI]
    NEWS[RSS resmi & media, GDELT, Bluesky Jetstream, Fear & Greed]
  end
  subgraph HOST[Laptop Linux Mint: Docker Compose]
    ING[ingestor]
    ANA[analysis]
    INT[intel]
    BOT[bot]
    NOT[notifier = Notification Orchestrator]
    BAK[backup]
    R[(Redis Streams)]
    DB[(TimescaleDB / PostgreSQL)]
  end
  TG[Telegram Bot API]
  GEM[Gemini API free tier]
  U((Pengguna))

  MKT --> ING
  NEWS --> INT
  INT <-. batch, berbudget .-> GEM
  ING -- md.kline.closed --> R
  BOT -- portfolio.events --> R
  INT -- intel.events --> R
  R --> ANA
  ANA -- alerts.outbox --> R
  BOT -- alerts.outbox --> R
  INT -- alerts.outbox --> R
  R --> NOT
  ING & ANA & INT & BOT & NOT --- DB
  BAK --- DB
  BOT <-- getUpdates --> TG
  NOT -- sendMessage --> TG
  TG <--> U
```

## 3. Service

| Service | Status | Tanggung jawab | Agen logis | `mem_limit` usulan |
|---|---|---|---|---|
| `timescaledb` | ada | Semua data persisten | - | 1 GB (tetap) |
| `redis` | ada | Redis Streams, state singkat (cooldown, kunci poller) | - | 320 MB (tetap) |
| `migrate` | ada | `alembic upgrade head` + seed watchlist, sekali jalan | - | - |
| `ingestor` | diperluas | Candle & order book Binance, Indodax, cek silang OKX/CoinGecko, **kurs USDT/IDR & JISDOR**, **universe harian** | Market | 384 → 512 MB |
| `analysis` | diperluas | Detektor lama, **mesin TA**, **valuasi portofolio**, **risiko & cut-loss**, **scanner peluang**, **paper trading** | Technical Analysis, Portfolio (valuasi), Risk, Research Validation (bagian live) | 768 MB (tetap) |
| `notifier` | diperluas | **Notification Orchestrator**, pengiriman, health monitor, **laporan terjadwal** | Telegram Reporting | 256 MB (tetap) |
| `bot` | **baru** | Satu-satunya poller `getUpdates`, allowlist, parser perintah, ledger portofolio, konfirmasi | Portfolio (ledger) | 192 MB |
| `intel` | **baru** | Berita, makro, komunitas, adapter Gemini | News, Community | 256 MB |
| `backup` | **baru** | `pg_dump` terjadwal dan rotasi | - | 128 MB |

Alasan pembagian:

- `bot` terpisah dari `notifier` supaya bug di perintah tidak menghentikan alert, dan supaya hanya satu
  proses yang memegang long polling.
- `intel` terpisah karena bergantung pada banyak host luar dan LLM. Gangguan di sana tidak boleh
  mengganggu data pasar.
- Valuasi, risiko, dan scanner tinggal di `analysis` karena semuanya dipicu candle dan butuh indikator
  yang sama. Memisahkannya hanya menambah RAM dan lalu lintas antarproses.
- Validasi berat (event study, backfill) berjalan sebagai perintah CLI terjadwal, bukan service
  permanen. Lihat [`AGENT_DESIGN.md` §8](AGENT_DESIGN.md#8-research-validation-agent).

Total `mem_limit` naik dari ±2,7 GB menjadi ±3,4 GB. Pemakaian nyata biasanya jauh di bawah batas, tetapi
RAM laptop (4 atau 8 GB) dan kecepatan CPU harus diukur di Phase 6 sebelum universe aset diperbesar.

## 4. Komponen baru di dalam kode

Struktur mengikuti pola yang ada di `backend/app/`:

| Paket | Isi | Dipakai oleh |
|---|---|---|
| `app/portfolio/` | Ledger, rata-rata tertimbang, P/L, kelengkapan data, rebuild posisi, valuasi | `bot`, `analysis`, `notifier` |
| `app/telegram/` | Klien inbound (long polling), routing update, allowlist, parser bahasa Indonesia, alur konfirmasi | `bot` |
| `app/ta/` | Indikator numpy, pola candlestick, S/R, regime, konteks multi-timeframe | `analysis`, CLI riset |
| `app/risk/` | Cek 10 pertanyaan, level risiko, skenario cut-loss | `analysis` |
| `app/research/` | Backfill data, event study, statistik (Wilson, BH), paper trading | `analysis`, CLI |
| `app/intel/` | Feed, normalisasi, dedupe, aturan dampak, konfirmasi, komunitas | `intel` |
| `app/llm/` | Adapter Gemini REST: anggaran, retry, validasi schema, aturan privasi | `intel`, `bot` (opsional) |
| `app/orchestrator/` | Prioritas, dedupe, cooldown, korelasi, digest, jam tenang, masa berlaku | `notifier` |
| `app/notifier/templates*` | Template A–E dan balasan perintah | `notifier` |
| `app/services/bot.py`, `app/services/intel.py` | Service baru di atas `ServiceRuntime` yang ada | Compose |

Dependensi baru: `numpy` dan `feedparser` (runtime), `TA-Lib` (test saja). Lihat
[`GITHUB_RESEARCH_REPORT.md` §10](GITHUB_RESEARCH_REPORT.md#10-dependensi-yang-diusulkan-untuk-phase-5).

## 5. Komunikasi antarservice

- Redis Streams yang ada tetap dipakai: `md.kline.closed`, `system.health`, dan `alerts.outbox` (masuk ke
  orchestrator). Stream baru: `portfolio.events` dan `intel.events`.
- Format pesan tetap `EventEnvelope` (`app/core/events.py`). `NotificationRequest` naik ke
  `schema_version=2` dengan prioritas, kategori, `dedupe_key`, `group_key`, dan `expires_at`. Orchestrator
  tetap menerima versi 1 selama transisi.
- Perubahan watchlist dan universe dibaca dari database (cek versi tiap 60 detik), jadi tidak perlu
  restart dan tidak perlu stream kontrol baru.
- Katalog stream lengkap: [`DATA_FLOW.md` §2](DATA_FLOW.md#2-katalog-stream-dan-event).

## 6. Keamanan

| Ancaman | Kontrol |
|---|---|
| Orang lain mengirim perintah ke bot | Allowlist: hanya `from.id = 248936256` di chat private dengan `chat.id = TELEGRAM_CHAT_ID`. Update lain dibuang tanpa balasan, dicatat, dan dihitung |
| Banjir perintah atau loop | Batas 30 perintah/menit; kelebihan diabaikan dengan satu peringatan |
| Input salah ketik menjadi transaksi salah | Parser ketat, tampilkan nilai yang dipahami; kalimat bebas wajib konfirmasi; perintah slash bisa dibatalkan 10 menit |
| Teks berita/komunitas berisi instruksi (prompt injection) | Teks luar hanya data. Output LLM dibatasi JSON schema dengan enum, divalidasi pydantic, tidak pernah dieksekusi atau dipakai sebagai perintah |
| Data portofolio bocor ke pihak ketiga | Data portofolio tidak dikirim ke Gemini. Kalimat bebas ke Gemini hanya bila diaktifkan, tanpa konteks portofolio |
| Rahasia | Token, key, dan password hanya di `.env` (git-ignored). Key Gemini dibatasi ke Generative Language API. Log tidak mencetak rahasia |
| Dua poller pada satu token | Bot produksi hanya di laptop. PC dev memakai bot sendiri. `bot` memegang kunci Redis `bot:poller_lock` dan berhenti dengan alert sistem bila menerima HTTP 409 |
| Kerentanan dependensi | pip-audit di CI; pip di image di-upgrade; dependensi baru minimal |
| Akses database | Role aplikasi tanpa DDL (sudah ada). Backup memakai role owner, file backup hanya dibaca root/host |

## 7. Keandalan

| Gangguan | Perilaku |
|---|---|
| Service crash | `restart: unless-stopped` + watchdog yang ada. Event belum di-ack diproses ulang. Semua handler idempoten |
| Bot restart di tengah perintah | Offset Telegram disimpan setelah update selesai. Update yang terkirim ulang dikenali dari `update_id` unik dan tidak membuat transaksi ganda |
| Database mati | Perintah dijawab "❌ GAGAL MENYIMPAN, transaksi BELUM dicatat". Alert sumber data ditahan dan dilaporkan sebagai satu akar masalah (perbaikan R9) |
| Redis mati | Service menunggu dengan backoff. Balasan perintah yang belum terkirim diulang dari `telegram_updates` saat pulih |
| Sumber data mati | Harga ditandai basi beserta umurnya. Valuasi dan risiko memakai referensi lain bila ada, atau menulis "data belum cukup" |
| Gemini mati / kuota habis | Klasifikasi berita kembali ke aturan deterministik, diberi label "tanpa LLM" |
| Laptop tidur | Deteksi lompatan waktu, masa tenggang sebelum menilai service mati (perbaikan O2) |
| Disk rusak / laptop hilang | Backup harian + salinan di luar laptop (lihat [`DATABASE_DESIGN.md` §9](DATABASE_DESIGN.md#9-backup-dan-restore)) |

## 8. Waktu, angka, dan versi

- Database menyimpan UTC (`timestamptz`). Telegram menampilkan WIB.
- Uang dan kuantitas memakai `NUMERIC` di database dan `Decimal` di Python. Float hanya untuk indikator.
- Setiap detektor, pola, aturan risiko, dan template punya versi. Sinyal dan notifikasi menyimpan versi
  yang menghasilkannya, supaya statistik validasi tidak tercampur antarversi.

## 9. Lingkungan

| | Laptop (produksi) | PC dev (Windows + WSL) |
|---|---|---|
| Bot Telegram | @cnyocrypto_bot | @edwinfebrianto66crypto_bot |
| Sumber data | semua host terjangkau | banyak host diblokir Fortinet; pakai fixture/mock untuk Indodax, OKX, CoinGecko, feed |
| Stack | jalan 24/7 | dimatikan, hanya dinyalakan untuk uji |
| Gemini | key produksi | key yang sama boleh, anggaran dihitung per project |
| Backup | wajib | tidak perlu |

## 10. Konfigurasi baru

Semua lewat `.env` / pydantic-settings dengan prefix per service, mengikuti pola `app/core/config.py`.
Nilai default di bawah adalah usulan; yang perlu persetujuan pengguna ditandai *.

| Kunci | Default | Arti |
|---|---|---|
| `BOT_ALLOWED_USER_IDS` | `248936256` | Allowlist pengirim |
| `BOT_POLL_TIMEOUT_S` | `50` | Long polling |
| `BOT_MAX_COMMANDS_PER_MIN` | `30` | Batas laju perintah |
| `BOT_CONFIRM_TTL_S` | `600` | Masa berlaku tombol Konfirmasi/Batalkan |
| `BOT_NL_LLM_FALLBACK` | `false` | Gemini untuk kalimat bebas (pengguna setuju default mati) |
| `GEMINI_API_KEY`, `GEMINI_MODEL` | -, `gemini-3.5-flash-lite` | Adapter LLM |
| `GEMINI_DAILY_BUDGET`, `GEMINI_PER_MINUTE` | `300`, `10` | Anggaran sendiri |
| `PORTFOLIO_FEE_ASSUMPTION_PCT` * | `0.30` | Fee per sisi untuk skenario, bila fee asli tidak diketahui |
| `PORTFOLIO_SLIPPAGE_ASSUMPTION_PCT` * | `0.10` | Slippage per sisi untuk skenario |
| `PORTFOLIO_SELL_TAX_PCT` | `0.21` | PPh 22 final saat jual (PMK 50/2025) |
| `NOTIFY_QUIET_HOURS_WIB` * | `23-06` | Jam tenang untuk P2/P3 |
| `NOTIFY_P1_MAX_PER_HOUR`, `NOTIFY_P2_MAX_PER_HOUR` | `6`, `4` | Anggaran push |
| `REPORT_PORTFOLIO_HOURS_WIB` * | `7` | Jam laporan portofolio harian (C) |
| `UNIVERSE_TOP_N` * | `20` | Jumlah aset hasil discovery |
| `UNIVERSE_MIN_QUOTE_VOLUME_USD` | `10000000` | Volume 24 jam minimum |
| `BACKUP_HOUR_WIB`, `BACKUP_KEEP_DAILY`, `BACKUP_KEEP_WEEKLY` | `3`, `14`, `8` | Jadwal dan rotasi backup |

File konfigurasi baru di `config/`: `feeds.yaml` (sumber berita, tier, kategori, interval) dan
`asset_aliases.yaml` (misalnya "bitcoin" → BTC).

## 11. Keputusan arsitektur

| ID | Keputusan | Alternatif yang ditolak | Alasan |
|---|---|---|---|
| A1 | Upgrade di tempat | proyek baru | mandat pengguna; fondasi sudah teruji |
| A2 | Agen = modul Python biasa | LangGraph, pydantic-ai | alur pendek dan deterministik; state sudah di PostgreSQL (Phase 2 §7) |
| A3 | Klien Telegram httpx sendiri | python-telegram-bot, aiogram | bentrok pin httpx / berat (Phase 2 §7) |
| A4 | Indikator & pola numpy sendiri | TA-Lib di runtime, pandas-ta | ambang tertulis, pola wajib lengkap, konteks tren (Phase 2 §4) |
| A5 | Orchestrator di `notifier` | gate tersebar di tiap service | satu tempat untuk prioritas, anggaran, dan rate limit Telegram |
| A6 | Service baru `bot`, `intel`, `backup` | semua dalam satu proses | isolasi gangguan dan satu poller |
| A7 | Watchlist dibaca ulang dari DB | stream kontrol | lebih sederhana, cukup cepat (≤ 60 detik) |
| A8 | Satu role database aplikasi | role per service | cukup untuk satu pengguna; bisa dipisah nanti |
| A9 | Validasi berat lewat CLI terjadwal | service riset permanen | hemat RAM laptop |

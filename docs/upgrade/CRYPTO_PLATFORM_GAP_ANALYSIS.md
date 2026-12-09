# Gap Analysis: kondisi sekarang vs Personal Crypto Intelligence Agent (Phase 3)

Tanggal: 9 Desember 2026 · Basis kode: `67df851` · Status: selesai, disetujui pengguna 9 Des 2026

Masukan: [`REPOSITORY_AUDIT.md`](REPOSITORY_AUDIT.md) (Phase 1),
[`GITHUB_RESEARCH_REPORT.md`](GITHUB_RESEARCH_REPORT.md) (Phase 2), dan jawaban pengguna.
Dokumen ini hanya membandingkan. Cara membangunnya ada di dokumen Phase 4.

## 1. Ringkasan

- Fondasi yang ada sudah kuat untuk data pasar dan keandalan: runtime service, Redis Streams dengan DLQ,
  watchdog, retry, circuit breaker, rate limiter, candle 10 market × 7 timeframe dengan gap repair, order
  book, cek silang harga, dan outbox Telegram yang idempoten.
- Hampir semua kemampuan yang dilihat pengguna di prompt upgrade belum ada: portfolio memory, perintah
  Telegram, analisis teknikal dan candlestick, berita, komunitas, risiko posisi, cut-loss, peluang,
  prioritas P0–P3, validasi statistik, dan backup.
- Empat risiko paling besar:
  1. Data portofolio tanpa backup. Candle bisa diunduh ulang, catatan transaksi tidak.
  2. Cacat alert yang ada (R1, R4) akan berlipat begitu detektor bertambah. Notification Orchestrator
     harus dibenahi sebelum detektor baru menyala.
  3. Klaim tanpa bukti. Riset Phase 2 menunjukkan Bullish Engulfing + RSI di BTC 15m rugi rata-rata
     −0,34% per trade setelah biaya. Sistem wajib bisa berkata "belum cukup bukti".
  4. Perintah masuk membuka permukaan serangan baru. Allowlist user ID wajib ada sejak baris pertama.
- Urutan yang disarankan: fondasi (backup, perbaikan, bot dev) → portfolio memory → orchestrator →
  analisis teknikal + validasi → risiko → peluang → berita → komunitas.

## 2. Keputusan yang sudah dikunci

| Topik | Keputusan | Sumber |
|---|---|---|
| Fungsi sistem | Informasional saja. Tidak ada order otomatis, tidak ada API key exchange. Trading manual di Ajaib | prompt upgrade, D1–D8 |
| UI | Telegram saja, chat pribadi, tanpa dashboard | D6, D7 |
| Cakupan aset | Kripto saja, fokus trading cepat (1m/5m/15m/1h) | jawaban Q3 |
| Referensi harga | Indodax IDR dan Binance USDT × USDT/IDR, tampilkan selisihnya | jawaban Q4 |
| LLM | Gemini saja, hemat. Fallback LLM untuk kalimat bebas mati secara default | jawaban Q5, poin 2 = YA |
| Biaya | Rp0: sumber dan tier gratis saja | jawaban Q6, D4 |
| Bot dev | Bot terpisah untuk PC dev; @cnyocrypto_bot hanya di laptop | jawaban Q2 |
| Library | numpy + feedparser di runtime; TA-Lib hanya di test; tanpa LangGraph, ccxt, pandas, framework Telegram | Phase 2 |

## 3. Matriks gap

Ukuran: S = beberapa jam sampai 1 hari kerja, M = 2–4 hari, L = lebih dari seminggu. Prioritas: P0 = wajib
sebelum fitur lain dipakai pengguna, P1 = inti upgrade, P2 = penting, P3 = pelengkap.

| # | Kemampuan | Kondisi sekarang | Gap | Ukuran | Bergantung pada | Prioritas |
|---|---|---|---|---|---|---|
| 1 | Backup & restore | Belum ada | `pg_dump` otomatis harian + sebelum migrasi, rotasi, salinan di luar laptop, uji restore | S | - | P0 |
| 2 | Telegram masuk | Keluar saja; `getUpdates` hanya dipakai CLI `telegram-chats` | Long polling, allowlist `248936256`, offset tersimpan, routing perintah, tombol konfirmasi, batas laju | M | bot dev | P0 |
| 3 | Portfolio memory | Belum ada | 7 tabel wajib, ledger append-only, rata-rata tertimbang, P/L terealisasi vs belum, fee & pajak, koreksi, transaksi sebagian dan belum lengkap | L | #1, #2 | P0 |
| 4 | Referensi harga & kurs | Indodax IDR 5 aset (poll 60 s), Binance USDT 5 aset. Tanpa kurs, tanpa pasangan IDR Binance | Binance `USDTIDR` + pasangan IDR, Indodax `usdtidr`, JISDOR harian, umur data, selisih antar-referensi | M | - | P0 |
| 5 | Universe & discovery aset | Watchlist statis 5 aset dari YAML, dimuat saat start | Universe dinamis (likuiditas, filter stablecoin/token saham/umur listing), aset yang dipegang selalu dipantau, `/watchlist`, muat ulang tanpa restart | M | #4 | P1 |
| 6 | Mikrostruktur pasar | Snapshot order book Binance (spread, depth 1%/2%, notional); kolom taker buy di candle | Tekanan beli/jual, imbalance, kekuatan relatif vs BTC, volatilitas realisasi, regime | M | #7 | P1 |
| 7 | Mesin analisis teknikal | 2 detektor (pergerakan harga EWMA σ, anomali volume z) di Binance 5m/15m/1h. Konfirmasi timeframe cacat (R3) | Indikator numpy, 20 pola dengan ambang tertulis, cek konteks (S/R, tren, volume, RSI, MACD, EMA, ATR, multi-timeframe), warm-up, versi detektor | L | numpy | P1 |
| 8 | Validasi & paper trading | Belum ada (hanya replay manual saat kalibrasi) | Backfill dari data.binance.vision, event study per versi detektor, walk-forward, koreksi BH, aturan klaim, ledger paper trading | L | #7 | P1 |
| 9 | Risiko posisi & cut-loss | Belum ada | Level NORMAL–CRITICAL, cek 10 pertanyaan, 4 skenario dengan fee/slippage/pajak, titik impas, alert HIGH PRIORITY saat memburuk | L | #3, #4, #7 | P1 |
| 10 | Laporan peluang (A) | Belum ada | Scanner universe, nilai kualitas bukti, invalidasi tesis, biaya & titik impas, masa berlaku, anti-FOMO | M | #5, #7, #8 | P2 |
| 11 | Notification Orchestrator | Gate alert (cooldown, 6 pesan/jam, shadow mode, grouping) + outbox (rate limit ±1/s). Severity 3 tingkat. Tiap anomali volume dikirim sendiri | P0–P3, dedupe key, cooldown, korelasi lintas timeframe & jenis, digest, masa berlaku per prioritas, jam tenang, jalur balasan perintah, jejak audit | L | - | P0 |
| 12 | Template Telegram A–E | Template sistem + pergerakan harga + volume; laporan kesehatan harian 07:00 WIB | Template A–E baru, laporan kesehatan terpisah dari analisis, anomali volume hanya di digest | M | #11 | P1 |
| 13 | Agen berita | Belum ada | 34 feed gratis yang jalan, sumber resmi, GDELT, dedupe, aturan, klasifikasi Gemini batch berbudget, konfirmasi independen, reaksi harga, P0 terverifikasi | L | #11, #15 | P2 |
| 14 | Agen komunitas | Belum ada | Fear & Greed, mention Bluesky Jetstream per aset, divergensi sentimen vs harga, hanya untuk digest | M | #13 | P3 |
| 15 | Adapter LLM | Belum ada | Klien REST Gemini, anggaran harian, retry 429/503, validasi schema, aturan privasi, fallback kalimat bebas (opt-in) | S | - | P2 |
| 16 | Keamanan perintah | Belum ada permukaan masuk | Allowlist, validasi input, batas laju, tolak chat grup, batas teks LLM sebagai data | S | #2 | P0 |
| 17 | Operasional laptop | 5 container, `mem_limit` total ±2,7 GB, uji 72 jam berjalan | Anggaran RAM/CPU untuk 2 service baru, ukur kecepatan di Z480, runbook | S | Phase 6 | P1 |
| 18 | Retensi data | Candle tanpa retensi (1m tumbuh terus) | Retensi 1m setelah backfill teruji; estimasi ukuran tabel baru | S | #8 | P2 |
| 19 | Test | 302 test, container suite, CI hijau | Property test akuntansi, test parser, golden test template, TA vs TA-Lib, reproduksi event study, test dedupe, E2E dengan bot dev | M | tiap milestone | P0 (berjalan terus) |

## 4. Rincian gap per area

### 4.1 Portfolio memory (#1–#4)

| Aturan di prompt | Kondisi | Yang dibutuhkan |
|---|---|---|
| Bertahan setelah restart | Tidak ada data | Tabel PostgreSQL biasa (bukan hypertable), tanpa retensi, masuk backup harian |
| Konfirmasi hanya setelah simpan berhasil | Tidak ada | Balasan dikirim setelah `COMMIT`. Gagal simpan → "BELUM dicatat" |
| Koreksi dan transaksi sebagian | Tidak ada | Void + transaksi pengganti, jual sebagian (qty, %, atau IDR), posisi dihitung ulang dari ledger |
| Satu metode harga rata-rata | Tidak ada | Rata-rata tertimbang (weighted average cost) |
| P/L terealisasi dan belum terealisasi terpisah | Tidak ada | Disimpan dan ditampilkan terpisah |
| Fee bila diketahui | Fee Ajaib belum diketahui (pengguna belum tahu) | Fee input per transaksi; bila kosong ditandai "belum diketahui"; asumsi default hanya untuk skenario dan selalu diberi label |
| Tidak mencampur aset yang tidak dimiliki | Watchlist pasar ≠ portofolio | Posisi hanya dari transaksi pengguna; watchlist terpisah |
| Jangan mengarang harga beli | - | `/beli BTC 10000` menyimpan modal saja; qty dan harga "menunggu input" |

Harga referensi: Indodax hanya punya 5 aset di watchlist dan Binance punya 7 pasangan IDR (BTC, ETH, BNB,
XRP, SOL, USDT, USDC). Aset lain yang dibeli pengguna di Ajaib (741+ aset) bisa tidak punya harga IDR
langsung. Untuk aset itu, valuasi memakai Binance USDT × USDT/IDR, atau ditandai "harga tidak tersedia".

### 4.2 Notification Orchestrator dan template (#11, #12)

| Sekarang | Target |
|---|---|
| `NotificationRequest(kind, severity, data, silent)` ke stream `alerts.outbox` | Request dengan prioritas P0–P3, `dedupe_key`, `group_key`, `expires_at`, kategori (`analysis`, `portfolio`, `reply`, `system`) |
| Severity INFO/WARNING/CRITICAL | Prioritas + severity terpisah: prioritas menentukan rute, severity hanya isi pesan |
| Gate di `analysis` (cooldown, budget, grouping) | Gate pindah ke orchestrator di `notifier`, satu tempat untuk semua sumber |
| `price_movement` dan `volume_anomaly` dikirim satu per satu | Pergerakan harga masuk korelasi per aset; anomali volume hanya digest (P3) |
| Laporan kesehatan harian 07:00 WIB bercampur dengan pesan pasar | Template E terpisah, tanpa isi analisis |
| Tabel `alerts` hanya 2 jenis, CHECK `kind IN ('price_movement','volume_anomaly')` | Riwayat sinyal umum (`ta_signals`) + riwayat notifikasi dengan status penahanan |

### 4.3 Analisis teknikal dan validasi (#6–#8)

- Detektor yang ada tetap berguna sebagai pemicu "pergerakan tidak biasa", tetapi masuk korelasi per
  aset, bukan pesan sendiri.
- Semua yang dibutuhkan TA sudah ada di candle (OHLCV, `quote_volume`, `trades`, `taker_buy_base`,
  `taker_buy_quote`), jadi tidak perlu sumber data baru.
- Analisis sekarang hanya di market Binance. Analisis untuk posisi IDR memakai candle Indodax untuk 5 aset;
  aset lain memakai Binance USDT.
- Validasi butuh riwayat panjang. data.binance.vision menyediakan kline bulanan dengan checksum (Phase 2).
  Riwayat Indodax tidak bisa diunduh massal (dibatasi 180 request/menit); validasi pola cukup di data
  Binance, lalu dicek ulang di Indodax untuk aset yang dipegang.

### 4.4 Berita, komunitas, LLM (#13–#15)

- Tidak ada kode sama sekali. Sumber gratis yang terbukti jalan dari PC dev: 34 feed (CNBC Indonesia,
  Antara, Fed, SEC, CFTC, BLS, ECB, CoinDesk via FeedBurner, CryptoBriefing, DL News, rekt.news, dan
  lain-lain). Banyak feed kripto lain diblokir di PC dev dan baru bisa diuji dari laptop.
- Gemini Flash-Lite cukup untuk klasifikasi berita (27/30 cocok, 30 judul per request). Anggaran 300
  request/hari cukup bila berita diproses per batch.
- Kategori token unlock dan whale belum punya sumber gratis yang terverifikasi. Ditandai di laporan sebagai
  "tidak dipantau".

## 5. Cacat yang ada dan tempat perbaikannya

Milestone mengacu ke [`IMPLEMENTATION_PLAN.md`](IMPLEMENTATION_PLAN.md).

| ID | Perbaikan | Milestone |
|---|---|---|
| O2 | Deteksi host tidur (loop terlambat jauh dari jadwal atau jam dinding melompat). Setelah bangun, beri masa tenggang 2× jendela heartbeat sebelum menilai service mati; catat "host tidur" di laporan E | M0 |
| T1 | Hentikan job retensi TimescaleDB di database test (`alter_job(..., scheduled => false)`) alih-alih mengandalkan tanggal `FakeClock` | M0 |
| R15 | Validasi `NOTIFY_SOURCE_WINDOWS` saat start; gagal dengan pesan jelas, bukan crash berulang | M0 |
| pip | Image memakai `pip 25.0.1` yang punya kerentanan diketahui; upgrade pip di stage `base` Dockerfile | M0 |
| R9 | Database mati jangan memicu rentetan alert sumber data; laporkan sebagai satu akar masalah | M0 |
| R5 | Abaikan harga CoinGecko yang umurnya > 60 s, atau bandingkan dengan harga Binance pada waktu `last_updated_at` CoinGecko | M3 |
| R6 | Polling OKX tidak bergantung pada stream order book Binance; heartbeat per sumber | M3 |
| R10 | Heartbeat CoinGecko hanya diperbarui oleh respons yang valid dan tidak kosong | M3 |
| R12 | Hormati `Retry-After` pada depth snapshot | M3 |
| R13 | Ronde cek harga memberi beat ke watchdog di tiap ronde | M3 |
| R1 | Settle per kelompok (aset, candle), bukan per alert; setiap pesan dihitung dalam anggaran | M4 |
| R2 | Tampilkan hasil cek silang di pesan pasar | M4 |
| R4 | Kunci korelasi (aset, arah) lintas timeframe; pesan ulang hanya bila besarnya naik nyata | M4 |
| R7 | Simpan hasil cek silang saat candle close, bukan saat keputusan | M4 |
| R8 | Teks eskalasi berdasarkan severity terakhir yang benar-benar terkirim | M4 |
| R11 | Publish ulang mempertahankan anggota grup (idempoten) | M4 |
| R3 | Konfirmasi timeframe di atas memakai candle HTF yang close setelah candle LTF, dengan arah sama dan besar minimum | M5 |
| R14 | Candle hasil gap repair ikut dipublikasikan dengan tanda `repaired`, lalu analysis memutuskan | M5 |

## 6. Yang sengaja tidak dibangun

- Order otomatis, API key exchange, dan API trading Ajaib/Indodax dalam bentuk apa pun.
- Dashboard atau web UI.
- Sumber berbayar: X API, paket berbayar CoinGecko, API berita berbayar.
- Model sentimen lokal (torch/transformers) di laptop.
- LangGraph, pydantic-ai, python-telegram-bot, aiogram, ccxt, dan pandas di runtime.
- Grafik PNG (opsional, setelah fitur inti stabil).
- Reddit, sampai pengguna mau mendaftar aplikasi OAuth.
- Token unlock dan whale tracking, sampai ada sumber gratis yang terverifikasi.

## 7. Risiko dan ketidakpastian

| Risiko | Dampak | Penanganan di rancangan |
|---|---|---|
| Fee dan spread Ajaib belum diketahui | P/L dan titik impas bisa meleset | Fee per transaksi dari pengguna; fee tersirat dihitung bila modal, qty, dan harga diketahui; asumsi default bisa diubah dan selalu berlabel |
| Harga eksekusi Ajaib bisa beda dari Indodax/Binance | Valuasi tidak sama dengan angka di aplikasi | Tampilkan kedua referensi dan selisihnya; API publik Ajaib diuji dari laptop |
| Kecepatan laptop Z480 belum diukur | Analisis bisa terlambat bila universe besar | Ukur di Phase 6 sebelum universe diperbesar; mulai dari universe kecil |
| Kuota Gemini tidak diterbitkan | LLM bisa berhenti mendadak | Anggaran sendiri di bawah angka komunitas; jalur deterministik selalu jalan |
| Validasi bisa menunjukkan sebagian besar pola tidak punya keunggulan setelah biaya | Laporan peluang jarang muncul | Itu hasil yang jujur. Sistem melaporkan konteks dan risiko, bukan janji profit |
| Laptop satu-satunya host | Data hilang bila disk rusak | Backup harian disalin ke luar laptop |
| Bot dev belum ada (token yang dikirim adalah @cnyocrypto_bot, bot produksi) | Uji end-to-end Telegram di PC dev tertunda | Uji inbound di PC dev menunggu bot kedua; sampai itu, test offline dengan server Telegram tiruan |

## 8. Dampak ke Phase 4

Blueprint harus menjawab gap di atas tanpa menambah komponen yang ditolak di §6:

- [`SYSTEM_ARCHITECTURE.md`](SYSTEM_ARCHITECTURE.md): service mana yang bertambah dan batas tanggung jawabnya.
- [`DATA_FLOW.md`](DATA_FLOW.md): alur perintah, valuasi, risiko, berita, dan notifikasi.
- [`DATABASE_DESIGN.md`](DATABASE_DESIGN.md): tabel portofolio, berita, sinyal, validasi, orchestrator, dan backup.
- [`TELEGRAM_COMMAND_DESIGN.md`](TELEGRAM_COMMAND_DESIGN.md): perintah, parser bahasa Indonesia, template A–E.
- [`AGENT_DESIGN.md`](AGENT_DESIGN.md): delapan agen logis, cek 10 pertanyaan, skenario cut-loss, aturan prioritas.
- [`IMPLEMENTATION_PLAN.md`](IMPLEMENTATION_PLAN.md): milestone, kriteria lulus, rencana validasi, kesiapan produksi.

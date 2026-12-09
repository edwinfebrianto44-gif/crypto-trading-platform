# Phase 1: Repository Audit

| | |
|---|---|
| Tanggal | 2026-12-09 |
| Commit diaudit | `67df851` (`master`, sama dengan `origin/master`) |
| Tempat audit | PC Windows, Docker Engine di WSL2 |
| Production | Laptop Linux Mint, menurut `docs/HANDOFF.md`. Tidak bisa diakses dari PC ini. |
| Tujuan | Memahami kondisi nyata sebelum upgrade menjadi Personal Crypto Intelligence Agent |

Legenda bukti: **✅** dibuktikan dengan menjalankan kode, test, atau query. **📖** dari membaca kode.
**📄** dari dokumen proyek, belum saya verifikasi ulang.

Belum ada kode produk yang diubah. File baru hanya laporan ini dan folder `evidence/`.

---

## 1. Ringkasan

1. **Fondasi teknisnya kuat.** 302 test (301 lulus, 1 flaky dengan penyebab yang sudah dibuktikan, lihat T1).
   CI hijau di 5 commit terakhir. ruff dan mypy strict bersih. Data pasar dari Binance, Indodax, OKX, dan
   CoinGecko mengalir, dan pengiriman Telegram berjalan. ✅
2. **Telegram hanya satu arah.** Bot bisa mengirim, tetapi tidak membaca pesan Anda. Tidak ada penerima perintah,
   parser, atau pemeriksaan pengirim. Semua fitur portfolio memory butuh jalur masuk ini lebih dulu. 📖
3. **Belum ada portofolio.** Tidak ada tabel transaksi, average cost, atau P/L. Harga IDR yang tersedia hanya dari
   Indodax untuk 5 aset; harga Ajaib tidak tersedia di sistem. 📖
4. **Analisis yang ada baru dua detektor statistik** (pergerakan harga dan anomali volume) di service `analysis`.
   Tidak ada RSI, MACD, EMA, ATR, pola candlestick, support/resistance, berita, sentimen, risiko posisi, atau LLM. ✅
5. **Pesan pasar berupa alert per kejadian tanpa konteks keputusan**, dan masih ada jalur yang mengirim satu
   kejadian berkali-kali (satu candle dipecah menjadi beberapa pesan, satu pergerakan dikirim lagi di tiap
   timeframe). ✅
6. **Pesan teknis dan pesan pasar masuk ke chat yang sama**, tanpa tingkat prioritas P0–P3. 📖
7. **Dua stack memakai bot yang sama.** Stack di PC ini (kode lama `762f60c`) masih berjalan di samping laptop.
   Pagi ini PC ini mengirim dua alert "SERVICE TIDAK AKTIF" palsu dan satu laporan kesehatan ganda setelah Windows
   bangun dari tidur selama 12 jam 20 menit. ✅

---

## 2. Ruang lingkup dan metode

| Langkah | Hasil |
|---|---|
| Membaca kode: services, analysis, notifier, connectors, market, models, repositories, config, compose, migrasi | Bagian 4–9 |
| Review perilaku independen atas 4 commit dari laptop (`ec36261..67df851`, sekitar 5.200 baris) | 15 temuan, bagian 11.2. Dokumen lengkap dan skrip bukti ada di `evidence/`. |
| `ruff`, `mypy --strict`, unit test lokal | Bersih; 239 lulus, 63 dilewati (butuh Docker) ✅ |
| Seluruh test di container dengan TimescaleDB + Redis sementara | 301 lulus, 1 gagal (T1) ✅ |
| Migrasi ke database sementara lalu dump skema | Bagian 5 ✅ |
| Riwayat CI GitHub Actions | 5 run terakhir di `master` sukses ✅ |
| Log sleep/wake Windows dan tabel `notifications` stack lokal | Temuan O1, O2 ✅ |

Tidak bisa diverifikasi dari PC ini: data production di laptop (isi tabel `alerts`, jumlah pesan per hari setelah
kalibrasi, uji stabilitas 72 jam). Perintah untuk mengambilnya ada di bagian 14.

---

## 3. Inventaris repository

140 file terlacak git.

| Area | File | Baris | Isi |
|---|---|---|---|
| `backend/app/core` | 16 | 1.595 | config, logging dengan redaksi, event bus, runtime service, resiliensi |
| `backend/app/services` | 6 | 1.002 | entry point dan service `ingestor`, `analysis`, `notifier` |
| `backend/app/notifier` | 7 | 911 | klien Telegram, template, outbox, health monitor, laporan harian |
| `backend/app/market` | 8 | 738 | timeframe, candle, order book, sync/gap repair, cek silang harga |
| `backend/app/connectors` | 10 | 656 | Binance REST/WS, Indodax, OKX, CoinGecko |
| `backend/app/repositories` | 6 | 622 | query database |
| `backend/app/analysis` | 4 | 568 | detektor, engine, gate alert pasar |
| `backend/app/models` | 7 | 355 | model tabel |
| lainnya (`cli.py`, `schemas`) | 4 | 191 | perintah operasional, skema watchlist |
| **Total aplikasi** | | **≈ 6.640** | |
| `backend/tests` | 30 | 3.479 | unit 2.114, integration 1.324 |
| `backend/alembic/versions` | 7 | 428 | migrasi `0001`–`0007` |
| `infrastructure/` | 10 | 418 | skrip operasional dan init database |
| `docs/` | 9 | 1.457 | blueprint, worklog, arsitektur, deployment |

---

## 4. Service dan konfigurasi

### 4.1 Service (`compose.yaml`)

| Service | Fungsi sekarang |
|---|---|
| `timescaledb` | PostgreSQL 16 + TimescaleDB 2.32.2, volume `pgdata` |
| `redis` | Redis 7.4 dengan AOF; event bus, state circuit breaker dan rate limiter, heartbeat |
| `migrate` | Job sekali jalan: migrasi Alembic (role owner) lalu seed watchlist |
| `ingestor` | Semua pengambilan data pasar (bagian 6–7) |
| `analysis` | Alert #2 pergerakan harga dan #3 anomali volume, shadow mode |
| `notifier` | Satu-satunya pengirim Telegram: outbox, health monitor, laporan kesehatan harian |

Hardening: tanpa port host, `read_only`, `cap_drop: ALL`, user non-root, batas memori per service. ✅

### 4.2 Konfigurasi (`backend/app/core/config.py`)

| Prefix | Isi penting (default) |
|---|---|
| `DB_`, `REDIS_` | koneksi; password wajib diisi, tanpa default |
| `TELEGRAM_` | `BOT_TOKEN`, `CHAT_ID` (satu chat tujuan) |
| `NOTIFY_` | service dan sumber yang dipantau, ambang mati 90 detik (service) dan 150 detik (sumber; CoinGecko 900 detik), laporan harian 07:00 WIB, pesan kedaluwarsa setelah 3.600 detik, pesan "aktif" maksimal sekali per 600 detik |
| `INGEST_` | endpoint dan interval: sampel order book 30 detik, depth 300 detik, Indodax 60 detik, OKX 30 detik, CoinGecko 300 detik; batas weight Binance 600/menit |
| `ALERT_` | `SHADOW_MODE=true`, maksimal 6 pesan per jam, candle lebih tua dari 900 detik tidak dianalisis |

### 4.3 Watchlist (`config/watchlist.yaml`)

5 aset (BTC, ETH, SOL, BNB, XRP), masing-masing dengan market Binance USDT dan Indodax IDR, jadi 10 market.
Daftar ini statis. Service memuat market saat start, jadi perubahan watchlist butuh restart. Tidak ada asset
discovery. 📖

---

## 5. Database

Hasil migrasi ke database sementara (versi `0007_price_checks`). ✅

| Tabel | Jenis | Isi | Kompresi / retensi |
|---|---|---|---|
| `assets`, `markets`, `watchlist` | biasa | referensi aset dan market | – |
| `job_runs` | biasa | riwayat job (seed, laporan harian) | – |
| `system_events` | hypertable, chunk 7 hari | event service dan circuit breaker | retensi 90 hari |
| `notifications` | biasa | riwayat pesan Telegram dan status kirim | – |
| `candles` | hypertable, chunk 30 hari | OHLCV per market dan timeframe | kompresi setelah 30 hari; tanpa retensi |
| `orderbook_snapshots` | hypertable, chunk 7 hari | bid/ask, spread, notional 20 level, depth ±1% dan ±2% | kompresi 7 hari, retensi 90 hari |
| `price_checks` | hypertable, chunk 7 hari | selisih harga Binance dengan OKX/CoinGecko | kompresi 7 hari, retensi 90 hari |
| `alerts` | biasa | setiap kandidat alert pasar, bukti, keputusan gate | – |

Belum ada tabel untuk: portofolio dan transaksi, indikator teknikal, pola candlestick, berita, sentimen, penilaian
risiko, peluang, dan laporan. Kolom `alerts.kind` dibatasi `CHECK` hanya untuk `price_movement` dan
`volume_anomaly`, jadi jenis alert baru butuh migrasi.

---

## 6. Sumber data eksternal

| Sumber | Mode | Frekuensi | Heartbeat | Dipakai untuk |
|---|---|---|---|---|
| Binance `data-stream.binance.vision` | WebSocket, 35 stream kline (5 pair × 7 timeframe) | live | `src:binance.ws` | candle |
| Binance `data-stream.binance.vision` | WebSocket `depth20@1000ms` | sampel 30 detik | `src:binance.book` | spread, notional |
| Binance `data-api.binance.vision` | REST | backfill, gap repair tiap 10 menit, depth tiap 5 menit | – | riwayat, depth ±1/±2% |
| Indodax `tradingview/history_v2` | REST polling | 60 detik | `src:indodax.rest` | candle IDR 1m–1d |
| OKX `market/ticker` | REST | 30 detik | `src:okx.rest` | cek silang harga |
| CoinGecko `simple/price` | REST, tanpa key | 300 detik | `src:coingecko` | cek silang harga |
| Telegram Bot API | REST keluar saja | sesuai pesan | – | notifikasi |

Semua gratis dan tanpa API key exchange. Jaringan PC ini (firewall Fortinet) memblokir sebagian domain kripto; di
jaringan laptop semuanya terjangkau. 📄

---

## 7. Background processing

| Service | Loop | Pemicu atau interval |
|---|---|---|
| `ingestor` | `binance_stream` → antrean → `candle_writer` | live; menulis per batch, lalu kirim `md.kline.closed` |
| | `candle_sync` | saat start, setelah reconnect, tiap 10 menit |
| | `book_stream`, `book_sampler` | live; simpan tiap 30 detik |
| | `depth_snapshot` | tiap 5 menit |
| | `price_check` | OKX tiap 30 detik, CoinGecko tiap 5 menit |
| | `idr_live` (1m), `idr_sync` (5m–1d) | tiap 60 detik |
| `analysis` | `kline_consumer` | tiap `md.kline.closed` (deteksi di 5m, 15m, 1h) |
| | `alert_publisher` | tiap 5 detik; kandidat kedaluwarsa diperiksa tiap 60 detik |
| `notifier` | `system_health_consumer`, `outbox_consumer` | stream `system.health`, `alerts.outbox` |
| | `health_monitor` | tiap 15 detik; 2 service dan 5 sumber |
| | `daily_report` | dicek tiap 30 detik, dikirim sekali setelah 07:00 WIB |

Tidak ada library scheduler; semua jadwal berupa loop dengan interval tetap. Belum ada job terjadwal untuk backup,
laporan mingguan, atau laporan portofolio. Setiap loop diawasi watchdog. 📖

---

## 8. Analisis yang sudah ada

### 8.1 Detektor (`backend/app/analysis/`)

| | #2 Pergerakan harga | #3 Anomali volume |
|---|---|---|
| Timeframe | 5m, 15m, 1h (Binance saja) | sama |
| Ukuran | log return dibagi volatilitas EWMA (λ 0,94) dari ≥ 200 candle | robust z dari log volume terhadap jam yang sama dalam minggu, 8 minggu |
| Ambang | 3σ / 4,5σ / 6σ dan gerak minimum 0,75–1,5% | z ≥ 4 / ≥ 7 dan minimal 3× median |
| Konfirmasi | candle timeframe di atasnya (1h: candle 1h berikutnya) | harga bergerak ≥ 3σ, atau volume candle berikutnya tetap z ≥ 3 |

Gate: cooldown per (aset, jenis), batas 6 pesan per jam, shadow mode (hanya HIGH dan EXTREME dikirim),
penggabungan pair pada candle yang sama, dan penurunan severity bila harga Binance berbeda dari OKX/CoinGecko.
Setiap kandidat disimpan di `alerts` beserta bukti dan alasan ditahan. 📖

### 8.2 Kalibrasi

Malam pertama shadow mode menghasilkan 16 pesan dalam 5,5 jam, 14 di antaranya anomali volume. Replay 30 hari
dengan aturan baru memperkirakan 1,3 pesan volume dan sekitar 4–5 pesan pasar per hari. 📄 Angka ini dihitung
dari data yang sama dengan yang dipakai memilih ambang, jadi baru menunjukkan jumlah pesan turun, belum menunjukkan
bahwa alert yang tersisa berguna.

### 8.3 Yang belum ada (hasil pencarian kode) ✅

| Kemampuan target | Ditemukan di kode |
|---|---|
| Indikator RSI, MACD, EMA, ATR, Bollinger, VWAP | tidak ada |
| Pola candlestick | tidak ada |
| Support/resistance, analisis multi-timeframe | tidak ada |
| Berita, RSS, ekonomi, geopolitik | tidak ada |
| Sentimen komunitas | tidak ada |
| Portofolio dan transaksi | tidak ada |
| Risiko posisi, skenario kerugian | tidak ada |
| LLM, orchestrator agen | tidak ada |
| Backtest, paper trading | tidak ada (hanya replay manual saat kalibrasi) |

---

## 9. Telegram

### 9.1 Jenis pesan sekarang (`backend/app/notifier/messages.py`)

| Jenis | Kategori | Pemicu |
|---|---|---|
| `system_online` | sistem | setiap notifier start (maksimal sekali per 10 menit) |
| `service_down` / `service_recovered` | sistem | heartbeat service hilang ≥ 90 detik / kembali |
| `data_source_down` / `data_source_recovered` | sistem | sumber data diam ≥ 150 detik / kembali |
| `system_health_report` | sistem | harian 07:00 WIB |
| `price_movement` | pasar | alert #2 yang lolos gate |
| `volume_anomaly` | pasar | alert #3 yang lolos gate |
| `test` | sistem | perintah CLI |

Severity hanya `INFO`, `WARNING`, `CRITICAL`. Semua pesan ke satu `TELEGRAM_CHAT_ID`.

### 9.2 Pengiriman

Antrean `alerts.outbox`, rate limit sekitar 1 pesan/detik, retry dengan `retry_after`, idempoten lewat tabel
`notifications`, pesan lebih tua dari 1 jam tidak dikirim, escape HTML untuk semua nilai dinamis. ✅ (test)

### 9.3 Yang belum ada

- Penerimaan pesan dan perintah dari Anda. `getUpdates` hanya dipakai perintah CLI `telegram-chats`.
- Pemeriksaan pengirim. Bot Telegram bisa dihubungi siapa saja; data portofolio harus dibatasi ke user ID Anda.
- Tingkat P0–P3, routing pesan teknis ke tempat terpisah, agregasi lintas jenis pesan, dan masa berlaku per prioritas.
- Laporan portofolio, laporan peluang, alert berita, dan konfirmasi perintah.

Catatan teknis untuk desain: tanpa port publik, perintah Telegram harus diterima lewat long polling, dan Telegram
hanya mengizinkan satu poller per token. Dua stack dengan bot yang sama akan saling bertabrakan (HTTP 409).

---

## 10. Kualitas dan keamanan

| Aspek | Status |
|---|---|
| Test | 302 test; 301 lulus, 1 flaky (T1) ✅ |
| CI | 5 run terakhir di `master` sukses ✅ |
| Lint dan tipe | ruff dan mypy strict bersih ✅ |
| Dependensi | pip-audit bersih per 2026-12-08; `requirements.txt` tidak berubah sejak itu 📄 |
| Rahasia | `.env` tidak terlacak git; token tidak muncul di file workspace ✅ |
| Jaringan | tanpa port host 📖 |

Risiko yang akan muncul bersama fitur baru:
- Perintah masuk membuka permukaan serangan baru: siapa pun bisa mengirim pesan ke bot. Perlu allowlist user ID,
  batas laju perintah, dan validasi input.
- Data portofolio adalah data keuangan pribadi dan tidak bisa diambil ulang seperti candle. **Backup otomatis harus
  ada sebelum portfolio memory dipakai.** Saat ini backup belum dikonfigurasi.
- Teks berita dan komunitas tidak tepercaya. Jika LLM dipakai, teks itu hanya boleh menjadi data, bukan instruksi.

Tindakan manual yang masih tertunda: revoke token GitHub lama, ganti token bot Telegram yang pernah dikirim lewat
chat.

---

## 11. Temuan

### 11.1 Operasional

| ID | Severity | Temuan | Bukti |
|---|---|---|---|
| O1 | High | Dua stack aktif dengan bot yang sama: PC ini (image 2026-12-08 16:40 WIB, migrasi `0003`, `analysis` masih placeholder) dan laptop. Akibatnya laporan harian ganda, alert sistem ganda, dan nanti konflik long polling. | Tabel `notifications` PC ini: 5 pesan pagi ini (07:57–07:58 WIB). ✅ |
| O2 | Medium | Health monitor tidak mendeteksi host yang tidur. Setelah bangun, heartbeat semua service terlihat tua, jadi `service_down` langsung terkirim, lalu `service_recovered` 15 detik kemudian. Logika yang sama ada di kode terbaru (`notifier/health.py`, `down_since = max(last_seen, since)`). | Windows tidur 19:37:23 s.d. 07:57:40 WIB; alert "tidak aktif 12 jam 20 menit" untuk `ingestor` dan `analysis` pukul 07:57:44. ✅ |

### 11.2 Alert pasar (review `ec36261..67df851`)

Rincian, skenario, dan saran perbaikan ada di `evidence/review-ec36261-67df851.md`.

| ID | Severity | Lokasi | Temuan | Bukti |
|---|---|---|---|---|
| R1 | High | `analysis/engine.py:254-287`, `repositories/alerts.py:148-157` | Jeda 15 detik dihitung per alert, sehingga satu candle terpecah menjadi beberapa pesan, dan pesan lanjutan tidak dihitung dalam batas 6 per jam. Alert volume yang dikonfirmasi harga dan yang dikonfirmasi candle berikutnya (5 menit kemudian) selalu terpisah. | `review_s2`: keputusan 2 detik terpisah → 2 pesan; 5 keputusan dalam 8 detik → 3 pesan ✅ |
| R2 | Medium | `notifier/templates.py:305-328` | Pesan pergerakan harga tidak menampilkan hasil cek silang. Alert yang diturunkan karena PRICE DIVERGENCE tampil sebagai HIGH biasa. | `review_s1` ✅ |
| R3 | Medium | `analysis/detectors.py:39-52`, `analysis/gate.py:39-58` | Konfirmasi timeframe di atas bisa mengonfirmasi dirinya sendiri: jika candle 5m adalah candle terakhir dalam 15m, harga penutupnya sama, jadi selalu "terkonfirmasi". Gerak +1% yang tinggal +0,05% juga lolos. | `review_s1` ✅ |
| R4 | Medium | `analysis/gate.py:29,104-125` | Satu pergerakan bisa terkirim di tiap timeframe: alert 15m dan 1h diputuskan 45–60 menit setelah candle, melewati cooldown 10/30 menit. Contoh: satu penurunan terkirim pukul 03:15, 04:00, dan 05:00. | `review_s3` ✅ |
| R5 | Medium | `market/price_checker.py:41,137-151` | Harga CoinGecko yang tertinggal (sampai 100 detik terukur) terbaca sebagai divergensi saat pasar bergerak cepat, lalu menurunkan severity. Di shadow mode, HIGH yang turun ke MODERATE tidak dikirim. | Dihitung dengan fungsi asli (`review_s3`); belum terlihat di production |
| R6 | Medium | `market/price_checker.py:94-97,120-121` | Saat stream order book Binance putus, OKX tidak dipanggil dan heartbeat-nya berhenti, sehingga muncul alert palsu "DATA SOURCE FAILURE okx.rest". | `review_s2`: 0 request OKX dalam 180 detik ✅ |
| R7–R15 | Low | beberapa | Cek silang dibaca saat keputusan, bukan saat candle; "UPDATE naik dari MODERATE" untuk MODERATE yang tidak pernah dikirim; database mati memicu alert sumber berantai; heartbeat CoinGecko diperbarui walau respons kosong; anggota grup bisa hilang saat publish diulang; depth snapshot mengabaikan `Retry-After`; ronde cek harga tidak memberi beat ke watchdog; candle hasil gap repair tidak dianalisis; `NOTIFY_SOURCE_WINDOWS` yang salah membuat notifier crash berulang alih-alih gagal saat start. | dokumen review |

Diperiksa tanpa temuan: rumus EWMA, robust z, baseline volume, depth dan spread, konversi USD→USDT, jendela Indodax,
idempotensi, kesesuaian migrasi `0004`–`0007` dengan model, escape HTML, penanganan rahasia.

### 11.3 Test dan dokumentasi

| ID | Severity | Temuan | Bukti |
|---|---|---|---|
| T1 | Low | `test_notifier_persists_system_events_idempotently` flaky. Test menyimpan event bertanggal 2026-01-01 (waktu default `FakeClock`). Kebijakan retensi 90 hari yang dibuat migrasi langsung berjalan dan bisa menghapus baris itu sebelum diperiksa. Test lain yang menulis ke tabel dengan retensi berisiko sama. | Uji terpisah: baris 2026-01-01 hilang 3 detik setelah kebijakan dibuat ✅ |
| T2 | Low | Perubahan lokal yang belum di-commit di `docs/blueprint/01-implementation-blueprint.md` mengembalikan deliverable #8 ke "Monitoring dashboard, service `api`", bertentangan dengan keputusan D7. | `git diff` ✅ |

### 11.4 Technical debt yang memengaruhi upgrade

| Item | Dampak |
|---|---|
| Watchlist statis 5 aset, dimuat saat start | Asset discovery dan `/watchlist` butuh pemuatan ulang tanpa restart |
| `alerts` khusus dua jenis alert, severity tiga tingkat | Notification Orchestrator butuh model prioritas dan jenis yang lebih umum |
| Analisis hanya di market Binance | Risiko posisi dalam IDR butuh harga IDR; sekarang hanya Indodax untuk 5 aset |
| Candle hasil gap repair tidak dianalisis (R14) | Analisis berbasis event bisa melewatkan candle setelah gangguan |
| Candle 1m tanpa retensi | Tumbuh terus; sudah direncanakan di Fase 6 |
| Belum ada backup otomatis | Wajib sebelum ada data transaksi pengguna |

---

## 12. Kondisi operasional

| Mesin | Status |
|---|---|
| Laptop Linux | Production menurut handoff: kode `67df851`, uji stabilitas 72 jam dimulai 2026-12-09 03:22 WIB, paling cepat selesai 2026-12-12 03:22 WIB. 📄 |
| PC ini | Stack `crypto-intel` dengan kode lama berjalan sejak 2026-12-08 16:41 WIB dan ikut mengirim ke chat yang sama (O1). ✅ |

---

## 13. Yang bisa dipakai ulang untuk target baru

| Komponen | Dipakai untuk |
|---|---|
| Runtime service, event bus, watchdog, retry, circuit breaker, rate limiter | Semua agen baru |
| Candle 10 market dan 7 timeframe, dengan gap repair | Indikator, pola candlestick, backtest, paper trading |
| Order book (spread, depth, notional bid/ask) | Likuiditas dan imbalance order book |
| Candle IDR Indodax | Valuasi portofolio dalam rupiah (pengganti harga Ajaib, perlu diverifikasi) |
| Cek silang harga | Bukti kualitas data untuk audit dan confidence |
| Pola tabel `alerts` (bukti, keputusan, alasan ditahan) | Dasar riwayat notifikasi di Notification Orchestrator |
| Outbox notifier dan template | Dasar Telegram Reporting Agent |

Perbandingan lengkap dengan target menjadi isi Phase 3 (`CRYPTO_PLATFORM_GAP_ANALYSIS.md`).

---

## 14. Data production yang perlu diambil dari laptop

Jalankan di laptop dari folder repository, lalu kirim hasilnya. Data ini dipakai untuk mengukur jumlah dan jenis
pesan yang benar-benar terkirim.

```bash
docker compose exec -T timescaledb psql -U postgres -d crypto_intel -c "
SELECT (requested_at AT TIME ZONE 'Asia/Jakarta')::date AS hari, kind, status, count(*)
FROM notifications GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"

docker compose exec -T timescaledb psql -U postgres -d crypto_intel -c "
SELECT kind, timeframe, severity, status, count(*)
FROM alerts WHERE metrics->>'detector_version' = '2'
GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4"
```

---

## 15. Keputusan yang dibutuhkan sebelum Phase 2–4

| ID | Pertanyaan | Alasan |
|---|---|---|
| Q1 | Boleh stack di PC ini dihentikan (`docker compose stop`)? | O1, dan syarat perintah Telegram |
| Q2 | Untuk pengembangan dan pengujian di PC ini, bersedia membuat bot Telegram kedua? | Uji perintah tanpa mengganggu chat utama dan tanpa konflik long polling dengan production |
| Q3 | Aset apa saja yang Anda pegang dan perdagangkan di Ajaib? Apakah riwayat transaksi Ajaib bisa diekspor? | Menentukan aset awal portofolio, cakupan asset discovery, dan cara mengisi harga, jumlah, dan fee yang akurat |
| Q4 | Harga acuan valuasi portofolio: Indodax IDR, Binance USDT dikali kurs USD/IDR, atau keduanya dengan selisih ditampilkan? | Harga Ajaib belum tersedia di sistem; ketersediaan API Ajaib akan dicek di Phase 2 |
| Q5 | Penyedia dan batas biaya bulanan LLM? | Bahasa alami dan interpretasi berita; perintah berformat tetap bisa diproses tanpa LLM |
| Q6 | Reddit dan X tetap tidak dipakai (keputusan D4: hanya sumber gratis), atau ada budget untuk X? | Menurut laporan pihak ketiga, akses Reddit untuk aplikasi baru sedang ditutup (akan dicek ulang di Phase 2); X berbayar per request |
| Q7 | Perubahan lokal blueprint (T2) boleh dibuang? | Basi dan bertentangan dengan D7 |

---

## Lampiran A: Bukti

| Bukti | Lokasi atau perintah |
|---|---|
| Review perilaku commit `ec36261..67df851` | `docs/upgrade/evidence/review-ec36261-67df851.md` |
| Skrip yang mereproduksi R1–R6 | `docs/upgrade/evidence/review_s1..s4_*.py`, jalankan dengan `backend/.venv` Python dari root repository |
| Test lengkap | `docker compose -f compose.test.yaml run --rm --build tests` |
| Skema database | migrasi `alembic upgrade head` ke database test, lalu `pg_dump --schema-only` |
| Riwayat CI | `GET https://api.github.com/repos/edwinfebrianto44-gif/crypto-trading-platform/actions/runs` |
| Sleep/wake Windows | Event Viewer, `Microsoft-Windows-Power-Troubleshooter` id 1 |

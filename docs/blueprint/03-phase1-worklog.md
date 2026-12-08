# Fase 1: Worklog

## Status per 2026-12-08

| Item | Status |
|---|---|
| `.wslconfig` (`instanceIdleTimeout=-1`, `vmIdleTimeout=-1`) | Selesai. Diverifikasi: distro tetap berjalan setelah 120 detik idle, container tidak restart. |
| Token GitHub dihapus dari URL remote | Selesai. Tidak ada salinan token di git config, `~/.git-credentials`, history, atau file workspace. Push berikutnya memakai Git Credential Manager (login browser). Token lama tetap harus di-revoke di GitHub. |
| Folder sementara analisis dihapus | Selesai. |
| Token bot Telegram | Disimpan di `.env` (git-ignored). `getMe` valid: `@cnyocrypto_bot`. Token pernah dikirim lewat chat, jadi disarankan diganti via @BotFather `/revoke`. |
| Chat ID | Menunggu: bot belum menerima pesan dari user (`telegram-chats` kosong). |

## Slice 1: jalur notifikasi Telegram (selesai, menunggu chat ID untuk uji kirim nyata)

Keputusan implementasi:
- Klien Bot API tipis di atas `httpx` (bukan aiogram): hanya `getMe`, `sendMessage`, `getUpdates`; kontrol penuh atas retry, rate limit, dan redaksi token.
- Template berupa fungsi Python dengan escape HTML eksplisit (bukan Jinja2).
- Waktu WIB memakai offset tetap UTC+7 (WIB tanpa DST), tidak bergantung pada paket tzdata.

Komponen:
1. Outbox `alerts.outbox` → notifier → Telegram: rate limit per chat (bucket 3, isi ulang 1/detik), retry menghormati `retry_after`, idempotensi lewat tabel `notifications` (migrasi `0002`), pesan lebih tua dari 1 jam tidak dikirim (status `expired`), ditolak permanen → `failed`.
2. Health monitor: service tanpa heartbeat ≥ 90 detik → "SERVICE TIDAK AKTIF"; kembali → "SERVICE PULIH". State di Redis sehingga restart notifier tidak mengulang alert.
3. System Health Report harian 07:00 WIB (#9), tercatat di `job_runs` agar tidak terkirim dua kali.
4. Pesan "aktif" saat notifier start, maksimal sekali per 10 menit.
5. Mode jeda: tanpa `TELEGRAM_CHAT_ID`, notifier tetap menyimpan event sistem; pesan menunggu di stream.
6. CLI: `telegram-chats`, `send-test-message`.

Verifikasi: 152 test lulus di container (37 baru: klien Telegram dengan HTTP mock, template, health monitor, delivery idempoten/expired/permanen/transien terhadap database nyata, query laporan harian).

## Temuan jaringan: akses sumber data dari mesin ini

Diukur dengan `infrastructure/scripts/check-sources.sh` dari WSL (2026-12-08):

| Sumber | Hasil |
|---|---|
| `data-api.binance.vision` (REST), `data-stream.binance.vision` (WebSocket), `data.binance.vision` (dump historis) | Bisa diakses |
| Tokocrypto API (pasangan IDR, grup Binance) | Bisa diakses |
| Alternative.me Fear & Greed, Bluesky Jetstream, Telegram | Bisa diakses |
| `api.binance.com`, `stream.binance.com`, CoinGecko, Indodax, Kraken, Coinbase, OKX, Bybit, KuCoin | Gagal TLS: sertifikat yang diterima diterbitkan **Fortinet** (FortiGate), bukan CA publik |

Kesimpulan: jaringan tempat mesin ini berada (firewall FortiGate) menyadap atau memblokir sebagian besar domain kripto. Windows juga menolak koneksi tersebut. Kontrol ini tidak boleh dilewati (misalnya mematikan verifikasi TLS atau memercayai CA firewall).

Dampak ke desain Fase 1:
- Sumber utama tetap Binance lewat domain `*.binance.vision`, yang memang dirancang sebagai endpoint market data.
- Pasangan IDR memakai Tokocrypto (bukan Indodax) selama di jaringan ini.
- Pembanding harga antar-exchange dan CoinGecko tidak tersedia di jaringan ini. Analisis tetap berjalan, tetapi pemeriksaan divergensi harga ditandai "sumber pembanding tidak tersedia" dan menurunkan confidence. Di VPS semua sumber diperiksa ulang dengan skrip yang sama.

Uji nyata 2026-12-08 (chat @Cnyo66, chat ID 248936256): pesan "aktif", laporan harian, pesan uji, serta
alert service mati/pulih (`infrastructure/scripts/alert-smoke.sh`) terkirim; latensi antrean → Telegram < 1 detik.

## Slice 2a (selesai 2026-12-08): candle Binance

Hasil di stack lokal:
- 35 seri (5 pasangan × 7 timeframe) terisi sesuai kedalaman riwayat; listing lebih baru mengikuti tanggal
  listing (SOL 2020-08, XRP 2018-05, BNB 2017-11). Pemeriksaan lubang: 0 candle hilang di semua seri.
- Candle 1m live tiba ±20–45 detik setelah menit ditutup.
- `source-failure-smoke.sh`: alamat WebSocket dirusak → "DATA SOURCE FAILURE" terkirim setelah 129 detik →
  alamat dipulihkan → "DATA SOURCE PULIH" 22 detik kemudian → candle yang terlewat terisi ulang (0 lubang).
- `recovery-smoke.sh` lulus dengan ingestor sungguhan (graceful stop, SIGKILL, restart Redis).

Bug yang ditemukan saat uji nyata dan sudah diperbaiki (masing-masing dengan regression test):
1. Candle harian 2018-02-08 berakhir lebih awal karena trading Binance dihentikan; validasi lama menolaknya
   dan membuat ingestor crash berulang. Sekarang candle seperti itu disimpan apa adanya (`is_complete=False`),
   baris rusak dilewati, dan error satu seri tidak menghentikan seri lain.
2. Candle live yang tersimpan sebelum backfill dianggap tanggal listing, sehingga riwayat tidak diambil.
3. Backfill yang terputus tidak dilanjutkan jika bagian yang hilang lebih tua dari jendela perbaikan.
4. Periode sebelum listing dilaporkan sebagai gap exchange pada setiap start.

Rincian desain:

Cakupan: 5 pasangan USDT × 7 timeframe (1m, 5m, 15m, 1h, 4h, 1d, 1w).
- REST `data-api.binance.vision`: backfill riwayat dan perbaikan gap; rate limit berbasis weight (bucket Redis), circuit breaker, retry dengan `Retry-After`.
- WebSocket `data-stream.binance.vision`: candle tertutup secara langsung; reconnect dengan backoff, reconnect terjadwal sebelum batas 24 jam, penanganan `serverShutdown`.
- Setiap (re)connect dan setiap 10 menit: perbaikan gap dari candle terakhir di database sampai sekarang.
- Validasi: invarian OHLC, nilai positif dan finite, alignment waktu (1w mulai Senin 00:00 UTC), hanya candle tertutup.
- Tabel `candles` (hypertable, chunk 30 hari). Retensi per timeframe (1m 180 hari) dibuat di Fase 6 sebagai job hapus harian, karena retensi TimescaleDB bekerja per chunk, bukan per timeframe.
- Event `md.kline.closed` hanya untuk candle live (bukan riwayat backfill).
- Alert #8 Data Source Failure: candle 1m tertutup tidak datang ≥ 5 menit → alert; pulih → pesan pemulihan. Dimonitor notifier dari heartbeat sumber di Redis.

Ditunda ke slice 2b: order book (spread, depth), pasangan IDR Tokocrypto, alert #2 dan #3 (mode shadow).
Riwayat default: 1m 35 hari, 5m 180 hari, 15m 1 tahun, 1h 2 tahun, 4h 3 tahun, 1d dan 1w 10 tahun.

## PC kedua (Linux Mint, Lenovo Z480), 2026-12-08 malam

Stack dipindah ke laptop Linux. Semua sumber di `check-sources.sh` terjangkau dari jaringan ini, termasuk
`api.binance.com`, Indodax, CoinGecko, dan exchange pembanding (tidak ada firewall FortiGate). Laptop sudah siap
24/7: `sleep.target` dan `suspend.target` di-mask, tutup layar diabaikan, Docker aktif saat boot.

Masalah yang ditemukan saat setup dan sudah diperbaiki:
1. File rahasia bernama `env`, bukan `.env`: Compose tidak membacanya dan git tidak mengabaikannya. Diganti nama
   ke `.env` (izin 600).
2. Start pertama gagal: `migrate` keluar dengan `Connection refused`. Healthcheck `pg_isready` lewat Unix socket
   sudah "healthy" saat server sementara milik entrypoint (hanya socket, tanpa TCP) masih berjalan, lalu server
   itu dimatikan dan dijalankan ulang. Healthcheck sekarang memeriksa lewat TCP (`-h 127.0.0.1`) di
   `compose.yaml` dan `compose.test.yaml`. Diverifikasi: selama init, socket menjawab sementara TCP belum.

## Slice 2b (selesai 2026-12-08): order book, pasangan IDR, alert #2 dan #3 (shadow mode)

Order book Binance:
- Stream `<pair>@depth20@1000ms` (satu koneksi untuk 5 pasangan) → sampel tiap 30 detik: bid/ask terbaik,
  spread (bps), notional 20 level. Heartbeat `src:binance.book`; alert #8 berlaku juga untuk sumber ini.
- REST `/api/v3/depth` tiap 5 menit → depth dalam ±1% dan ±2% dari mid. Ukuran snapshot dipilih per pasangan:
  1.000 level tidak mencapai ±2% untuk BTCUSDT (jangkauan 0,5–1%) dan ETHUSDT (±1,9%), jadi keduanya otomatis
  memakai 5.000 level (weight 250); SOL, BNB, XRP cukup 1.000 (weight 50). Total sekitar 130 weight per menit.
- Contoh nilai pertama (20:15 WIB): spread BTCUSDT 0,002 bps, depth ±1% BTCUSDT sekitar US$8–9 juta per sisi.

Pasangan IDR (keputusan berubah dari rencana awal):
- Tokocrypto tidak dipakai: endpoint kline dan trade publiknya kosong untuk BTC_IDR dan pasangan lain (hanya
  depth yang berisi). Indodax terjangkau dari jaringan ini dan menyediakan OHLC lewat API publik resmi.
- Market `BTCIDR`, `ETHIDR`, `SOLIDR`, `BNBIDR`, `XRPIDR` di exchange `indodax`, timeframe 1m sampai 1d. 1w
  tidak diambil karena candle mingguan Indodax mulai hari Kamis.
- Indodax tidak punya stream kline publik; ingestor mem-poll tiap menit (5 detik setelah pergantian menit).
  Candle baru tersimpan sekitar 5–7 detik setelah ditutup. Candle tersimpan dicocokkan dengan API: 27 dari 27
  sama persis.
- Kolom yang tidak dilaporkan Indodax (quote volume, jumlah trade, taker volume) disimpan NULL (migrasi 0005).

Bug yang ditemukan saat uji nyata dan sudah diperbaiki (masing-masing dengan regression test):
1. Satu respons Indodax hanya mencakup rentang waktu tertentu (9 hari untuk 1m/5m/15m, 27 hari untuk 1h) dan
   mengembalikan bagian terbaru saja. Jendela 5.000 bar untuk 15m (52 hari) dan 1h (208 hari) meninggalkan
   lubang (13.500 dan 14.040 candle). Jendela sekarang dibatasi per timeframe (`MAX_SPAN_MS`).
2. Backfill awal IDR (369 request) menunda polling 1m beberapa menit, sehingga alert "DATA SOURCE FAILURE
   indodax.rest" palsu terkirim dua kali (20:16 dan 21:05 WIB) disusul pesan pulih. 1m sekarang punya loop
   sendiri (`idr_live`), terpisah dari timeframe lain (`idr_sync`).

Alert #2 (pergerakan harga) dan #3 (anomali volume), service `analysis`:
- Detektor, konfirmasi, gate, dan shadow mode dijelaskan di `docs/ARCHITECTURE.md`. Semua alert disimpan di
  tabel `alerts` (migrasi 0006) beserta bukti dan alasan ditahan.
- Shadow mode aktif (`ALERT_SHADOW_MODE=true`): hanya HIGH dan EXTREME yang dikirim. Jumlah alert per status
  muncul di System Health Report harian dan di `market-status.sh`, sebagai bahan kriteria "jumlah alert pada
  hari normal terukur".
- Query baseline volume (8 minggu candle 5m, sebagian di chunk terkompresi) butuh sekitar 23 ms.

Belum dikerjakan di Fase 1: exchange pembanding + CoinGecko (sekarang terjangkau dari jaringan ini), dan uji
stabilitas 72 jam. Hitungan 72 jam di laptop ini dimulai dari deploy terakhir slice 2b.

## Kalibrasi pertama alert #3 (2026-12-09)

Malam pertama shadow mode (21:19 s.d. 02:45 WIB, sekitar 5,5 jam) menghasilkan 87 kandidat dan **16 pesan
Telegram**, 14 di antaranya anomali volume. Itu terlalu banyak untuk "hari normal". Penyebab: volume kripto
berekor tebal, jadi robust z pada volume mentah memberi z ≥ 6 ("HIGH") pada candle 5m yang hanya 5× median.
Replay 30 hari candle 5m/15m/1h dari database (logika detektor dan gate yang sama, di memori):

| Aturan volume | Pesan volume per hari (5 pasangan) |
|---|---|
| Lama: z volume mentah, HIGH z ≥ 6, konfirmasi harga ≥ 2σ | 43,5 |
| Baru: z log volume, HIGH z ≥ 7, minimal 3× median, konfirmasi harga ≥ 3σ | 1,3 |

Pesan harga (#2) pada replay yang sama: sekitar 7 per hari, turun menjadi sekitar 3,2 setelah alert pasangan yang
bergerak pada candle yang sama digabung menjadi satu pesan. Jadi total sekitar 4–5 pesan pasar per hari dalam
shadow mode. Baris `alerts` lama tetap disimpan; alert baru membawa `metrics.detector_version = 2`.

## Slice 2c (selesai 2026-12-09): exchange pembanding dan CoinGecko

- OKX dipilih sebagai exchange pembanding (likuid, pasangan USDT sama, API publik tanpa key). Klien HTTP tipis,
  bukan CCXT, sama seperti konektor lain.
- CoinGecko keyless, satu request tiap 5 menit untuk 5 aset + USDT (sekitar 8.600 request per bulan).
- Pengukuran sebelum memilih ambang (empat putaran, 2026-12-09 02:00 WIB): OKX berbeda 0–2 bps dari Binance,
  CoinGecko 1–16 bps dengan umur data 18–100 detik. Ambang minimum 50 bps (OKX) dan 100 bps (CoinGecko).
- Jam pertama setelah deploy: 0 divergensi; OKX maksimal 2,5 bps, CoinGecko maksimal 11 bps.
- Temuan: OKX menolak User-Agent bawaan `urllib` Python dengan 403; `httpx` (dipakai service) diterima.

Dengan ini semua pekerjaan konstruksi Fase 1 selesai. Yang tersisa adalah uji stabilitas 72 jam, dihitung dari
deploy slice 2c (2026-12-09 03:22 WIB), dan kalibrasi lanjutan dari data shadow mode.

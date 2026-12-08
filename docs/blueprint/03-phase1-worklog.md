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

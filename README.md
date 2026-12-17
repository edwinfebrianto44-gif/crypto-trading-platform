# Crypto Market Intelligence & Risk Monitoring

Layanan latar belakang 24/7 yang memantau pasar kripto dan berita, lalu mengirim laporan berbasis data ke
Telegram. Arahnya: asisten pribadi lewat Telegram untuk catatan portofolio dan manajemen risiko. **Sistem ini
informational: tidak pernah mengeksekusi transaksi dan tidak menyimpan API key exchange.**

Status per 17 Des 2026: M0 (backup, deploy), M1 (perintah Telegram `/status`, `/help`), M2 (ledger portofolio:
`/beli`, `/jual`, `/riwayat`, dan lainnya), dan inti M3 (nilai pasar: `/portfolio`, `/profit`, `/detail`)
selesai; deploy ke laptop 12 Des berhasil. Aturan sinyal BELI/JUAL v1 hanya berjalan sebagai paper trading karena
gagal uji, jadi tidak dikirim. Uji paper trading 30 hari dengan uang virtual di-commit 14 Des; T0 Sabtu 19 Des 2026
07:00 WIB. M4–M11 dan tahap observasi S6/S7 di-commit dan di-push 17 Des 2026 (`611a432`), tetapi belum di-deploy
ke laptop. Selama uji paper trading hanya S6 (berita dan Fear & Greed) dan S7 (risiko) yang aktif; fitur lain mati
lewat saklar di `.env` ([`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md#saklar-fitur)). Status lengkap, mesin yang
dipakai, dan cara melanjutkan: [`docs/HANDOFF.md`](docs/HANDOFF.md).

Rencana upgrade: [`docs/upgrade/IMPLEMENTATION_PLAN.md`](docs/upgrade/IMPLEMENTATION_PLAN.md). Rencana awal:
[`docs/blueprint/01-implementation-blueprint.md`](docs/blueprint/01-implementation-blueprint.md).

## Komponen

| Service | Fungsi saat ini |
|---|---|
| `timescaledb` | PostgreSQL 16 + TimescaleDB |
| `redis` | Redis Streams (event bus), state circuit breaker dan rate limiter bersama |
| `backup-premigrate` | Job sekali jalan: dump penting sebelum setiap migrasi. Bila gagal, migrasi tidak jalan |
| `migrate` | Job sekali jalan: migrasi database + seed watchlist |
| `backup` | Backup penting harian, backup penuh mingguan, salinan terenkripsi mingguan, uji restore bulanan |
| `ingestor` | Candle Binance 7 timeframe (backfill, WebSocket live, perbaikan gap otomatis); order book Binance (sampel 30 detik, snapshot dalam 5 menit); candle IDR dari Indodax (polling tiap menit); cek silang harga dengan OKX (30 detik) dan CoinGecko (5 menit). Discovery universe harian dan reload watchlist (M8) hanya dengan `UNIVERSE_ENABLED=true` |
| `analysis` | Alert #2 pergerakan harga signifikan dan #3 anomali volume, dengan konfirmasi multi-timeframe, cooldown, dan shadow mode. Mencatat sinyal BELI/JUAL v1 untuk paper trading (tidak dikirim). Mesin TA (M5), outcome riset (M6), agen risiko (M7), dan scanner peluang (M8) masing-masing punya saklar dan mati selama uji paper trading |
| `notifier` | Satu-satunya pengirim pesan Telegram: antrean notifikasi, alert service, sumber data, database, dan backup, laporan kesehatan harian 07:00 WIB, salinan backup mingguan. Notification Orchestrator (M4) dan laporan portofolio 07:10 hanya dengan `NOTIFY_ORCHESTRATOR_ENABLED=true` |
| `bot` | Satu-satunya penerima pesan Telegram: `/status`, `/help`, perintah portofolio (catat beli/jual, nilai pasar, P/L, `/detail` dengan risiko), `/paper`, `/contoh`, dan `/watchlist` (bekerja dengan `UNIVERSE_ENABLED=true`; selama mati dijawab "belum aktif") dari chat pribadi |
| `news` | Runner berita (S6, `INTEL_ENABLED`): feed RSS, GDELT, siaran pers Bank Indonesia, dan Fear & Greed disimpan untuk laporan harian paper trading; tidak mengirim pesan. Bluesky dan label Gemini punya saklar sendiri dan mati. Ringkasan berita lama tiap 15 menit mati (`NEWS_DIGEST_ENABLED`) |
| `paper` | Uji paper trading 30 hari dengan uang virtual Rp500.000: keputusan tiap 4 jam, benchmark, laporan harian dan mingguan, pemeriksaan ulang otomatis, observasi risiko harian 06:45 WIB (S7) |

Bagian M4–M11 dan S6/S7 di tabel ini di-commit dan di-push 17 Des 2026 (`611a432`), tetapi belum di-deploy ke
laptop. Di laptop bagian itu baru berjalan setelah deploy S6/S7: sebaiknya sebelum T0 (paling lambat Jum 18 Des),
bila tidak Rabu 23 Des 2026 sekitar 13:00 WIB ([`docs/HANDOFF.md` §7.1](docs/HANDOFF.md#71-keputusan-yang-menunggu-anda)).

## Menjalankan (localhost dengan Docker di WSL2, atau VPS Linux)

```bash
python infrastructure/scripts/init_env.py   # sekali: membuat .env dengan password acak
docker compose up -d --build
bash infrastructure/scripts/status.sh       # status container, migrasi, watchlist, event terakhir
bash infrastructure/scripts/market-status.sh # candle, lubang, order book, alert 24 jam, heartbeat sumber
```

Docker Engine dipasang dengan `sudo bash infrastructure/scripts/install-docker-ubuntu.sh`. Satu token bot
Telegram hanya untuk satu stack yang berjalan ([`docs/HANDOFF.md` §3](docs/HANDOFF.md#3-mesin-dan-bot)).
Detail deployment: [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md).

## Perintah operasional

Semua perintah dijalankan sebagai `docker compose run --rm --no-deps <service> python -m app.cli <perintah>`.
Daftar lengkap ada di docstring `backend/app/cli.py`. Perintah baru M4–M11 dan S6/S7 (`611a432`, belum di-deploy ke laptop):

| Perintah | Isi | Dokumen |
|---|---|---|
| `news-poll-once [--source KODE]` | Mengambil sumber berita sekarang dan menyimpan item baru | [`ARCHITECTURE.md`](docs/ARCHITECTURE.md#berita-s6-m9-service-news) |
| `news-label-export`, `news-label-score` | Sampel judul berita untuk Anda beri label, lalu akurasi aturan dampak dari CSV yang sudah diisi (Q4). CSV lewat stdout dan stdin, jadi jalankan dengan `-T`. `paper-report --labels` memakai skor yang sama untuk Q4 di laporan akhir | [`OPERATIONS.md` §8](docs/paper-trading/OPERATIONS.md#8-label-berita-untuk-q4) |
| `fng-backfill` | Histori Fear & Greed sejak 2018 | [`OPERATIONS.md` §6](docs/paper-trading/OPERATIONS.md#6-deploy-s6s7-sebelum-hari-ke-7) |
| `llm-usage` | Panggilan Gemini per hari dan sisa anggaran | [`ARCHITECTURE.md`](docs/ARCHITECTURE.md#gemini-m9-m11) |
| `paper-observe --kind risk\|alert_quality [--date]` | Observasi S7 satu tanggal WIB, disimpan sekali | [`OPERATIONS.md` §7](docs/paper-trading/OPERATIONS.md#7-berita-sentimen-dan-risiko-di-laporan-harian) |
| `notify-replay`, `notify-samples` | Replay alert dan notifikasi lewat orchestrator; teks contoh shadow | [`ARCHITECTURE.md`](docs/ARCHITECTURE.md#notification-orchestrator-m4-service-notifier) |
| `ta-scan`, `ta-bench` | Baris mesin TA dari candle tersimpan; waktu hitung satu putaran | [`SIGNALS.md`](docs/SIGNALS.md#mesin-ta-m5-shadow) |
| `research backfill\|event-study\|walk-forward\|report\|repro-phase2\|outcomes\|weekly` | Validasi M6 | [`SIGNALS.md`](docs/SIGNALS.md#riset-dan-validasi-m6) |
| `risk-evaluate`, `risk-replay`, `risk-precision` | Penilaian risiko posisi sekarang (tanpa menyimpan), replay per jam, presisi 4 jam | [`PORTFOLIO.md`](docs/PORTFOLIO.md#risiko-posisi-m7) |
| `universe-discover [--apply]`, `opportunity-replay` | Satu discovery universe (tanpa `--apply` tidak menyimpan); baris TA lewat scanner peluang | [`ARCHITECTURE.md`](docs/ARCHITECTURE.md#universe-dan-peluang-m8) |

## Pengujian

```bash
# Unit test (tanpa Docker), dari folder backend/
python -m pytest

# Unit + integration test dengan TimescaleDB dan Redis sementara
docker compose -f compose.test.yaml run --rm --build tests
docker compose -f compose.test.yaml down -v

# Uji pemulihan terhadap stack yang sedang berjalan (graceful stop, crash, restart Redis)
sudo bash infrastructure/scripts/recovery-smoke.sh
```

Detail: [`docs/TESTING.md`](docs/TESTING.md). Pemeriksaan lengkap sebelum commit:
[`docs/HANDOFF.md` §5](docs/HANDOFF.md#5-pemeriksaan-sebelum-commit).

## Dokumentasi

- [Handoff: status dan cara melanjutkan](docs/HANDOFF.md)
- [Arsitektur](docs/ARCHITECTURE.md)
- [Database](docs/DATABASE.md)
- [Deployment](docs/DEPLOYMENT.md)
- [Backup](docs/BACKUP.md)
- [Bot Telegram](docs/BOT.md)
- [Portofolio lewat Telegram](docs/PORTFOLIO.md)
- [Paper trading 30 hari](docs/paper-trading/BLUEPRINT.md) dan [cara menjalankannya](docs/paper-trading/OPERATIONS.md)
- [Sinyal BELI/JUAL dan paper trading](docs/SIGNALS.md)
- [Testing](docs/TESTING.md)
- [Rencana upgrade](docs/upgrade/IMPLEMENTATION_PLAN.md), [catatan kerja](docs/upgrade/PHASE5_WORKLOG.md), dan
  [laporan validasi](docs/upgrade/VALIDATION_REPORT.md)
- [Assessment kode lama](docs/blueprint/00-architecture-assessment.md)

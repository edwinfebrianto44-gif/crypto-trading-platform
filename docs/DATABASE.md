# Database

PostgreSQL 16 + TimescaleDB 2.32.2 (`timescale/timescaledb:2.32.2-pg16`). Semua waktu disimpan sebagai
`timestamptz` (UTC). Skema lengkap yang direncanakan ada di blueprint §9.2; tabel di bawah adalah yang sudah dibuat.
Migrasi `0013`–`0019` (M4–M11 dan observasi S6/S7, 15–16 Des 2026) di-commit dan di-push 17 Des 2026
(`611a432`); belum di-deploy ke laptop.

## Role

| Role | Hak | Dipakai oleh |
|---|---|---|
| `postgres` (superuser) | semua | hanya inisialisasi container |
| `crypto_intel_owner` | pemilik database dan skema `public`; DDL | `migrate` (Alembic, seed) |
| `crypto_intel_app` | `SELECT/INSERT/UPDATE/DELETE` pada tabel; tidak bisa DDL. Pada tabel paper trading yang hanya tambah dan `paper_observations`: hanya `SELECT/INSERT` | `ingestor`, `analysis`, `notifier`, `news`, `bot`, `paper` |

Role dibuat oleh `infrastructure/db/init/10-roles.sh` saat volume data masih kosong. Hak default
(`ALTER DEFAULT PRIVILEGES`) membuat tabel baru dari migrasi otomatis bisa diakses role app.

## Tabel (migrasi `0001_foundation`)

```mermaid
erDiagram
  assets ||--o{ markets : "dikutip di"
  assets ||--o| watchlist : "dipantau"
  assets {
    bigint id PK
    text symbol UK "huruf besar"
    text name
    text coingecko_id
    bool is_active
  }
  markets {
    bigint id PK
    bigint asset_id FK
    text exchange
    text exchange_symbol "unik per exchange"
    text base
    text quote
    bool is_primary "maks satu per aset"
    bool is_active
  }
  watchlist {
    bigint id PK
    bigint asset_id FK "unik"
    jsonb settings
    bool is_active
  }
  job_runs {
    uuid id PK
    text service
    text job
    text status "running/succeeded/failed"
    jsonb details
  }
  system_events {
    timestamptz ts "hypertable, chunk 7 hari"
    uuid event_id "unik bersama ts"
    text service
    text level
    text event
    jsonb details
  }
```

| Tabel | Jenis | Retensi |
|---|---|---|
| `assets`, `markets`, `watchlist` | biasa | permanen |
| `job_runs` | biasa | permanen |
| `system_events` | hypertable (chunk 7 hari) | 90 hari (`add_retention_policy`) |
| `notifications` (migrasi `0002`) | biasa; `outbox_event_id` unik untuk idempotensi | permanen (riwayat notifikasi) |
| `candles` (migrasi `0003`, `0005`) | hypertable (chunk 30 hari), kompresi setelah 30 hari, segment per `market_id, timeframe` | permanen untuk sekarang; retensi per timeframe di Fase 6 |
| `orderbook_snapshots` (migrasi `0004`) | hypertable (chunk 7 hari), kompresi setelah 7 hari, segment per `market_id, source` | 90 hari (`add_retention_policy`) |
| `price_checks` (migrasi `0007`) | hypertable (chunk 7 hari), kompresi setelah 7 hari, segment per `market_id, source` | 90 hari |
| `alerts` (migrasi `0006`) | biasa; unik per `(kind, market_id, timeframe, candle_open_time)` | permanen (bahan kalibrasi dan analisis false positive) |
| `ta_signals` (migrasi `0008`) | hypertable (chunk 30 hari), kompresi setelah 30 hari, segment per `market_id, timeframe, name, detector_version` | 365 hari |
| `paper_trades` (migrasi `0008`) | biasa; maksimal satu posisi terbuka per market dan versi aturan | permanen |
| `signal_stats` (migrasi `0008`) | biasa; satu baris per uji, dikelompokkan dengan `run_id` | permanen |
| `telegram_updates` (migrasi `0009`) | biasa; kunci `update_id` dari Telegram | 90 hari, dihapus oleh service `bot` |
| `bot_state` (migrasi `0009`) | biasa; kunci-nilai (offset `getUpdates`) | permanen |
| `portfolios` (migrasi `0010`) | biasa; `utama` dan `simulasi` dibuat oleh migrasi | permanen |
| `portfolio_transactions` (migrasi `0010`) | biasa; ledger append-only, `seq` = ID transaksi, `idempotency_key` unik | permanen |
| `portfolio_positions` (migrasi `0010`) | biasa; cache posisi per (portofolio, aset), dihitung ulang dari ledger | permanen |
| `portfolio_notes` (migrasi `0010`) | biasa; catatan `/catat` dan riwayat `/lengkapi` | permanen |
| `pending_actions` (migrasi `0010`) | biasa; tombol dan pertanyaan dengan masa berlaku; maksimal satu pertanyaan aktif | permanen (yang lewat masa berlaku ditandai `expired`) |
| `fx_rates` (migrasi `0011`) | biasa; kurs USDT/IDR yang diambil untuk valuasi | permanen |
| `portfolio_price_history` (migrasi `0011`) | biasa; harga yang benar-benar dipakai valuasi, dengan umur | permanen |
| `portfolio_snapshots` (migrasi `0011`) | biasa; ringkasan nilai portofolio tiap `/portfolio`, `/profit`, `/detail`, dan satu baris `daily` per hari dari laporan C (saat orchestrator menyala) | permanen |
| `paper_runs` (migrasi `0012`) | biasa; satu uji paper trading: T0, akhir, aset, konfigurasi dan hash konfigurasi serta kode; paling banyak satu run forward aktif | permanen |
| `paper_accounts` (migrasi `0012`) | biasa; akun `utama` dan benchmark (`bh_ew5`, `bh_btc` … `bh_xrp`, `kas`), kas awal per kantong | permanen |
| `paper_decisions` (migrasi `0012`) | biasa, hanya tambah; satu keputusan per akun, aset, dan jam 4h (termasuk `hold` dan `skip`), dengan fitur, alasan, `data_cutoff`, hash input dan kode | permanen |
| `paper_fills` (migrasi `0012`) | biasa, hanya tambah; fill simulasi: harga USDT, USDT/IDR, harga rupiah, kuantitas, fee, pajak, slippage, kas sebelum dan sesudah | permanen |
| `paper_equity` (migrasi `0012`) | biasa, hanya tambah; nilai pasar dan nilai likuidasi tiap akun per jam | permanen |
| `paper_events` (migrasi `0012`) | biasa, hanya tambah; jejak audit run: dibekukan, mulai, perubahan kode, insiden, pemeriksaan harian, ditutup | permanen |
| `paper_universe_sources` (migrasi `0012`) | biasa, hanya tambah; respons mentah pemilihan aset beserta SHA-256 | permanen |
| `news_sources` (migrasi `0013`) | biasa; satu baris per sumber di `config/feeds.yaml`, diperbarui saat `news` start; status pengambilan terakhir, ETag, jumlah gagal beruntun | permanen |
| `news_items` (migrasi `0013`, `0019`) | biasa; URL kanonik unik; kategori, aset, exchange, sentimen, dampak, relevansi, verifikasi, cluster, reaksi harga, prioritas, tautan ke `notifications`; label Gemini sejak `0019` | 180 hari, dihapus runner berita |
| `community_metrics` (migrasi `0013`, `0019`) | hypertable (chunk 7 hari), kompresi setelah 7 hari, segment per `asset_symbol, source`; mention Bluesky per 15 menit, baseline, z; divergensi sejak `0019` | 180 hari (`add_retention_policy`) |
| `fear_greed_daily` (migrasi `0013`) | biasa; satu baris per hari UTC, nilai 0–100 | permanen (histori sejak 2018 untuk skenario S7) |
| `paper_observations` (migrasi `0013`) | biasa, hanya tambah; observasi S6/S7 per run, jenis (`risk`, `news`, `sentiment`, `alert_quality`), dan waktu `as_of` (unik bersama) | permanen |
| `signal_outcomes` (migrasi `0015`) | hypertable (chunk 30 hari), kompresi setelah 30 hari, segment per `market_id, timeframe, name, detector_version`; hasil live sinyal TA per horizon dan model biaya | 365 hari |
| `portfolio_alerts` (migrasi `0017`) | biasa; `dedupe_key` unik; level risiko dan level sebelumnya, 10 jawaban, skenario, harga referensi, status (`recorded`, `notified`, `suppressed`), presisi 4 jam | permanen |
| `opportunities` (migrasi `0018`) | biasa; unik per sinyal (market, timeframe, candle, pola, versi detektor); zona pantau, invalidasi, batas kejar, biaya, grade A–D, masa berlaku, status | permanen |
| `universe_snapshots` (migrasi `0018`) | biasa; kunci (tanggal, venue, aset); peringkat volume, spread, umur listing, filter yang gagal, masuk atau tidak | permanen |
| `llm_calls` (migrasi `0019`) | hypertable (chunk 7 hari), tanpa kompresi; satu baris per panggilan Gemini: tujuan, model, jumlah item, token, status, latensi, error ≤ 300 karakter | 90 hari (`add_retention_policy`) |

Kolom baru pada tabel lama. Semuanya boleh NULL atau punya default, jadi kode lama tetap jalan:

| Tabel | Migrasi | Perubahan |
|---|---|---|
| `notifications` | `0014` | 17 kolom orchestrator: prioritas, kategori, kunci dedupe dan grup, rentang candle, level, template, data, tombol, tanpa suara, kedaluwarsa, tunda sampai, digabung ke, alasan ditahan. Status bertambah `queued`, `suppressed`, dan `aggregated`. Baris lama diisi kategori dan prioritas menurut jenisnya, dan `dedupe_key = 'event:' \|\| outbox_event_id` |
| `candles` | `0015` | `source` boleh `bulk`: candle data.binance.vision dari `research backfill --store` |
| `paper_trades` | `0016`, `0018` | `notional_idr`, `portfolio_transaction_id`, `opportunity_id` (FK ke `opportunities` sejak `0018`), `invalidation_price`, `shortfall_bps` |
| `signal_stats` | `0016` | `fold` (nomor fold walk-forward) |
| `watchlist` | `0018` | `source` (`seed`, `user`, `holding`, `universe`; baris lama menjadi `seed`), `pinned`, `removed_at` |
| `news_items` | `0019` | `llm_sentiment`, `llm_assets`, `llm_call_id` |
| `community_metrics` | `0019` | `divergence`, `price_move_atr` |

Tabel biasa yang baru masuk dump penting harian tanpa perubahan apa pun; hypertable baru (`community_metrics`,
`signal_outcomes`, `llm_calls`) hanya ada di dump penuh mingguan ([`BACKUP.md`](BACKUP.md#apa-yang-disimpan)).
`news_items` diperkirakan bertambah sekitar 1.700 item per hari, jadi ukuran dump harian perlu dicek seminggu setelah
S6 berjalan.

`candles`: kunci `(market_id, timeframe, open_time)`, harga dan volume `double precision`, kolom `source`
(`rest`, `ws`, atau `bulk`). Constraint database menolak OHLC yang tidak konsisten dan volume negatif, sebagai lapisan
kedua setelah validasi di aplikasi. `close_time` lebih awal dari akhir periode berarti trading dihentikan
di tengah periode (contoh: Binance 2018-02-08). `bulk` ditulis hanya oleh `research backfill --store`, dengan
`ON CONFLICT DO NOTHING`, dan ditolak selama run paper trading berstatus `frozen` atau `running`.

Migrasi `0005` membuat `quote_volume`, `trades`, `taker_buy_base`, dan `taker_buy_quote` boleh NULL untuk
exchange yang tidak melaporkannya (Indodax). Nilainya tidak pernah diperkirakan.

`orderbook_snapshots`: kunci `(market_id, source, ts)`. `source = 'ws'` adalah sampel 20 level dari stream
(tiap 30 detik); `source = 'rest'` adalah snapshot dalam (tiap 5 menit, 1.000 atau 5.000 level). Kolom: bid/ask
terbaik dan jumlahnya, `mid`, `spread_bps`, jumlah level, notional semua level per sisi, jangkauan snapshot dari
mid (`*_reach_pct`), dan depth dalam ±1% / ±2% (`*_depth_1pct`, `*_depth_2pct`, dalam mata uang quote). Depth
bernilai NULL bila snapshot tidak mencapai tepi pita.

`price_checks`: kunci `(market_id, source, ts)`, `source` = `okx` atau `coingecko`. `reference_price` adalah mid
Binance, `price` harga sumber pembanding (CoinGecko sudah dikonversi ke USDT), `deviation_bps`, `threshold_bps`,
dan `divergent`.

`alerts`: setiap kandidat alert pasar beserta keputusan gate. Bila cek silang menurunkan severity, kolom
`severity` berisi nilai akhir dan `confirmation.cross_check.downgraded_from` nilai awalnya. `status`: `PENDING` (menunggu candle konfirmasi),
`SENT` (masuk antrean Telegram), `SHADOW` (lolos gate, tidak dikirim karena shadow mode), `SUPPRESSED`
(`suppression_reason`: tidak terkonfirmasi, cooldown, budget per jam, candle konfirmasi tidak datang, gerakan yang
sama sudah dikirim di timeframe lebih rendah). `metrics` (JSONB) menyimpan bukti: z-score, volatilitas, baseline,
jumlah sampel, harga, dan `detector_version`. `confirmation` menyimpan cara konfirmasi dan `gate_version`.
`notification_event_id` dan `published_at` membuat pengiriman ke outbox idempoten.

`notifications`: status `pending` → `sent` / `failed` / `expired`, jumlah percobaan, `telegram_message_id`,
teks yang dikirim, dan error terakhir. Dengan orchestrator (M4) ada status `queued` (ditahan sampai
`deliver_after`), `suppressed` (tidak dikirim; alasannya di `suppressed_reason`, misalnya `shadow` atau
`orchestrator_disabled`), dan `aggregated` (digabung ke pesan lain, `aggregated_into`). Balasan perintah punya
`priority` NULL; semua jenis lain punya prioritas P0–P3.

`ta_signals`, `paper_trades`, dan `signal_stats` menyimpan aturan sinyal BELI/JUAL, posisi virtualnya, dan
hasil uji historisnya ([`SIGNALS.md`](SIGNALS.md)).

- `ta_signals`: kunci `(market_id, timeframe, open_time, name, detector_version)`. `direction` bernilai
  `bullish`/`bearish`/`neutral` (BELI/JUAL/HOLD). `context` memuat semua input dan syarat keputusan.
- Mesin TA M5 menulis ke tabel yang sama dengan nama `pattern.<id>` dan `regime.<state>` (detektor `ta20`).
  `context` berisi 9 cek konteks, level, indikator, dan status warm-up.
- `signal_outcomes` menyimpan hasil live sinyal `ta20` dengan kunci yang sama ditambah horizon dan model biaya.
- Return, MAE, dan MFE disimpan sebagai pecahan: 0,01 berarti 1%.

## Seed watchlist

`python -m app.cli seed-watchlist` membaca `config/watchlist.yaml`:

- menambah aset/market baru dan memperbarui metadata (nama, CoinGecko ID, market utama);
- tidak pernah menghapus baris dan tidak mengubah `is_active`, sehingga aset yang dimatikan saat runtime tetap mati;
- baris baru mendapat `source = 'seed'` (kolom sejak migrasi `0018`);
- setiap eksekusi dicatat di `job_runs`.

Watchlist saat ini: 5 aset, masing-masing dengan market utama Binance (`<ASET>USDT`) dan market IDR Indodax
(`<ASET>IDR`). `ingestor` dan `analysis` membaca daftar market saat start, jadi setelah mengubah watchlist
jalankan `docker compose run --rm migrate` lalu `docker compose restart ingestor analysis`. Dengan
`UNIVERSE_ENABLED=true` (mati selama uji paper trading) keduanya memuat ulang daftar market paling lambat 60 detik
setelah watchlist berubah, baik oleh discovery universe maupun `/watchlist`.

## Migrasi

Migrasi ditulis manual (`backend/alembic/versions/`) karena objek TimescaleDB tidak terdeteksi autogenerate.
Test integrasi `test_models_match_migrated_columns` memastikan model SQLAlchemy dan migrasi tidak menyimpang.

Head sekarang `0019_intel`: `0013_intel_shadow`, `0014_orchestrator`, `0015_ta_patterns`, `0016_research`,
`0017_risk`, `0018_opportunities`, `0019_intel`. Setiap `downgrade` diuji pada database berisi, termasuk chunk
hypertable yang sudah dikompresi. `downgrade` `0018` mengosongkan `paper_trades.opportunity_id`, dan `downgrade`
`0015` mengubah candle `bulk` menjadi `rest`.

Nama CHECK di migrasi `0001`–`0013` tersimpan dengan prefix ganda karena konvensi nama metadata (contoh
`ck_news_items_ck_news_items_sentiment_valid`). Migrasi `0014` ke atas memakai `op.f()` sehingga nama tersimpan
persis seperti yang ditulis, dan dua CHECK yang dibuat ulang (`ck_notifications_status_valid`,
`ck_candles_source_valid`) mendapat nama model. Migrasi baru sebaiknya memakai `op.f("ck_<tabel>_<nama>")`.

```bash
docker compose run --rm migrate                      # upgrade + seed
docker compose run --rm migrate python -m alembic current
```

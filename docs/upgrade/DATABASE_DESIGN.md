# Rancangan Database (Phase 4)

Tanggal: 9 Desember 2026 · Basis: migrasi `0001`–`0007` · Status: disetujui pengguna 9 Des 2026 ("setuju semua")

## 1. Prinsip

- **Portofolio = tabel PostgreSQL biasa.** Bukan hypertable, tanpa retensi, tanpa kompresi, masuk backup
  harian.
- **Ledger append-only.** Transaksi tidak pernah dihapus. Koreksi = void + transaksi pengganti. Satu-satunya
  `UPDATE` yang diizinkan adalah mengisi kolom yang masih kosong (`/lengkapi`), dan setiap pengisian
  dicatat di `portfolio_notes` (jenis `revision`) dengan nilai lama dan baru.
- **Posisi adalah cache.** `portfolio_positions` selalu bisa dibangun ulang dari ledger, di dalam transaksi
  database yang sama dengan perubahan ledger. Job harian membangun ulang semua posisi dan membandingkannya.
- **Angka uang presisi.** IDR `NUMERIC(24,2)`, harga `NUMERIC(30,10)` (koin murah butuh desimal), kuantitas
  `NUMERIC(38,18)`. Di Python memakai `Decimal`. Float hanya untuk indikator dan statistik.
- **Waktu UTC** (`timestamptz`), tampil WIB.
- **Migrasi Alembic manual** seperti sekarang (objek TimescaleDB tidak di-autogenerate). Tabel baru
  ditambahkan ke `APP_TABLES` di `tests/integration/conftest.py`.
- **Tidak menyimpan teks yang tidak perlu.** Prompt LLM tidak disimpan; teks berita hanya judul dan
  ringkasan pendek.

Tabel yang sudah ada dan tetap dipakai: `assets`, `markets`, `watchlist`, `candles`, `orderbook_snapshots`,
`price_checks`, `alerts`, `notifications`, `system_events`, `job_runs`.

## 2. Tabel portofolio wajib

### `portfolios`

| Kolom | Tipe | Catatan |
|---|---|---|
| `id` | uuid PK | |
| `code` | text unik | `utama` (transaksi nyata) dan `simulasi` (latihan), di-seed oleh migrasi |
| `kind` | text | CHECK `real` / `simulation` |
| `owner_telegram_user_id` | bigint | `248936256` |
| `base_currency` | text | selalu `IDR` |
| `default_exchange` | text | `ajaib` |
| `created_at`, `archived_at` | timestamptz | |

Dua portofolio terpisah memastikan posisi simulasi tidak pernah tercampur dengan posisi nyata. Arti label
"Status: SIMULASI" di contoh prompt sudah diputuskan pengguna pada 9 Des 2026
([`TELEGRAM_COMMAND_DESIGN.md` §11](TELEGRAM_COMMAND_DESIGN.md#11-keputusan-yang-dibutuhkan)): balasan
menulis "Status: NYATA (dieksekusi manual di Ajaib)" untuk `utama` dan "Status: SIMULASI" untuk `simulasi`.

### `portfolio_transactions`

| Kolom | Tipe | Catatan |
|---|---|---|
| `id` | uuid PK | |
| `seq` | bigint identity, unik | ID yang dilihat pengguna (`#12`) |
| `portfolio_id` | uuid FK | |
| `asset_symbol` | text | huruf besar, CHECK seperti `assets.symbol` |
| `side` | text | CHECK `buy` / `sell` |
| `status` | text | CHECK `complete` / `incomplete` / `voided` |
| `cash_idr` | numeric(24,2) null | **beli**: total uang keluar dari saldo (modal, sudah termasuk fee); **jual**: total uang masuk ke saldo (setelah fee dan pajak) |
| `quantity` | numeric(38,18) null | jumlah aset diterima (beli) atau dilepas (jual) |
| `quantity_source` | text null | CHECK `user` / `estimated_from_price`; perkiraan tidak membuat transaksi lengkap |
| `sell_fraction` | numeric(9,8) null | jual persen bila kuantitas tidak diketahui (`0.5` = 50%, `1` = semua) |
| `price_idr` | numeric(30,10) null | harga eksekusi per unit, dari rincian order |
| `fee_idr`, `tax_idr` | numeric(24,2) null | rincian bila diketahui; null = belum diketahui |
| `exchange` | text | default `ajaib` |
| `executed_at` | timestamptz | default waktu pesan; bisa diisi `waktu=` |
| `recorded_at`, `updated_at` | timestamptz | |
| `source` | text | CHECK `telegram` / `cli` |
| `parse_method` | text | CHECK `command` / `pattern` / `llm` |
| `source_update_id` | bigint null | `telegram_updates.update_id` |
| `source_text` | text null | teks asli, maksimal 500 karakter |
| `idempotency_key` | text unik | `tg:<chat_id>:<message_id>` atau `pa:<pending_action_id>` (rancangan awal `tg:<update_id>`; lihat §10) |
| `notes` | text null | |
| `replaces_id` | uuid null FK | transaksi yang digantikan |
| `voided_at`, `void_reason` | timestamptz, text null | |

CHECK tambahan: `status = 'voided'` ⇔ `voided_at IS NOT NULL`; `quantity > 0`, `price_idr > 0`;
`cash_idr, fee_idr, tax_idr >= 0`; `0 < sell_fraction <= 1`; `sell_fraction` hanya untuk `sell`.
Indeks: (`portfolio_id`, `asset_symbol`, `executed_at`, `seq`).

Kelengkapan (dihitung, tidak disimpan terpisah):

| Jenis | Lengkap bila | Bila belum lengkap |
|---|---|---|
| Beli | `cash_idr` dan `quantity` dari pengguna (`quantity_source = 'user'`) ada | modal diketahui → modal tercatat; kuantitas "menunggu input"; harga rata-rata "belum lengkap" |
| Jual | `cash_idr` dan (`quantity` atau `sell_fraction`) ada | P/L terealisasi "belum bisa dihitung" |

### `portfolio_positions`

Satu baris per (`portfolio_id`, `asset_symbol`), dibangun ulang dari ledger.

| Kolom | Tipe | Catatan |
|---|---|---|
| `quantity` | numeric(38,18) null | null bila ada pembelian tanpa kuantitas |
| `cost_basis_idr` | numeric(24,2) null | modal terbuka; null bila ada pembelian tanpa modal |
| `avg_cost_idr` | numeric(30,10) null | `cost_basis / quantity` |
| `realized_pnl_idr` | numeric(24,2) null | kumulatif |
| `total_bought_idr`, `total_sold_idr` | numeric(24,2) | jumlah kas yang diketahui |
| `fees_known_idr`, `taxes_known_idr` | numeric(24,2) | hanya dari transaksi yang mencantumkan |
| `transactions`, `incomplete_transactions` | int | |
| `status` | text | CHECK `open` / `closed` |
| `is_complete` | boolean | |
| `ledger_seq` | bigint | `seq` terakhir yang dihitung (cek konsistensi) |
| `opened_at`, `last_transaction_at`, `updated_at` | timestamptz | |

### `portfolio_snapshots`

`id`, `portfolio_id`, `taken_at`, `kind` (CHECK `hourly` / `daily` / `transaction` / `on_demand`),
`primary_ref`, `cost_basis_idr`, `market_value_idr`, `market_value_alt_idr`, `unrealized_pnl_idr`,
`unrealized_pnl_pct`, `realized_pnl_idr`, `est_exit_costs_idr` (berbasis asumsi, berlabel), `is_complete`,
`usdt_idr`, `usd_idr_jisdor`, `positions` (jsonb rincian per aset), `assumptions` (jsonb: fee, slippage,
pajak yang dipakai). Unik (`portfolio_id`, `taken_at`, `kind`).

### `portfolio_price_history`

Harga yang benar-benar dipakai valuasi, supaya laporan bisa diulang: `id`, `captured_at`, `observed_at`
(waktu di sumber), `asset_symbol`, `ref` (CHECK `IDX` / `BIDR` / `BUSD`), `price_idr`, `bid_idr`, `ask_idr`,
`native_price`, `native_quote`, `usdt_idr`, `age_s`, `stale`. Indeks (`asset_symbol`, `captured_at` desc).

### `portfolio_alerts`

Riwayat perubahan risiko per posisi: `id`, `portfolio_id`, `asset_symbol`, `created_at`, `kind` (CHECK
`risk_level` / `scenario_level` / `data_gap` / `news_impact`), `level` (CHECK `NORMAL` / `WATCH` /
`ELEVATED` / `HIGH` / `CRITICAL` / `INSUFFICIENT`), `previous_level`, `rules_version`, `checklist` (jsonb:
jawaban 10 pertanyaan + bukti), `scenarios` (jsonb), `price_refs` (jsonb), `dedupe_key`, `notification_id`,
`status` (CHECK `recorded` / `notified` / `suppressed`).

### `portfolio_notes`

`id`, `portfolio_id`, `asset_symbol` null, `transaction_id` null, `kind` (CHECK `user` / `decision` /
`revision` / `system`), `text` (≤ 2.000 karakter), `data` (jsonb), `created_at`, `source_update_id`.
Jenis `decision` mencatat keputusan pengguna saat risiko tinggi (misalnya "tetap hold karena ..."), supaya
laporan bisa menunjukkan posisi yang ditahan tanpa alasan (*no blind holding*).

## 3. Tabel pendukung Telegram

| Tabel | Kolom utama | Catatan |
|---|---|---|
| `telegram_updates` | `update_id` PK, `received_at`, `kind` (`message` / `callback_query` / `other`), `from_user_id`, `chat_id`, `chat_type`, `message_id`, `text` (≤ 1.000), `status` (`received` / `handled` / `rejected` / `ignored` / `failed`), `attempts`, `handled_at`, `error`, `result` jsonb | idempotensi dan audit; dihapus setelah 90 hari. Dibuat di `0009` |
| `bot_state` | `key` PK, `value` jsonb, `updated_at` | offset `getUpdates`. Dibuat di `0009` |
| `pending_actions` | `id`, `kind` (`record_transaction` / `complete_transaction` / `void_transaction` / `watchlist_change`), `payload` jsonb, `status` (`pending` / `confirmed` / `cancelled` / `expired`), `created_at`, `expires_at`, `telegram_message_id`, `source_update_id`, `resolved_at`, `result` | indeks unik parsial: maksimal satu `complete_transaction` aktif. Dipindah ke `0010` (M2), karena M1 belum memakainya |

## 4. Aturan akuntansi

Metode tunggal: **rata-rata tertimbang (weighted average cost)**. Notasi per (portofolio, aset):
`Q` kuantitas terbuka, `C` modal terbuka, `R` P/L terealisasi kumulatif. Transaksi diproses urut
(`executed_at`, `seq`), sehingga transaksi bertanggal mundur cukup memicu rebuild aset itu.

| Peristiwa | Perhitungan |
|---|---|
| Beli | `Q += q` · `C += cash_beli` |
| Jual kuantitas `q_s` | `biaya_keluar = C × q_s / Q` · `R += cash_jual − biaya_keluar` · `C −= biaya_keluar` · `Q −= q_s` |
| Jual fraksi `φ` (persen/semua) | `R += cash_jual − φ × C` · `C ×= (1 − φ)` · `Q ×= (1 − φ)` bila Q diketahui |
| Posisi habis | `Q < 1e-12` atau `φ = 1` → `Q = 0`, `C = 0`, status `closed` |
| Jual melebihi saldo | ditolak: "jumlah jual melebihi saldo tercatat" |

Konsekuensi penting: jual persen atau jual semua tetap menghasilkan P/L terealisasi yang tepat walaupun
kuantitas tidak pernah diisi, selama modal tiap pembelian diketahui. Kuantitas baru wajib untuk valuasi
(nilai pasar = `Q × harga`).

Ketidaktahuan menular dan tidak ditebak:

- Ada pembelian tanpa modal → `C`, harga rata-rata, dan P/L yang bergantung padanya = belum diketahui.
- Ada pembelian tanpa kuantitas → `Q` dan nilai pasar = belum diketahui.
- Nilai turunan pasti hanya disimpan bila ditentukan penuh oleh angka pengguna. Contoh: modal + kuantitas +
  harga eksekusi → fee tersirat `= modal − kuantitas × harga` (beli) ditampilkan sebagai "fee tersirat".
- Modal + harga eksekusi tanpa kuantitas → `quantity ≈ modal / harga` disimpan dengan
  `quantity_source = 'estimated_from_price'`. Angka ini sedikit terlalu besar karena fee yang tidak diketahui
  ikut di dalam modal. Valuasi boleh memakainya dengan label "perkiraan", tetapi transaksi tetap belum
  lengkap sampai kuantitas asli diisi.

Fee dan pajak:

- Modal (beli) dan uang diterima (jual) sudah mencakup fee dan pajak, jadi P/L terealisasi tidak perlu
  fee terpisah.
- `fee_idr` dan `tax_idr` hanya rincian. Bila kosong ditampilkan "belum diketahui".
- Perkiraan "jika dijual sekarang" memakai asumsi berlabel: `Q × bid × (1 − f − t − s) − C`, dengan
  `f` = `PORTFOLIO_FEE_ASSUMPTION_PCT`, `t` = PPh 22 final 0,21%, `s` = asumsi slippage.
- Titik impas setelah biaya keluar: `P_impas = C / (Q × (1 − f − t − s))`.

P/L belum terealisasi: `U = Q × harga_referensi_utama − C`, selalu ditampilkan terpisah dari `R`.

Pembulatan: disimpan 2 desimal untuk IDR (half-even), tampil dibulatkan ke rupiah. Kuantitas tidak
dibulatkan.

Invarian yang diuji (property test dengan urutan transaksi acak):

1. Rebuild dari ledger deterministik: hasil sama berapa kali pun dijalankan.
2. `Q ≥ 0`, `C ≥ 0` selalu.
3. Untuk posisi yang sudah ditutup: `R = Σ uang jual − Σ modal beli`.
4. Void lalu rebuild = keadaan seolah transaksi itu tidak pernah ada.
5. Jual 50% dua kali (dengan uang jual yang sama per unit) = jual semua sekali.

## 5. Pasar, kurs, universe

| Objek | Rancangan |
|---|---|
| `fx_rates` (baru, hypertable 7 hari, kompresi 7 hari, retensi 400 hari) | `ts`, `pair` (`USDT/IDR`, `USD/IDR`), `source` (`binance`, `indodax`, `jisdor`, `frankfurter`), `rate`, `bid`, `ask`, `observed_at` |
| `universe_snapshots` (baru) | PK (`snapshot_date`, `venue`, `asset_symbol`), `rank`, `quote_volume_usd`, `spread_bps`, `listing_age_days`, `filters_failed` text[], `included` |
| `watchlist` (diperluas) | kolom baru `source` (`seed` / `user` / `holding` / `universe`), `pinned`, `removed_at` |
| `markets` (dipakai) | baris baru untuk pasangan IDR Binance, `USDTIDR`, dan aset hasil discovery |
| `candles.source` | CHECK ditambah `bulk` untuk backfill dari data.binance.vision |
| Harga Indodax `ticker_all` | hanya nilai terakhir di Redis (`px:indodax:<pair>` + waktu); yang dipakai valuasi disalin ke `portfolio_price_history` |

## 6. Sinyal, validasi, peluang

| Tabel | Kolom utama | Catatan |
|---|---|---|
| `ta_signals` (hypertable `open_time` 30 hari, kompresi 30 hari, retensi 365 hari) | PK (`market_id`, `timeframe`, `open_time`, `name`, `detector_version`), `direction`, `params_hash`, `context` jsonb (setiap cek konteks + nilainya), `checks_passed`, `shadow`, `created_at` | `name` misalnya `pattern.bullish_engulfing`, `regime.trend_down` |
| `signal_outcomes` | PK (sinyal + `horizon` + `cost_model`), `entry_price`, `exit_price`, `ret_gross`, `ret_net`, `mae`, `mfe`, `computed_at` | hasil maju sinyal live, diisi setelah horizon lewat |
| `signal_stats` | `name`, `detector_version`, `timeframe`, `scope`, `dataset_hash`, `period_start/end`, `split` (`in_sample` / `out_of_sample` / `walk_forward`), `horizon`, `cost_model`, `n`, `hits`, `hit_rate`, `wilson_lo/hi`, `mean_net`, `median_net`, `mae_mean`, `mfe_mean`, `profit_factor`, `p_value`, `bh_q`, `passes_claim_rule`, `code_version`, `computed_at` | satu-satunya sumber angka statistik di pesan |
| `opportunities` | `id`, `created_at`, `asset_symbol`, `market_id`, `timeframe`, `setup_name`, `price_refs`, `watch_zone_low/high`, `invalidation_price`, `reference_levels` jsonb, `costs` jsonb, `evidence` jsonb, `evidence_grade` (A–D), `stats_id`, `expires_at`, `status` (`open` / `expired` / `invalidated` / `reached_level`), `notification_id` | hanya sisi beli (spot) |
| `paper_trades` | `id`, `source` (`opportunity` / `shadow`), `opportunity_id`, `portfolio_transaction_id` null (pembanding transaksi manual), `asset_symbol`, `entry_ts`, `entry_price`, `notional_idr`, `cost_model`, `exit_ts`, `exit_price`, `exit_reason` (`invalidation` / `horizon`), `pnl_net_pct`, `status` | fill virtual; tidak pernah memanggil API order |

## 7. Berita, komunitas, LLM

| Tabel | Kolom utama | Retensi |
|---|---|---|
| `news_sources` | `code` unik, `name`, `url`, `kind` (`rss` / `gdelt` / `html`), `tier` (`official` / `major` / `crypto_media` / `aggregator` / `community`), `owner_group` (untuk menilai independensi), `lang`, `categories`, `poll_interval_s`, `enabled`, `etag`, `last_modified`, `last_fetch_at`, `last_status` | permanen |
| `news_items` | `id`, `source_id`, `url`, `url_canonical` unik, `title`, `summary` (≤ 1.000), `published_at`, `first_seen_at`, `lang`, `categories`, `assets`, `exchanges`, `sentiment`, `impact` (6 kelas), `assessed_by` (`rules` / `llm` / `rules+llm`), `cluster_id`, `confirmations`, `confirmed_at`, `official`, `price_reaction` jsonb, `priority`, `notification_id` | 180 hari |
| `llm_calls` | `called_at`, `purpose` (`news_batch` / `nl_parse` / `report_summary`), `model`, `items`, `prompt_tokens`, `output_tokens`, `status`, `latency_ms`, `error` | 90 hari; tanpa isi prompt |
| `community_metrics` (hypertable, bucket 15 menit) | PK (`bucket`, `asset_symbol`, `source`), `mentions`, `unique_authors`, `spam_filtered`, `value` (Fear & Greed), `baseline_mean`, `baseline_std`, `z` | 180 hari |

## 8. Orchestrator: perluasan `notifications`

Kolom baru: `priority` (CHECK `P0`–`P3`), `category`, `dedupe_key`, `group_key`, `expires_at`,
`suppressed_reason`, `aggregated_into` (FK ke notifikasi digest), `template`, `template_version`, `data`
(jsonb terstruktur, tanpa rahasia), `reply_to_message_id`.

CHECK `status` diperluas menjadi `pending` / `queued` / `sent` / `failed` / `expired` / `suppressed` /
`aggregated`. Indeks: (`dedupe_key`, `requested_at` desc), (`status`, `priority`, `requested_at`),
(`group_key`, `requested_at`).

Baris lama diisi prioritas dari jenisnya: `service_down`/`data_source_down` → P1, `*_recovered` dan
`system_health_report` → P3, `price_movement` → P2, `volume_anomaly` → P3, `system_online`/`test` → P3.
Tabel `alerts` tetap untuk detektor lama; CHECK `kind` baru diperluas bila ada jenis baru.

## 9. Backup dan restore

| Jenis | Jadwal | Isi | Simpan |
|---|---|---|---|
| Penting | harian 03:00 WIB | skema + semua tabel non-hypertable (portofolio, Telegram, notifikasi, watchlist, aset, berita, statistik, peluang, paper trade) | 14 terakhir |
| Penuh | Minggu 03:30 WIB | seluruh database termasuk hypertable | 8 terakhir |
| Pra-migrasi | otomatis sebelum `alembic upgrade` | sama dengan "penting" | 30 hari |
| Pra-aktivasi | sekali, sebelum portfolio memory dipakai | penuh | permanen |

- Format `pg_dump -Fc`, role owner, ke bind mount host `./backups` (izin `600`). Service `migrate` menolak
  migrasi bila backup pra-migrasi gagal.
- Restore penuh TimescaleDB: buat database, `CREATE EXTENSION timescaledb`, `SELECT timescaledb_pre_restore()`,
  `pg_restore`, `SELECT timescaledb_post_restore()`. Versi TimescaleDB harus sama (sekarang 2.32.2).
- Uji restore otomatis bulanan: dump "penting" terbaru dipulihkan ke database sementara
  `crypto_intel_restore_test`. Tabel referensi (aset, market, watchlist, versi migrasi) harus sama persis:
  jumlah baris dan checksum isi. Tabel lain terus bertambah setelah dump dibuat, jadi syaratnya baris hasil
  restore tidak lebih banyak dari database aktif. Gagal backup atau gagal uji restore → alert sistem.
  (Diterapkan di M0; rinciannya di [`docs/BACKUP.md`](../BACKUP.md).)
- Salinan di luar laptop (disetujui: keduanya): (a) dump "penting" mingguan dienkripsi (AES-256-CBC, kunci
  PBKDF2 600.000 iterasi, `openssl enc`) lalu dikirim notifier sebagai dokumen ke chat Telegram pribadi,
  dan (b) salin manual ke USB/PC dev. Kunci `BACKUP_ENCRYPTION_PASSPHRASE` disimpan di `.env` dan di password
  manager pengguna.

## 10. Urutan migrasi

Nomor mengikuti urutan pengerjaan. `0008_signals` (10 Des 2026) dan uji paper trading (`0012`, `0013`, 14 Des
2026) dikerjakan lebih dulu atas permintaan pengguna, jadi nomor milestone sesudahnya bergeser.

| Migrasi | Isi | Milestone |
|---|---|---|
| `0008_signals` (sudah ada) | `ta_signals`, `paper_trades`, `signal_stats` untuk aturan sinyal v1 | sebagian M5–M6 |
| `0009_telegram_inbound` (sudah ada) | `telegram_updates`, `bot_state` | M1 |
| `0010_portfolio_ledger` (sudah ada) | `portfolios` (+ seed `utama`, `simulasi`), `portfolio_transactions`, `portfolio_positions`, `portfolio_notes`, `pending_actions` | M2 |
| `0011_valuation` (sudah ada, sebagian) | `fx_rates`, `portfolio_price_history`, `portfolio_snapshots`. Kolom `watchlist` dan `universe_snapshots` pindah ke M8 | M3 |
| `0012_paper_trading` (sudah ada) | `paper_runs`, `paper_accounts`, `paper_decisions`, `paper_fills`, `paper_equity`, `paper_events`, `paper_universe_sources` ([`paper-trading/BLUEPRINT.md` §12](../paper-trading/BLUEPRINT.md#12-tabel-dan-jejak-audit)) | uji paper trading |
| `0013_intel_shadow` | `news_sources`, `news_items`, `community_metrics` (dipindah dari rencana `intel`), mode observasi | tahap S6 paper trading |
| `0014_orchestrator` | kolom `notifications`, CHECK baru, isi prioritas baris lama | M4 |
| `0015_ta_patterns` | `signal_outcomes`, `candles.source` `bulk` | M5 |
| `0016_research` | kolom tambahan `signal_stats` dan `paper_trades` (misalnya `opportunity_id`) bila dibutuhkan | M6 |
| `0017_risk` | `portfolio_alerts` | M7 |
| `0018_opportunities` | `opportunities`, kolom `watchlist`, `universe_snapshots` (dipindah dari `0011`) | M8 |
| `0019_intel` | `llm_calls` dan perluasan tabel berita dan komunitas dari `0013` | M9–M10 |

Setiap migrasi punya `downgrade`, diuji di container suite, dan didahului backup.

Selisih `0008_signals` dengan rancangan §6:

- `paper_trades` belum punya `opportunity_id`, `portfolio_transaction_id`, dan `notional_idr`, karena tabel
  yang dirujuk belum ada.
- `paper_trades` menyimpan return sebagai pecahan (`ret_gross`, `ret_net`), bukan `pnl_net_pct`.
- `exit_reason` mendapat nilai `signal`.
- `signal_stats` mendapat `run_id`, `params_hash`, `baseline_hit_rate`, `baseline_mean_net`, dan `details`.

Selisih `0010_portfolio_ledger` dengan rancangan §2–3:

- `idempotency_key` memakai `tg:<chat_id>:<message_id>`, bukan `tg:<update_id>`. Telegram memulai ulang
  `update_id` setelah seminggu tanpa update ([`BOT.md`](../BOT.md)), sedangkan nomor pesan per chat tidak.
  Kalimat yang dikonfirmasi tetap memakai `pa:<pending_action_id>`.
- `portfolio_positions` mendapat kolom `quantity_estimated`: jumlah posisi memuat perkiraan dari harga, jadi
  nilai pasarnya diberi label "perkiraan".
- CHECK tambahan: `quantity` dan `quantity_source` selalu terisi bersama.
- `portfolios.owner_telegram_user_id` dibiarkan kosong. Pemilik ditentukan oleh allowlist service `bot`
  (`TELEGRAM_CHAT_ID`), jadi nomor itu tidak disimpan dua kali.
- `portfolio_alerts` tetap di `0017_risk` (M7), sesuai urutan di atas.

Selisih `0011_valuation` dengan rancangan §2 dan §5:

- `fx_rates` tabel biasa, bukan hypertable, dan tanpa retensi. Kurs hanya diambil saat ada perintah portofolio
  (paling sering sekali per menit), jadi barisnya sedikit. Kolom `ts` diganti `fetched_at` (waktu diambil),
  di samping `observed_at` (waktu di sumber). Sumber yang dipakai baru `binance`.
- `portfolio_price_history` tanpa `bid_idr` dan `ask_idr`, karena harga yang dipakai adalah close 1m atau mid
  order book.
- `portfolio_snapshots`: `est_exit_value_idr` (nilai bersih jika dijual, berbasis asumsi) menggantikan
  `est_exit_costs_idr`. `market_value_alt_idr` dan `usd_idr_jisdor` belum ada, karena referensi kedua per
  aset sudah ada di `portfolio_price_history` dan JISDOR belum dipakai. Snapshot baru berjenis `on_demand`.
- Kolom `watchlist` dan `universe_snapshots` dipindah ke `0018` (M8), karena discovery universe baru ada di
  M8.

## 11. Perkiraan ukuran (universe 20 aset + 5 aset lama)

| Data | Laju | Per tahun |
|---|---|---|
| Portofolio, Telegram, catatan | puluhan baris/hari | < 10 MB |
| `candles` universe (5m–1d) | ±10.000 baris/hari | ±3,8 juta baris |
| `ta_signals` | ±30.000 baris/hari (pola sering muncul) | ±11 juta baris, dikompresi, retensi 365 hari |
| `news_items` | ±1.700 baris/hari | ±300.000 baris aktif (retensi 180 hari) |
| `community_metrics` | ±2.400 baris/hari | kecil |
| `fx_rates` | ±1.440 baris/hari | ±0,5 juta baris |

Angka ini perkiraan dari frekuensi Phase 2 dan harus dicek setelah sebulan di produksi.

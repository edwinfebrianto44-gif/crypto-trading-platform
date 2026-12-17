# Laporan validasi (Phase 6)

Tanggal: 17 Desember 2026 · Status: sebagian. Butir yang bisa diuji di PC dev sudah diuji. Butir lain menunggu
data produksi, waktu berjalan, atau input pengguna.

Rencana validasi: [`IMPLEMENTATION_PLAN.md` §4](IMPLEMENTATION_PLAN.md#4-rencana-validasi-phase-6). Sumber laporan
ini: laporan paket M4–M11 dan tahap S6/S7 paper trading (14–17 Des 2026, PC dev),
[enam perbaikan integrasi](PHASE5_WORKLOG.md#perbaikan-integrasi-17-des-2026) sesudahnya (17 Des), serta
[catatan kerja](PHASE5_WORKLOG.md#m4m11-dan-tahap-s6s7-1417-des-2026-pc-dev). Kode M4–M11 di-commit dan di-push
17 Des 2026 (`611a432`) dan belum di-deploy ke laptop.

## 1. Ringkasan

| Status | Area |
|---|---|
| Lulus di PC dev | Pola candlestick, indikator, skenario risiko, akuntansi, transaksi dan persistensi |
| Sebagian | Fee (label asumsi lulus, fee asli belum diketahui), notifikasi ganda (satu kasus restart belum punya test) |
| Menunggu input pengguna | Dampak berita, sentimen, Telegram E2E |
| Menunggu data produksi, laptop, atau waktu | False positive, paper trading scanner, kinerja laptop, jangkauan host, restart Docker, pemulihan, backup |

## 2. Tabel validasi

"Di PC dev" menyebut file test di `backend/tests/unit` atau `backend/tests/integration`. Test integrasi berjalan di
container (`compose.test.yaml` atau stack test terpisah per paket).

| Area | Target | Di PC dev | Masih dibutuhkan | Status |
|---|---|---|---|---|
| Pola candlestick | 16 bentuk identik dengan TA-Lib; 4 pola sendiri lulus test buatan; test konteks; 0 beda | `test_ta_candles20.py` (208 test): 14 fungsi TA-Lib dan 16 bentuk sama persis dengan TA-Lib 0.8.4 pada 14.904 candle (6.000 sintetis, 7.224 Binance 1h/15m dari 6 dataset Phase 2, 1.680 candle 5m di 70 jendela); 41 jebakan nilai sama (tie) dan 24 jebakan multiply-add. Inside bar, outside bar, tweezer bottom dan top dengan kasus buatan, termasuk tepat di batas toleransi. Konteks: `test_ta_context.py` (78), `test_ta_mtf.py` (21), `test_ta_engine_core.py` (12, termasuk tanpa look-ahead) | Volume baris `ta_signals` di produksi, dicek sebulan setelah `TA_ENABLED=true` | Lulus |
| Indikator | Selisih relatif ≤ 1e-9 dari TA-Lib setelah warm-up | ADX, +DI, −DI sama bit demi bit dengan TA-Lib pada 5 dataset (`test_ta_indicators_ext.py`; fixture `talib_reference_adx.json` dibuat ulang dan byte-identik). RSI, EMA (`test_ta_indicators.py`), SMA, MACD, Bollinger, ATR (selisih ≤ 3,5e-12, `test_ta_indicators_more.py`) sudah lulus sebelumnya | Perbandingan dengan TA-Lib pada data live selama uji paper trading (hari 2–7) | Lulus |
| Dampak berita | Set berlabel pengguna; matriks kebingungan per kelas; tidak ada salah kelas VERY_* | Aturan v1 diuji pada 50 judul (35 Inggris, 15 Indonesia) yang dilabeli penulis paket, bukan pengguna (`test_intel_classify.py`, 71 test). Routing: 72 kombinasi dampak × verifikasi × relevan × menyentuh pengguna; berita belum terverifikasi tidak pernah P0 (`test_intel_route.py`, `test_intel_publish.py`). Gemini tidak bisa membuat VERY_* (5.000 kasus acak, `test_llm_news_batch.py`). Alat ukur `news-label-export` dan `news-label-score`: akurasi, presisi dan recall per kelas, matriks kebingungan, daftar salah kelas VERY_* (`test_intel_labels.py`). `paper-report --labels` memakai skor yang sama untuk gate Q4: lulus, gagal, atau "tidak terukur" bila tidak ada label yang cocok; CSV dibaca dari file atau stdin (`test_cli.py`) | Pengguna memberi label 50–100 judul dari data produksi setelah deploy S6. 9 kategori berita masih usulan dan perlu dikonfirmasi. Batas yang diketahui: negasi tidak dikenali ("Indonesia tidak akan melarang …" tetap cocok dengan aturan larangan) | Belum terukur |
| Sentimen | Set yang sama, aturan vs Gemini; dilaporkan apa adanya | `news-label-score --compare-llm` membandingkan dampak aturan dan aturan+Gemini terhadap label pengguna (`test_intel_publish.py`). Alur Gemini dengan anggaran diuji dengan Gemini tiruan (`test_news_routing.py`; 195 test di `test_llm_*.py`). Fear & Greed: parse, aturan publikasi, perubahan 1 dan 7 hari (`test_community_fear_greed.py`) | Label pengguna. Key Gemini dirotasi, lalu `INTEL_LLM_ENABLED=true` beberapa hari. CSV label hanya punya kolom dampak dan relevansi, jadi aturan dan Gemini dibandingkan lewat dampak. Bluesky butuh Jetstream (bandwidth belum diukur) dan 7 hari baseline | Belum terukur |
| False positive | Replay 30 hari risiko + orchestrator; presisi alert penurunan setelah 4 jam; rata-rata P1 ≤ 3/hari | `notify-replay` deterministik; burst sintetis 7 hari tetap ≤ 6 P1 per jam (`test_orchestrator_replay.py`). `risk-replay` pada candle dev dengan posisi sintetis mencetak jumlah per hari dan contoh; `outcome_4h` terisi setelah 4 jam (`test_risk_flow.py`). Aturan kualitas alert pasar S7: benar bila harga bergerak ≥ 1 × ATR14(1h) searah dalam 4 jam, plus aturan duplikat (`test_paper_observations.py`) | Data produksi: `notify-replay` atas 7 hari `alerts` dan `notifications` laptop; `risk-replay --days 30` atas candle produksi (posisi sintetis per aset), jumlah per hari dan contohnya ditinjau pengguna; `risk-precision` butuh beberapa minggu alert HIGH/CRITICAL dari posisi nyata setelah `RISK_ENABLED=true`; kualitas alert pasar hari 8–14 (26 Des 2026 – 1 Jan 2027) | Belum terukur |
| Skenario risiko | Test rumus, golden test, property test urutan level | Property test 10.000 input acak (seed 20261219): Severe ≤ Bearish ≤ Normal ≤ harga, titik impas sama dengan `valuation` (`test_risk_scenarios.py`). Golden stres akun dua aset, beta, korelasi, ranking risiko (`test_risk_stress.py`, `test_risk_metrics.py`). Histeresis (`test_risk_levels.py`). BELUM CUKUP BUKTI dari data yang hilang (`test_risk_checklist.py`, `test_risk_flow.py`). Template B dan `/detail` golden, tanpa "jual sekarang" (`test_analysis_templates.py`, `test_portfolio_templates.py`, `test_detail_template.py`) | Pengguna meninjau contoh replay 30 hari sebelum `risk_level_changed` boleh di-push | Lulus |
| Akuntansi | Property test invarian, contoh hitung tangan | M2: 5 invarian × 10.000 urutan acak, void diuji terhadap database ([catatan M2](PHASE5_WORKLOG.md#m2-ledger-portofolio-dan-m3-harga--valuasi-10-des-2026-pc-dev)). Paper trading S1: fill dan kas, 10.000 urutan acak. M4–M11 tidak mengubah ledger. Laporan C dihitung dari posisi dan dicocokkan dengan hitungan tangan (`test_report_c.py`) | – | Lulus |
| Fee | Label asumsi selalu ada; fee tersirat benar | Semua hitungan memakai `ajaib_assumed_v1` (fee 0,30%, slippage 0,10%, PPh 0,21%). Setiap asumsi skenario berlabel `asumsi` (`test_risk_stress.py`, `test_risk_scenarios.py`); template A, B, dan `/detail` memuat baris asumsi (`test_analysis_templates.py`) | Fee asli Ajaib dari rincian 1 order beli dan 1 order jual (pengguna). Fee tersirat (`modal − kuantitas × harga`, [`DATABASE_DESIGN.md` §4](DATABASE_DESIGN.md#4-aturan-akuntansi)) belum dibuat | Sebagian |
| Notifikasi ganda | Request ganda, restart di tengah kirim, redelivery Redis: 0 pesan ganda | Request yang sama dua kali (ID event sama atau `dedupe_key` sama) = 1 pesan (`test_orchestrator_flow.py`). 5 test pengiriman dalam 3 mode: tanpa orchestrator, kill switch, orchestrator (`test_notifier.py`). ID event grup alert per himpunan anggota (R11, `test_alert_defects.py`). Request berita memakai ID event tetap per cluster dan prioritas; runner yang di-restart tidak menambah request (`test_news_routing.py`). Runner risiko setelah restart: 0 baris baru (`test_risk_flow.py`) | Notifier mati saat ada baris `queued`, lalu hidup lagi: kodenya ada (`released_unsent`), test integrasi khususnya belum. Soak 72 jam dengan push aktif (Phase 7) | Sebagian |
| Telegram | E2E semua perintah dengan bot dev | API Telegram tiruan: M1–M3 ([catatan M1](PHASE5_WORKLOG.md#m1-telegram-masuk-10-des-2026-pc-dev)), `/contoh` lewat poller bot sungguhan (`test_samples.py`), `/detail` lengkap (`test_detail_template.py`). `/watchlist` diuji lewat `WatchlistCommands` langsung (`test_universe_flow.py`), belum lewat Telegram tiruan; jawaban "belum aktif" saat `UNIVERSE_ENABLED=false` diuji di wiring bot (`test_service_wiring.py`) | E2E dengan bot dev sungguhan (stack dev menyala, pesan dari HP) belum pernah dijalankan. Syarat: tidak ada mesin lain yang menjalankan `bot` dengan token dev | Belum |
| Transaksi & persistensi | Restart semua container di antara perintah: data utuh | M2 E2E: container dihapus dan dibuat ulang, `/riwayat` dan `/portfolio` tetap sama. Tabel baru ditulis dengan kunci unik dan `ON CONFLICT DO NOTHING` (berita per URL kanonik, `portfolio_alerts.dedupe_key`, `opportunities` per sinyal, `paper_observations` per run, jenis, dan waktu), diuji dengan run ulang dan runner baru (`test_intel_flow.py`, `test_risk_flow.py`, `test_opportunity_flow.py`, `test_paper_observations.py`) | Restart di laptop produksi (uji pemulihan hari 22–29) | Lulus di PC dev |
| Restart Docker | `docker compose restart` dan reboot laptop: pulih ≤ 5 menit | `recovery-smoke.sh` dan test lifecycle (Fase 0–1) | Uji pemulihan paper trading hari 22–29 (9–16 Jan 2027) di laptop, dengan jam dari pengguna | Belum (laptop) |
| Pemulihan | Database dan Redis mati 2 menit, internet putus 5 menit, laptop tidur: tanpa pesan hilang atau ganda | M0: database mati (R9), detektor tidur (O2). Reconnect Jetstream dengan server tiruan: cursor benar, hitungan tidak ganda (`test_jetstream_reconnect.py`). Reload watchlist dengan WebSocket tiruan (`test_ingestor_reload.py`). Perbaikan gap menerbitkan event `repaired` (R14, `test_repaired_events.py`) | Uji pemulihan hari 22–29 di laptop. Latihan sebelum T0 sudah ditanyakan 14 Des dan belum dijawab | Belum (laptop) |
| Paper trading | ≥ 14 hari scanner dalam shadow; hasil dilaporkan jujur | Scanner peluang, grade, dan siklus hidup (`invalidated`, `reached_level`, `expired`) (`test_opportunity_scanner.py`, `test_opportunity_grade.py`, `test_opportunity_flow.py`). Uji paper trading 30 hari (strategi `risk_overlay_v1`) terpisah, berjalan 19 Des 2026 – 18 Jan 2027 | Paper trade otomatis untuk peluang A/B belum dibuat. Scanner mati selama uji paper trading (`OPPORTUNITY_ENABLED=false`) dan butuh `TA_ENABLED=true`; 14 hari shadow baru bisa dimulai setelah itu | Belum |
| Kinerja laptop | CPU/RAM per service saat semua timeframe close bersamaan | `ta-bench`: satu putaran batas 4 jam (5 market × 4 timeframe, frame 600 candle) 0,64 s tanpa cache dan 0,28 s dengan cache; target < 5 s. `evaluate_patterns` untuk 5 aset × 6 timeframe: 0,2–0,3 s | Laptop Z480 (diperkirakan 3–5× lebih lambat): `ta-bench`, CPU dan RAM per service; universe 25 market (REST weight, CPU, RAM) | Belum (laptop) |
| Jangkauan host | `check-sources.sh` diperluas untuk feed, GDELT, Indodax, JISDOR, Ajaib API | Dari PC dev terjangkau: Federal Reserve, SEC, Bank Indonesia, OJK, CoinDesk lewat FeedBurner, DL News, Protos, Crypto Briefing, rekt, GDELT (HTTP 429 bila jeda < 5 detik), alternative.me, Jetstream. Diblokir di PC dev: CoinDesk, Cointelegraph, Decrypt (diuji dengan fixture), Indodax. Ajaib API: HTTP 403 | `check-sources.sh` belum diperluas. Pemeriksaan pertama di laptop: `news-poll-once` (keluar dengan kode 1 bila ada sumber yang gagal) dan kolom `news_sources.last_status`. URL feed M9 yang hanya bisa dicek dari laptop masih tebakan dan mati di `config/feeds.yaml` | Belum (laptop) |
| Backup | Restore penuh dari dump mingguan di PC dev | M0: `backup-smoke.sh` lulus 2×; latihan restore dump pra-deploy. Tabel biasa baru masuk dump penting harian tanpa perubahan; hypertable baru (`community_metrics`, `signal_outcomes`, `llm_calls`) hanya di dump penuh mingguan. Downgrade setiap migrasi `0013`–`0019` diuji pada database berisi, termasuk chunk terkompresi (`test_migration_0013.py`, `test_migrations_0014_0016.py`, `test_migrations_0017_0019.py`) | Restore penuh dump mingguan produksi di PC dev. Ukuran dump harian setelah seminggu `news_items` | Belum |

## 3. Angka test dari laporan paket

Angka di bawah adalah hasil `pytest` yang dilaporkan setiap paket untuk file test miliknya (14–17 Des 2026). Test
yang memakai parameter dihitung per kasus, kecuali bila ditulis "fungsi".

| Bagian | Unit | Integrasi |
|---|---|---|
| Wave 0: settings, kontrak pesan, penjaga hash kode beku | +186 (total saat itu 1.108 lulus, 18 dilewati) | total container 1.230 lulus |
| S6/M9: feed, normalisasi, dedupe, file konfigurasi | 93 | – |
| S6/M9: klasifikasi, konfirmasi, reaksi harga, routing, label | 180 | – |
| S6/M9: GDELT, daftar siaran pers BI dan OJK | 69 | – |
| S6: runner, repository, perintah berita, CLI | 16 (`test_cli.py`) | 10 (`test_intel_flow.py`) |
| S6/M10: Jetstream, mention, baseline, Fear & Greed, divergensi | 105 | – |
| M10: runtime Jetstream | 21 | 1 |
| S6: laporan harian paper trading | 60 di `test_paper_templates.py` (+6) | `test_paper_report.py` (1 baru, 1 diperluas) |
| S7: observasi risiko dan kualitas alert | 13 | 7 |
| Migrasi `0013`, `0014`–`0016`, `0017`–`0019` | – | 35, 22, 19 |
| M4: inti orchestrator | 353 (127 fungsi) | – |
| M4: template baru | 140 | – |
| M4: jalur pengiriman | – | 9 (`test_orchestrator_flow.py`) dan 16 (`test_notifier.py`, 3 mode) |
| M4: laporan C, E v2, `/contoh`, replay | 14 fungsi (`test_orchestrator_reports.py`) dan +3 (`test_health_monitor.py`) | 3 (`test_report_c.py`) dan 4 (`test_samples.py`) |
| M4/M5: perbaikan alert R1, R3, R4, R7, R8, R11, R14 dan M4b | 49 | 7 (`test_market_alerts_flow.py`) dan 3 (`test_repaired_events.py`) |
| M5: 20 pola candlestick | 208 | – |
| M5: indikator tambahan, level, regime, konteks, MTF, engine | 170 | – |
| M5: runner | 15 | 5 |
| M6: riset | 107 | – |
| M6: runner | 10 | 3 |
| M7 dan S7: metrik, stres, gerbang data, 10 pertanyaan, level, skenario | 178 | – |
| M7: runner dan `/detail` | 21 dan +3 | 4 (`test_risk_flow.py`) dan 2 (`test_detail_template.py`) |
| M8: filter, discovery, watchlist, scanner, grade | 274 | – |
| M8: runtime | 20 | 8 |
| M9: adapter Gemini | 195 | – |
| M9: routing dan publikasi berita | 83 | 7 |
| M10: label divergensi, `community_spike`; R2 | 9 dan +6 kasus golden R2 | 2 |
| Perbaikan integrasi 17 Des: ringkasan P1, `/watchlist` saat mati, level risiko laporan C, Q4, label lewat stdin dan stdout, baris laporan E v2 | +1 fungsi (`test_orchestrator_digest.py`), 1 fungsi diganti (`test_service_wiring.py`), +1 fungsi (`test_analysis_templates.py`), +5 fungsi (`test_cli.py`), 4 fungsi (`test_health_report_v2.py`, baru) | +1 (`test_report_c.py`, total 4) |

Run lengkap final (17 Des 2026, setelah semua paket dan perbaikan integrasi): 3.573 unit test lulus dan 18 dilewati
di Windows; di container (unit dan integrasi) 3.856 lulus, 0 gagal. ruff (`ruff format --check` dan `ruff check`
untuk `app`, `alembic`, `tests`) bersih, dan mypy strict bersih untuk 225 file. Hash kode paper trading yang
dibekukan tidak berubah (`d5fac447…`; `test_frozen_code_guard.py` lulus).

## 4. Yang tidak bisa dipenuhi di PC dev saja

| Milestone | Butuh |
|---|---|
| S6 | Laptop untuk CoinDesk, Cointelegraph, Decrypt; label pengguna untuk Q4; 7 hari data Jetstream untuk z-score |
| S7 | 30 hari uji untuk "dibandingkan dengan kejadian sesudahnya"; alert produksi hari 8–14 |
| M4 | 7 hari `alerts` dan `notifications` produksi untuk replay; ≥ 3 hari contoh shadow yang ditinjau pengguna lewat `/contoh`; E2E dengan bot dev |
| M5 | Waktu hitung di laptop untuk seluruh universe (< 60 s per close 5m) |
| M6 | Cron mingguan di laptop (izin pengguna); horizon yang sudah lewat dan 3 bulan outcome live |
| M7 | Posisi nyata; replay 30 hari produksi yang ditinjau pengguna; beberapa minggu alert untuk presisi 4 jam |
| M8 | Indodax `ticker_all` (laptop); REST, CPU, dan RAM produksi untuk 25 market; berbulan-bulan sebelum grade A/B mungkin muncul |
| M9 | Label pengguna; rotasi key Gemini dan kuota sebenarnya; feed yang hanya terjangkau dari laptop; latensi P0 di laptop |
| M10 | 7 hari baseline; pengukuran bandwidth Jetstream |
| M11 | Jangkauan Ajaib API dari laptop; persetujuan pengguna |

## 5. Mengulang pemeriksaan

```bash
cd backend
.venv/bin/python -m ruff check app alembic tests
.venv/bin/python -m mypy
.venv/bin/python -m pytest -q                                # unit
cd ..
docker compose -f compose.test.yaml run --rm --build tests   # unit + integrasi
docker compose -f compose.test.yaml down -v
```

Perintah produksi untuk butir yang belum terukur (jalankan di laptop, hanya membaca kecuali disebut lain):

| Butir | Perintah (`python -m app.cli …`) |
|---|---|
| Dampak berita (Q4) | `news-label-export`, lalu `news-label-score`; di hari 30 `paper-report --labels` ([`OPERATIONS.md` §8](../paper-trading/OPERATIONS.md#8-label-berita-untuk-q4)) |
| Replay notifikasi | `notify-replay --days 7` |
| Replay risiko | `risk-replay --days 30`, `risk-precision --days 7` |
| Kinerja TA | `ta-bench --passes 5` |
| Sumber berita | `news-poll-once` (menyimpan item baru) |

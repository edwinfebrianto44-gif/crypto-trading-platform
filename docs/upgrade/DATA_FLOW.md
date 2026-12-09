# Alur Data (Phase 4)

Tanggal: 9 Desember 2026 · Status: disetujui pengguna 9 Des 2026 ("setuju semua")

Dokumen ini menggambarkan perjalanan data dari sumber sampai pesan Telegram, beserta kunci idempotensi dan
perilaku saat gagal. Nama service dan stream mengikuti [`SYSTEM_ARCHITECTURE.md`](SYSTEM_ARCHITECTURE.md);
nama tabel mengikuti [`DATABASE_DESIGN.md`](DATABASE_DESIGN.md).

## 1. Target latensi

Diukur di laptop produksi pada Phase 6.

| Alur | Target (p95) |
|---|---|
| Perintah Telegram diterima → balasan terkirim | ≤ 3 detik |
| Candle close → alert risiko P1 untuk aset yang dipegang | ≤ 30 detik |
| Berita pertama terlihat → masuk digest | ≤ 10 menit |
| Berita kritis terkonfirmasi → alert P0 | ≤ 2 menit setelah konfirmasi |
| Valuasi `/portfolio` | ≤ 2 detik, memakai harga yang umurnya ditampilkan |

## 2. Katalog stream dan event

Semua pesan memakai `EventEnvelope` yang ada (`event_id`, `type`, `schema_version`, `produced_at`,
`producer`, `correlation_id`, `payload`). Setiap stream punya DLQ `<stream>.dlq` seperti sekarang.

| Stream | Produsen | Konsumen | Type | Status |
|---|---|---|---|---|
| `md.kline.closed` | ingestor | analysis | `md.kline_closed` (+ field baru `repaired`) | ada, diperluas (R14) |
| `system.health` | semua service | notifier | `system.service_started`, `system.service_stopped`, ... | ada |
| `alerts.outbox` | analysis, bot, intel, notifier | notifier (orchestrator) | `notify.requested` v1 dan v2 | ada, diperluas |
| `portfolio.events` | bot | analysis | `portfolio.transaction_recorded`, `portfolio.transaction_updated`, `portfolio.transaction_voided`, `portfolio.watchlist_changed` | baru |
| `intel.events` | intel | analysis | `intel.news_assessed`, `intel.news_confirmed`, `intel.community_spike` | baru |

`NotificationRequest` v2 (payload `notify.requested`, `schema_version=2`):

| Field | Isi |
|---|---|
| `kind` | id template, misalnya `reply.transaction_recorded`, `risk.level_changed`, `opportunity.report`, `news.critical`, `report.portfolio_daily`, `report.system_health`, `market.move`, `digest` |
| `category` | `reply`, `portfolio`, `analysis`, `news`, `system` |
| `priority` | `P0`, `P1`, `P2`, `P3` |
| `severity` | tampilan saja (misalnya level risiko) |
| `dedupe_key` | kunci unik peristiwa, misalnya `risk:BTC:HIGH:2026-12-09T07` |
| `group_key` | kunci korelasi, misalnya `asset:BTC` |
| `expires_at` | lewat dari ini pesan tidak dikirim |
| `reply_to_message_id`, `keyboard` | khusus balasan perintah |
| `data` | data terstruktur untuk template; tidak ada teks bebas dari LLM tanpa validasi |

## 3. Perintah transaksi (slash command)

```mermaid
sequenceDiagram
  autonumber
  actor U as Pengguna
  participant T as Telegram Bot API
  participant B as bot
  participant DB as PostgreSQL
  participant R as Redis Streams
  participant N as notifier
  participant A as analysis
  B->>T: getUpdates(offset, timeout=50)
  T-->>B: update: "/beli BTC 10000"
  B->>DB: INSERT telegram_updates (update_id unik, status=received)
  B->>B: allowlist → batas laju → parser deterministik → validasi
  B->>DB: BEGIN · INSERT portfolio_transactions (idempotency_key=tg:update_id) · rebuild portfolio_positions BTC · COMMIT
  B->>R: alerts.outbox · reply.transaction_recorded (P1, dedupe_key=reply:update_id)
  B->>R: portfolio.events · transaction_recorded
  B->>DB: telegram_updates.status=handled · bot_state.offset=update_id+1
  R-->>N: request
  N->>T: sendMessage("✅ TRANSAKSI BERHASIL DICATAT ...", tombol ↩️ Batalkan)
  R-->>A: transaction_recorded → valuasi + evaluasi risiko BTC
```

Aturan:

- Balasan sukses hanya dikirim setelah `COMMIT`. Bila `COMMIT` gagal, balasan
  "❌ GAGAL MENYIMPAN, transaksi BELUM dicatat" dan tidak ada event portofolio.
- Bila proses mati setelah `COMMIT` tetapi sebelum offset tersimpan, Telegram mengirim ulang update yang
  sama. `idempotency_key` mencegah transaksi ganda, dan balasan diterbitkan ulang dengan `dedupe_key` yang
  sama sehingga orchestrator mengirimnya paling banyak sekali.
- Update dari pengirim di luar allowlist berhenti di langkah 4: dicatat sebagai `rejected`, tanpa balasan.

## 4. Kalimat bebas dan konfirmasi

```mermaid
sequenceDiagram
  autonumber
  actor U as Pengguna
  participant B as bot
  participant G as Gemini (opsional, default mati)
  participant DB as PostgreSQL
  participant N as notifier
  U->>B: "Saya membeli ETH Rp25.000"
  B->>B: pola bahasa Indonesia (deterministik)
  alt pola tidak cocok dan BOT_NL_LLM_FALLBACK=true
    B->>G: teks pesan saja, JSON schema, tanpa data portofolio
    G-->>B: {intent, asset, amount_idr, ...} → validasi ketat
  end
  B->>DB: INSERT pending_actions (kind=record_transaction, payload, expires_at=+10 menit)
  B->>N: reply.confirm_transaction (tombol ✅ Konfirmasi / ❌ Batal)
  U->>B: callback_query "confirm:<id>"
  B->>DB: BEGIN · cek pending masih aktif · INSERT transaksi (idempotency_key=pa:<id>) · rebuild posisi · tandai pending selesai · COMMIT
  B->>N: answerCallbackQuery + editMessageText ("✅ TRANSAKSI BERHASIL DICATAT ...")
```

- Tombol yang ditekan dua kali tidak membuat transaksi kedua (`idempotency_key=pa:<id>`).
- Pending yang kedaluwarsa dijawab "⌛ Konfirmasi kedaluwarsa, kirim ulang perintahnya".
- Pertanyaan ("Berapa total modal saya?") tidak butuh konfirmasi karena tidak mengubah data.

## 5. Melengkapi transaksi

`/beli BTC 10000` hanya memberi modal. Bot lalu menyimpan `pending_actions(kind=complete_transaction)`
dan bertanya kuantitas atau harga eksekusi. Jawaban berikutnya yang berupa angka diarahkan ke pending itu,
atau pengguna bisa memakai `/lengkapi <ID> qty=... harga=...` kapan saja. Nilai turunan hanya dihitung bila
benar-benar ditentukan oleh angka dari pengguna (lihat [`DATABASE_DESIGN.md` §4](DATABASE_DESIGN.md#4-aturan-akuntansi)).

## 6. Harga referensi dan valuasi

```mermaid
flowchart LR
  subgraph ingestor
    IDX[Indodax ticker_all tiap 60 s] --> TICK[(snapshot harga)]
    IDXF[Indodax usdtidr] --> FX[(fx_rates)]
    BWS[Binance WS: XXXUSDT + XXXIDR + USDTIDR] --> C[(candles / book)]
    BWS --> FX
    BI[JISDOR BI, sekali per hari kerja] --> FX
  end
  subgraph analysis
    SEL[pilih referensi + cek umur & selisih] --> VAL[valuasi posisi]
    VAL --> PH[(portfolio_price_history)]
    VAL --> SNAP[(portfolio_snapshots)]
  end
  TICK & C & FX --> SEL
```

Urutan referensi harga IDR per aset:

| Kode | Referensi | Kapan dipakai |
|---|---|---|
| `IDX` | Indodax `<aset>idr` (mid; bid untuk "jika dijual sekarang") | referensi utama P/L bila ada dan segar (≤ 180 s) |
| `BIDR` | Binance `<ASET>IDR` (7 aset) | pembanding; cadangan bila `IDX` tidak ada |
| `BUSD` | Binance `<ASET>USDT` × `USDTIDR` (mid) | pembanding untuk semua aset yang ada di Binance |

- Pesan selalu menyebut referensi utama, umur harganya, dan selisih `IDX` vs `BUSD` dalam persen.
- Bila semua referensi basi atau tidak ada: "harga tidak tersedia", P/L belum terealisasi tidak dihitung.
- JISDOR hanya untuk laporan harian (kurs resmi USD/IDR) dan untuk menjelaskan selisih USDT/IDR vs USD/IDR.
- Snapshot dibuat tiap jam, saat laporan harian, setiap ada transaksi, dan saat `/portfolio` dipanggil.
  Harga yang dipakai disimpan di `portfolio_price_history` supaya laporan bisa diulang.

## 7. Candle close → analisis → risiko → notifikasi

```mermaid
sequenceDiagram
  autonumber
  participant I as ingestor
  participant A as analysis
  participant DB as PostgreSQL
  participant N as notifier
  I->>A: md.kline.closed (market, timeframe, open_time, repaired)
  A->>DB: baca ≥ 500 candle terakhir (cache in-memory per market/timeframe)
  A->>A: indikator → pola → konteks (S/R, tren, volume, RSI, MACD, EMA, ATR, MTF)
  A->>DB: INSERT ta_signals (unik per market, timeframe, open_time, nama, versi)
  opt aset dipegang pengguna
    A->>A: valuasi → gerbang data → cek 10 pertanyaan → level risiko → skenario cut-loss
    A->>DB: INSERT portfolio_alerts bila level/skenario berubah
    A->>N: risk.level_changed (P0/P1/P2 sesuai level)
  end
  opt aset di universe
    A->>A: scanner peluang → nilai bukti A–D → anti-FOMO
    A->>DB: INSERT opportunities + paper_trades (grade A/B)
    A->>N: opportunity.report (P2 untuk A/B; C/D hanya ke laporan harian)
  end
  A->>N: market.move (detektor lama, masuk korelasi per aset)
```

- Konfirmasi timeframe di atas hanya memakai candle HTF yang sudah close setelah candle LTF (perbaikan R3).
- Event `intel.news_confirmed` yang menyebut aset yang dipegang juga memicu evaluasi risiko di luar jadwal
  candle.

## 8. Berita

```mermaid
flowchart TD
  F[feeds.yaml: RSS resmi & media, interval per sumber] --> FETCH[ambil dengan ETag/If-Modified-Since]
  G[GDELT DOC API, ≥ 5 s antar-request] --> FETCH
  FETCH --> NORM[normalisasi: URL kanonik, waktu terbit UTC, bahasa]
  NORM --> DEDUP{sudah ada? URL / judul mirip}
  DEDUP -- ya --> CL[tambah ke cluster + hitung konfirmasi]
  DEDUP -- tidak --> RULE[aturan: kategori, aset, sumber resmi?]
  RULE --> LLM{perlu Gemini? anggaran tersisa?}
  LLM -- ya --> GEM[batch 20–30 judul, JSON schema] --> ASSESS
  LLM -- tidak --> ASSESS[sentimen + kelas dampak]
  CL --> CONF{terkonfirmasi? 1 resmi atau 2 publisher independen}
  ASSESS --> CONF
  CONF --> PRICE[reaksi harga aset terkait: −15m, +15m, +1h, +4h]
  PRICE --> ROUTE{prioritas}
  ROUTE -- kritis + terkonfirmasi + menyentuh aset/exchange pengguna --> P0[news.critical P0]
  ROUTE -- penting --> P2[digest P2]
  ROUTE -- lainnya --> P3[laporan harian P3]
```

Berita yang belum terkonfirmasi tidak pernah menjadi P0. Bila isinya serius (misalnya kabar exchange yang
dipakai pengguna diretas), berita itu masuk P2 dengan label "BELUM TERKONFIRMASI, jangan bertindak hanya
berdasarkan ini", lalu naik ke P0 begitu terkonfirmasi. Detail tujuh langkah ada di
[`AGENT_DESIGN.md` §4](AGENT_DESIGN.md#4-news-agent).

## 9. Komunitas

Jetstream (Bluesky) dibaca terus lewat satu koneksi WebSocket dengan filter `app.bsky.feed.post`. Mention per
aset dihitung per 15 menit dan dibandingkan dengan baseline 7 hari. Fear & Greed diambil sekali per hari.
Hasilnya hanya masuk korelasi dan digest; komunitas sendirian tidak pernah memicu P0/P1.

## 10. Discovery universe

Setiap hari pukul 06:30 WIB, `ingestor` mengambil `exchangeInfo` dan `ticker/24hr` Binance serta
`ticker_all` Indodax, menerapkan filter (stablecoin/aset berpatok, token saham, umur listing ≥ 30 hari,
volume ≥ US$10 juta, spread), lalu menyimpan peringkat ke `universe_snapshots`. Watchlist pasar =
aset yang dipegang + watchlist pengguna + `UNIVERSE_TOP_N` teratas. Perubahan dibaca ulang oleh `ingestor`
dan `analysis` dalam ≤ 60 detik tanpa restart.

## 11. Laporan terjadwal dan digest

| Jadwal (WIB) | Isi | Prioritas |
|---|---|---|
| 07:00 | C. Laporan portofolio harian | P2 (di luar jam tenang 23:00–06:00) |
| 07:05 | E. Laporan kesehatan sistem (terpisah dari analisis) | P3 |
| tiap 60 menit di luar jam tenang | Digest P2 yang tertahan (peluang, berita penting, risiko WATCH/ELEVATED) | P2 |
| 07:00 (di dalam laporan C) | Ringkasan P3: anomali volume, komunitas, berita minor, setup belum tervalidasi | P3 |

## 12. Validasi dan paper trading

- Paper trade dibuat otomatis untuk laporan peluang grade A/B: fill virtual di open candle berikutnya +
  slippage, keluar di level invalidasi atau setelah horizon tetap. Tidak ada panggilan API order.
- `python -m app.cli research ...` (mingguan, Minggu 02:00 WIB, prioritas proses rendah): backfill
  data.binance.vision dengan checksum, event study per versi detektor, hasil ke `signal_stats`.
- Pesan hanya boleh mengutip statistik dari `signal_stats` yang lolos aturan klaim.

## 13. Backup

`backup` menjalankan `pg_dump` setiap hari pukul 03:00 WIB (data penting) dan setiap Minggu (penuh), sebelum
setiap migrasi, dan sebelum portfolio memory pertama kali diaktifkan. Detail di
[`DATABASE_DESIGN.md` §9](DATABASE_DESIGN.md#9-backup-dan-restore).

## 14. Kunci idempotensi

| Objek | Kunci |
|---|---|
| Update Telegram | `telegram_updates.update_id` (unik) |
| Transaksi | `portfolio_transactions.idempotency_key` = `tg:<update_id>` atau `pa:<pending_action_id>` |
| Notifikasi | `notifications.dedupe_key` dalam jendela waktu per jenis |
| Sinyal TA | (`market_id`, `timeframe`, `open_time`, `name`, `detector_version`) |
| Berita | `news_items.url_canonical` + cluster judul |
| Snapshot | (`portfolio_id`, `taken_at`, `kind`) |

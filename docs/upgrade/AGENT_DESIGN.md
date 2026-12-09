# Rancangan Agen (Phase 4)

Tanggal: 9 Desember 2026 · Status: disetujui pengguna 9 Des 2026 ("setuju semua")

"Agen" di sini adalah modul Python deterministik dengan masukan, keluaran, dan aturan yang tertulis, bukan
LLM yang mengambil keputusan sendiri (keputusan A2 di [`SYSTEM_ARCHITECTURE.md`](SYSTEM_ARCHITECTURE.md)).
Setiap aturan punya versi (`rules_version`, `detector_version`) supaya hasilnya bisa diaudit dan divalidasi.
Semua ambang di bawah adalah default versi 1 dan bisa diubah setelah validasi.

## 1. Peta agen

| Agen | Service | Pemicu | Keluaran utama |
|---|---|---|---|
| Market | `ingestor` | stream WS, polling, jadwal harian | candle, order book, `fx_rates`, `universe_snapshots`, fitur mikrostruktur |
| Technical Analysis | `analysis` | `md.kline.closed` | `ta_signals` (indikator, pola, konteks, S/R, regime) |
| News | `intel` | polling feed, GDELT | `news_items`, `intel.events` |
| Community | `intel` | Jetstream, jadwal harian | `community_metrics`, `intel.events` |
| Portfolio | `bot` (ledger), `analysis` (valuasi) | perintah Telegram, candle, jadwal | ledger, posisi, `portfolio_snapshots` |
| Risk | `analysis` | candle aset yang dipegang, transaksi, berita terkonfirmasi | `portfolio_alerts`, request P0–P2 |
| Research Validation | CLI terjadwal + `analysis` | mingguan, setelah horizon sinyal | `signal_stats`, `signal_outcomes`, `paper_trades` |
| Telegram Reporting | `notifier` | request, jadwal | teks template A–E, digest |
| Notification Orchestrator | `notifier` | `alerts.outbox` | pesan terkirim / ditahan / digabung, dengan alasan |

## 2. Market Agent

- Data yang sudah ada tetap: candle Binance (WS `data-stream.binance.vision`), order book, Indodax IDR 5 aset,
  cek silang OKX/CoinGecko.
- Tambahan:
  - Binance: pasangan IDR (BTC, ETH, BNB, XRP, SOL, USDT, USDC) dan `USDTIDR` lewat WS yang sama.
  - Indodax: `ticker_all` tiap 60 detik (satu request untuk semua pair, jauh di bawah batas 180/menit) dan
    `usdtidr`.
  - JISDOR Bank Indonesia sekali per hari kerja.
- Universe harian 06:30 WIB:
  1. Ambil semua pasangan USDT berstatus `TRADING`.
  2. Buang stablecoin dan aset berpatok (USDC, FDUSD, TUSD, USD1, EUR, PAXG, XAUT, ...), token saham
     (misalnya `NVDABUSDT`; daftar dirawat di `config/`), dan pasangan yang umurnya < 30 hari.
  3. Wajib volume 24 jam ≥ US$10 juta dan spread ≤ 10 bps.
  4. Ambil `UNIVERSE_TOP_N` teratas menurut volume. Aset yang dipegang dan watchlist pengguna selalu ikut.
- Fitur mikrostruktur per candle/snapshot:
  - spread (bps);
  - depth ±1% dan ±2%;
  - imbalance `(bid − ask) / (bid + ask)` pada depth 1%;
  - rasio taker-buy `taker_buy_quote / quote_volume` dari candle;
  - kekuatan relatif terhadap BTC (selisih return 1 jam/24 jam);
  - volatilitas realisasi.
- Kualitas data: umur tiap harga, celah candle, hasil cek silang, dan selisih Indodax vs Binance × USDT/IDR.
  Selisih > 1,5% ditandai "selisih venue tidak biasa" dan tidak dipakai sebagai sinyal sendirian.

## 3. Technical Analysis Agent

**Timeframe**: pola di 5m, 15m, 1h, 4h. 1m hanya untuk mikrostruktur. 1d untuk pivot dan regime.

**Indikator** (numpy, konvensi TA-Lib, diuji terhadap TA-Lib di test):

- RSI14, MACD(12,26,9), EMA20/50/200, ATR14, Bollinger(20,2), ADX14;
- rasio volume terhadap median 20 candle, rasio taker-buy, volatilitas realisasi.

Warm-up: RSI/MACD/ATR baru dipakai setelah ≥ 150 candle, EMA200 setelah ≥ 500 candle. Di bawah itu nilai
ditandai "belum stabil" dan tidak boleh memicu peringatan (hasil Phase 2 §4.3).

**Pola**:

- 16 bentuk dasar wajib identik dengan TA-Lib pada dataset uji: Doji, Spinning Top, Hammer, Hanging Man,
  Inverted Hammer, Shooting Star, Bullish/Bearish Engulfing, Piercing Line, Dark Cloud Cover,
  Morning/Evening Star, Three White Soldiers, Three Black Crows, Rising/Falling Three Methods.
- 4 pola definisi sendiri:
  - Inside Bar: range di dalam range candle sebelumnya.
  - Outside Bar: range menutupi range candle sebelumnya.
  - Tweezer Bottom/Top: low/high dua candle berwarna berlawanan sama dalam toleransi 0,05 × rata-rata range
    5 candle.

**Tren sebelumnya** (TA-Lib tidak memeriksanya):

- Rumus: `slope = (EMA20[t−1] − EMA20[t−6]) / ATR14[t−1]`.
- Turun bila ≤ −0,5, naik bila ≥ +0,5, selain itu datar.
- Pola pembalikan bullish wajib didahului tren turun, pola bearish wajib didahului tren naik.
- Pola lanjutan (Three Methods) wajib searah tren.
- Doji, Spinning Top, Inside Bar, dan Outside Bar netral; hanya dipakai sebagai konteks.

**Cek konteks per pola** (masing-masing lulus/gagal dengan nilai; disimpan di `ta_signals.context`):

| # | Cek | Bullish (bearish kebalikannya) |
|---|---|---|
| 1 | Dekat S/R | ≤ 0,5 × ATR dari support |
| 2 | Tren sebelumnya | sesuai syarat pola |
| 3 | Volume | ≥ 1,5 × median 20 candle |
| 4 | RSI | ≤ 40, atau naik dari < 35 |
| 5 | MACD | histogram naik |
| 6 | EMA | harga dekat/di bawah EMA50 untuk pembalikan; EMA20 > EMA50 untuk lanjutan |
| 7 | Ukuran | body ≥ 0,5 × ATR (pola engulfing/piercing/star) |
| 8 | Multi-timeframe | candle timeframe di atas yang **sudah close setelah** candle pola tidak berlawanan arah (perbaikan R3) |
| 9 | Regime | persentil ATR% 90 hari < 95 (bukan pasar kacau) |

**Support/resistance**:

- Swing high/low fractal 5 candle di 15m, 1h, dan 4h.
- Level yang berjarak < 0,25 × ATR(1h) digabung. Kekuatan level = jumlah sentuhan, dibobot umur.
- Ditambah pivot klasik dari candle harian sebelumnya.
- Keluaran: support dan resistance terdekat beserta jarak dalam ATR.

**Regime**:

- Tren naik: ADX ≥ 25 dan EMA20 > EMA50. Tren turun: ADX ≥ 25 dan EMA20 < EMA50.
- Range: ADX < 20.
- Volatil tinggi: persentil ATR% ≥ 90.

**Keluaran**: `ta_signals` dengan `shadow = true` sampai versi detektor punya statistik. Agen ini tidak
pernah mengirim pesan sendiri. Hasilnya dipakai oleh Risk, scanner peluang, dan korelasi orchestrator.

## 4. News Agent

Tujuh langkah wajib per berita:

| Langkah | Cara |
|---|---|
| 1. Sumber asli | URL kanonik; berita agregator (Google News) ditelusuri ke publisher; tier sumber dari `news_sources` |
| 2. Waktu terbit | `published_at` dari feed (UTC) + `first_seen_at`; selisih keduanya dicatat |
| 3. Aset terdampak | kamus simbol/nama/alias + nama exchange (Binance, Indodax, Ajaib, Tether); Gemini boleh menambah, tidak boleh menghapus |
| 4. Sentimen | aturan kata kunci; Gemini batch untuk judul yang tidak tertangkap aturan |
| 5. Dampak | tabel kelas dampak di bawah |
| 6. Bandingkan dengan harga | return aset terkait −15m, +15m, +1h, +4h dari waktu terbit, plus rasio volume; bila harga sudah bergerak sebelum terbit, ditulis "harga bergerak sebelum berita" |
| 7. Konfirmasi independen | 1 sumber resmi (regulator, bank sentral, exchange terkait, penerbit stablecoin) atau ≥ 2 publisher dengan `owner_group` berbeda yang tidak saling mengutip |

Kelas dampak (aturan deterministik dulu; LLM hanya memperhalus sentimen):

| Kelas | Contoh kategori | Syarat tambahan |
|---|---|---|
| VERY NEGATIVE | exchange yang dipakai pengguna (Ajaib, Indodax) atau Binance diretas/insolven/menghentikan penarikan; depeg USDT > 2%; larangan perdagangan kripto di Indonesia; exploit besar pada aset yang dipegang | sumber resmi atau terkonfirmasi; tidak bisa diberikan oleh LLM saja |
| NEGATIVE | penegakan hukum terhadap exchange/token besar; delisting aset yang dipegang; data inflasi/FOMC lebih hawkish dari perkiraan; sanksi baru | - |
| NEUTRAL | laporan rutin, opini, rangkuman pasar | - |
| POSITIVE | arus masuk ETF, kejelasan regulasi, adopsi institusi, listing aset yang dipegang di exchange besar | - |
| VERY POSITIVE | persetujuan regulasi besar yang langsung menyangkut aset yang dipegang | sumber resmi; tidak bisa diberikan oleh LLM saja |
| UNCERTAIN | laporan saling bertentangan, rumor, satu sumber tanpa konfirmasi | default untuk yang belum terkonfirmasi |

Kategori yang dipantau: Fed dan suku bunga, inflasi, USD, bank sentral lain (termasuk BI), saham, kalender
ekonomi, politik/geopolitik, regulasi (termasuk OJK), sanksi, ETF, exchange, insolvensi, exploit, gangguan
layanan, adopsi, penegakan hukum. Token unlock dan whale ditandai "tidak dipantau" sampai ada sumber gratis.

Prioritas:

- P0 (template D) hanya bila terkonfirmasi, kelas VERY NEGATIVE/VERY POSITIVE, dan menyentuh aset yang
  dipegang, exchange yang dipakai pengguna, atau USDT.
- Penting tetapi belum terkonfirmasi → P2 dengan label "BELUM TERKONFIRMASI".
- Lainnya → laporan harian.

Polling: sumber resmi dan kripto tiap 2–5 menit (pakai `ETag`/`If-Modified-Since`), makro tiap 10 menit,
GDELT tiap 15 menit dengan jeda ≥ 5 detik antar-request.

## 5. Community Agent

- Fear & Greed (alternative.me) sekali sehari; perubahan terhadap 7 hari.
- Bluesky Jetstream: mention per aset (cashtag, simbol, nama) per 15 menit, jumlah penulis unik, z-score
  terhadap baseline 7 hari pada jam yang sama.
- Filter spam:
  - buang teks yang sama persis;
  - buang penulis yang menyebut aset > 10 kali per jam;
  - buang post yang hanya berisi link.
- Kemampuan mendeteksi influencer dan hype terkoordinasi terbatas pada data Bluesky dan ditulis apa adanya.
- Divergensi:
  - mention melonjak (z ≥ 3) tanpa gerak harga → "perhatian naik tanpa konfirmasi harga" (waspada FOMO);
  - harga bergerak ≥ 2 × ATR tanpa lonjakan mention → "gerak tanpa perhatian sosial".
- Hanya untuk korelasi dan laporan harian. Komunitas sendirian tidak pernah menjadi P0/P1. Phase 2
  mengukur hanya ±5,8 mention BTC/ETH/crypto per menit di Jetstream, jadi sinyalnya tipis.

## 6. Portfolio Agent

- Ledger, kelengkapan, dan rata-rata tertimbang mengikuti
  [`DATABASE_DESIGN.md` §4](DATABASE_DESIGN.md#4-aturan-akuntansi).
- Valuasi memakai urutan referensi `IDX` → `BIDR` → `BUSD` ([`DATA_FLOW.md` §6](DATA_FLOW.md#6-harga-referensi-dan-valuasi)).
- Snapshot tiap jam, saat laporan harian, setiap transaksi, dan saat `/portfolio`.
- Rekonsiliasi harian 02:30 WIB: semua posisi dibangun ulang dari ledger. Hasil yang berbeda dari cache dicatat
  sebagai alert sistem P1, dan cache diperbaiki.
- Portofolio simulasi memakai aturan yang sama tetapi tidak pernah dijumlahkan dengan portofolio utama.

## 7. Risk Agent

### 7.1 Gerbang data (sebelum pertanyaan apa pun)

1. Harga referensi utama berumur ≤ 180 detik.
2. Referensi yang tersedia saling cocok dalam 1,5%.
3. Indikator sudah melewati warm-up.

Bila gagal: level `INSUFFICIENT` ("BELUM CUKUP BUKTI") dengan daftar data yang kurang. Tidak ada peringatan
penurunan.

### 7.2 Cek 10 pertanyaan (`risk_rules v1`)

Setiap jawaban: **ya** (bukti negatif), **tidak**, atau **tidak diketahui**.

| # | Pertanyaan | "Ya" bila |
|---|---|---|
| 1 | Penurunan terkonfirmasi candle yang sudah close? | close 1h < close sebelumnya − 0,5 × ATR(1h) |
| 2 | Support penting tembus? | close 1h < support terdekat − 0,25 × ATR(1h) |
| 3 | Di luar noise normal? | turun ≥ 2 × ATR(1h) dalam 4 jam, atau z EWMA ≤ −3 |
| 4 | Volume dan tekanan jual mendukung? | volume ≥ 1,5 × median 20 dan rasio taker-sell ≥ 55% |
| 5 | Timeframe lebih tinggi ikut melemah? | close 4h < EMA50(4h), atau EMA20(4h) < EMA50(4h) dan menurun |
| 6 | Aset lebih lemah dari pasar? | return 24 jam − return BTC 24 jam ≤ −2 poin persen (untuk BTC: dibanding median universe) |
| 7 | Pasar keseluruhan risk-off? | BTC 24 jam ≤ −3%, atau ≥ 70% universe turun > 2%, atau Fear & Greed ≤ 25 dan turun |
| 8 | Ada berita negatif terverifikasi yang relevan? | berita terkonfirmasi NEGATIVE/VERY NEGATIVE tentang aset atau exchange pengguna dalam 24 jam; tidak diketahui bila `intel` mati |
| 9 | Likuiditas memburuk? | spread ≥ 2 × median 7 hari, atau depth 1% ≤ 50% median 7 hari |
| 10 | Dampaknya ke posisi besar? | rugi belum terealisasi ≥ 5% dari modal posisi, atau posisi ≥ 30% modal portofolio dengan rugi ≥ 3%, atau harga ≤ 1 × ATR(1h) di atas level Bearish; tidak diketahui bila kuantitas belum diisi |

Daftar ini usulan. Bila pengguna punya daftar 10 pertanyaan sendiri dari prompt awal, daftar itu yang dipakai.

### 7.3 Level risiko

| Jumlah "ya" | Level |
|---|---|
| ≥ 4 jawaban "tidak diketahui" | INSUFFICIENT (belum cukup bukti) |
| 0–2 | NORMAL |
| 3–4 | WATCH |
| 5–6 | ELEVATED RISK |
| 7–8 | HIGH RISK |
| 9–10 | CRITICAL RISK |

Aturan tambahan:

- Close 1h di bawah level Bearish → minimal HIGH.
- Close di bawah level Severe, atau berita VERY NEGATIVE terkonfirmasi tentang exchange pengguna/USDT
  → CRITICAL.
- Histeresis: level naik langsung; level turun satu tingkat setelah dua evaluasi 1h berturut-turut di bawah
  ambang.
- *No blind holding*: HIGH/CRITICAL yang bertahan ≥ 24 jam tanpa catatan keputusan (`/catat`) memicu
  pengingat P2 sekali per hari.

### 7.4 Skenario cut-loss (`scenario_rules v1`)

Masukan: harga `P` (referensi utama), `ATR` = ATR14(1h), `ATR4` = ATR14(4h), `σd` = deviasi standar return
harian 30 hari, `S1`/`S2` = support terdekat dan berikutnya (≥ 2 sentuhan), `R1` = resistance terdekat,
`Q` dan `C` posisi, biaya keluar `f + t + s` (asumsi fee, pajak 0,21%, asumsi slippage), dan depth order book.

| Skenario | Level harga |
|---|---|
| Normal | `max(S1, P − 1 × ATR4)` |
| Bearish (level evaluasi cut-loss) | `S1 − 0,5 × ATR` |
| Severe | `min(S2, P × e^(−3σd))` |
| Recovery | titik impas `C / (Q × (1 − f − t − s))`, ditambah `R1` |

- Tanpa support terverifikasi: Normal = `P − 1 × ATR4`, Bearish = `P − 2 × ATR4`, dengan label "tanpa
  support terverifikasi".
- Setiap skenario menampilkan:
  - harga dan persen dari `P`;
  - P/L setelah biaya keluar `Q × L × (1 − f − t − s) − C`;
  - drawdown terhadap modal posisi dan porsi terhadap portofolio;
  - jarak dalam ATR;
  - asumsi yang dipakai;
  - sumber level (S/R, sentuhan, umur data).
- Bila `Q × L` > 20% depth 1%, pesan menambahkan "slippage bisa jauh lebih besar".
- Kalimat wajib: level bukan jaminan harga eksekusi; harga bisa melompat; sistem tidak memasang order.

Pemicu alert HIGH PRIORITY:

- Level naik ke HIGH atau CRITICAL.
- Close 1h menembus level Bearish.
- Level Bearish tinggal ≤ 0,5 × ATR dari harga saat level ELEVATED.

*No panic sell*: pesan menyajikan keputusan yang perlu diambil dan skenario Recovery, tidak pernah berisi
perintah "JUAL SEKARANG".

## 8. Research Validation Agent

**Aturan klaim** (wajib sebelum angka akurasi apa pun muncul di pesan):

1. n out-of-sample ≥ 100.
2. Lolos koreksi Benjamini–Hochberg q ≤ 0,05 di antara semua uji dalam satu run.
3. Biaya sudah dihitung (default fee 0,30% × 2 + pajak 0,21% + slippage 0,10% × 2).
4. Arah hasil sama di in-sample dan out-of-sample.

**Grade bukti** (untuk laporan peluang):

| Grade | Syarat |
|---|---|
| A | lolos aturan klaim, batas bawah Wilson hit rate > baseline + 2 poin, rata-rata bersih > 0 |
| B | lolos aturan klaim, rata-rata bersih > 0 |
| C | n OOS ≥ 30, belum lolos aturan klaim ("belum tervalidasi") |
| D | n < 30 atau belum ada statistik |

**Proses**:

- Backfill data.binance.vision dengan verifikasi checksum. `dataset_hash` = SHA-256 dari daftar checksum
  file + versi kode.
- Event study per (pola, timeframe, versi): entry di open candle berikutnya + slippage, horizon tetap,
  MAE/MFE, interval Wilson.
- Walk-forward 3 bulan latih → 1 bulan uji, bergulir.
- Pemantauan live: `signal_outcomes` diisi setelah horizon lewat. Bila rata-rata bersih live 3 bulan
  menjadi negatif dengan n ≥ 100, grade diturunkan.
- Alert penurunan P1 dievaluasi setelah 4 jam (apakah turun lanjut ≥ 1 × ATR). Presisinya dilaporkan
  mingguan dan dipakai untuk menyetel ambang versi berikutnya.
- Paper trading: otomatis untuk peluang grade A/B; transaksi manual pengguna dibandingkan dengan fill virtual
  (selisih dalam bps).
- Jadwal: Minggu 02:00 WIB dengan prioritas proses rendah; bisa juga dijalankan di PC dev.

## 9. Telegram Reporting Agent

- Merender template A–E dan balasan perintah dari data terstruktur
  ([`TELEGRAM_COMMAND_DESIGN.md`](TELEGRAM_COMMAND_DESIGN.md)).
- Tidak pernah menghitung atau menebak angka. Nilai kosong ditulis "belum diketahui".
- Setiap template punya versi dan golden test.
- Tanpa LLM di versi pertama.

## 10. Notification Orchestrator

| Prioritas | Contoh | Pengiriman | Jam tenang 23:00–06:00 | Anggaran | Dedupe / cooldown | Kedaluwarsa |
|---|---|---|---|---|---|---|
| P0 CRITICAL | risiko CRITICAL; berita kritis terkonfirmasi | segera, bersuara | tetap dikirim | tanpa batas | dedupe 6 jam per kunci | berita 6 jam; risiko 30 menit lalu dihitung ulang |
| P1 HIGH | risiko HIGH, tembus level Bearish, gerak besar aset yang dipegang, gangguan sistem | segera | tetap dikirim untuk aset yang dipegang dan sistem | 6/jam | cooldown 30 menit per (aset, jenis) | 30 menit |
| P2 MEDIUM | peluang A/B, WATCH/ELEVATED, berita penting belum terkonfirmasi, gerak aset yang tidak dipegang | digest per jam, tanpa suara | ditahan sampai 06:00 | 4/jam | dedupe 2 jam | 2 jam (peluang: `expires_at`) |
| P3 INFO | anomali volume, komunitas, berita minor, setup belum tervalidasi, pemulihan sistem | laporan C atau E | - | - | dedupe 24 jam | 24 jam |
| Balasan perintah | semua perintah | segera, jalur sendiri | tidak berlaku | tidak berlaku | `reply:<update_id>` | 15 menit |

Mekanisme, diproses berurutan untuk setiap request:

1. **Validasi**: request v1 dipetakan ke prioritas menurut jenisnya; versi detektor yang masih shadow
   dicatat lalu ditahan (`shadow`).
2. **Dedupe**: `dedupe_key` yang sama dalam jendela → ditahan (`duplicate`).
3. **Kesadaran kepemilikan**: gerak pasar pada aset yang dipegang naik dari P2 ke P1.
4. **Korelasi**: request dengan `group_key` sama dalam jendela (P1: 5 menit, P2: 60 menit) digabung menjadi
   satu pesan berisi semua bukti. Settle per kelompok, bukan per alert (perbaikan R1). Satu pergerakan
   lintas timeframe menjadi satu pesan (perbaikan R4).
5. **Eskalasi**: pesan lanjutan untuk kelompok yang sama hanya bila level lebih tinggi dari pesan terakhir
   yang **benar-benar terkirim** (perbaikan R8).
6. **Jam tenang dan anggaran**: P2/P3 ditahan; P1 yang melewati anggaran digabung ke pesan P1 berikutnya.
   P0 dan P1 tidak pernah dibuang diam-diam.
7. **Kedaluwarsa**: lewat `expires_at` → `expired`.
8. **Antrean kirim**: P0 → balasan perintah → P1 → P2, dengan rate limit Telegram yang sudah ada
   (±1 pesan/detik per chat).
9. **Audit**: setiap request tersimpan di `notifications` dengan status akhir dan alasannya. Ringkasannya
   masuk laporan E.

## 11. Aturan pemakaian LLM

| Keperluan | Default | Isi yang dikirim | Batas |
|---|---|---|---|
| Klasifikasi berita | aktif | judul + ringkasan berita publik, batch 20–30 | bagian dari 300 request/hari, 10/menit |
| Kalimat bebas | **mati** (pengguna setuju) | teks pesan itu saja, tanpa data portofolio atau ID pengguna | sama |
| Ringkasan laporan | mati | - | - |

- Model `gemini-3.5-flash-lite` dengan id eksplisit, `temperature=0`, `responseSchema` JSON dengan enum,
  `thinkingLevel=minimal`.
- Output divalidasi pydantic. Output yang tidak valid diperlakukan sebagai "tidak ada jawaban LLM".
- LLM tidak bisa memberi kelas VERY_*, tidak bisa memicu P0, dan tidak bisa membuat transaksi tanpa
  konfirmasi pengguna.
- Teks dari luar diperlakukan sebagai data, tidak pernah sebagai instruksi.
- `llm_calls` mencatat jumlah, token, dan status, tanpa isi prompt.

## 12. Keputusan yang dibutuhkan

Disetujui 9 Des 2026: daftar 10 pertanyaan v1, pemetaan level, dan P1 aset yang dipegang tetap dikirim saat
jam tenang.

1. Daftar 10 pertanyaan dan ambangnya (§7.2): setuju, atau ganti dengan daftar Anda sendiri.
2. Pemetaan jumlah "ya" ke level risiko (§7.3).
3. P1 untuk aset yang dipegang tetap dikirim saat jam tenang (usulan: ya).

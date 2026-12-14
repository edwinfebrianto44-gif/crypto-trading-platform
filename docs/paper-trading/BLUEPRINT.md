# Blueprint: validasi paper trading 30 hari

Tanggal: 14 Desember 2026 · Status: disetujui pengguna 14 Des 2026 ("ya saya setuju semua"); dibangun di PC dev ([`IMPLEMENTATION_PLAN.md`](IMPLEMENTATION_PLAN.md#status))

Semua transaksi di dokumen ini adalah paper trading dengan uang virtual. Sistem tidak terhubung ke API order exchange
mana pun dan tidak memakai API key exchange. Dasar: [`AUDIT.md`](AUDIT.md). Urutan kerja:
[`IMPLEMENTATION_PLAN.md`](IMPLEMENTATION_PLAN.md).

## 1. Tujuan dan batas bukti

Uji ini menilai apakah sistem:
- mengambil data dengan benar;
- menganalisis secara konsisten;
- mencatat setiap keputusan sehingga bisa diulang;
- mengelola risiko;
- tetap stabil selama 30 hari.

Untung atau rugi simulasi dilaporkan, tetapi tidak menentukan status kesiapan (§10).

Yang tidak bisa dibuktikan dalam 30 hari:

- Keunggulan strategi. Dengan 5 aset dan sedikit transaksi per aset, win rate hampir tidak bisa diukur. Contoh: 5 menang
  dari 10 transaksi memberi interval Wilson 95% sebesar 24%–76%.
- Sharpe ratio. Dari 30 return harian, galat baku Sharpe tahunan sekitar 3,5 (√(365/30); Lo, "The Statistics of
  Sharpe Ratios", 2002). Jadi Sharpe 2 tidak bisa dibedakan dari 0.
- Kinerja di kondisi pasar lain. Uji dimulai saat Fear & Greed bernilai 6 (Extreme Fear, 14 Des 2026).

Karena itu, bila semua berjalan benar, hasil yang paling mungkin adalah CONDITIONALLY READY FOR FURTHER PAPER TESTING.

## 2. Arsitektur

```
ingestor ── candle Binance 1m–1d (5 aset), USDTIDR 1m (baru), candle Indodax IDR, order book
   │
   ▼
TimescaleDB ──► service paper (baru)
                  ├─ fitur: indikator, struktur, pola dengan konteks, multi-timeframe
                  ├─ strategi risk_overlay_v1 (dibekukan) → keputusan, termasuk HOLD
                  ├─ fill simulasi → akun utama, benchmark, pembanding
                  ├─ nilai per jam, metrik, pemeriksaan harian (replay)
                  └─ laporan → alerts.outbox → notifier → Telegram
news (diperluas) ── berita berkategori, Fear & Greed, komunitas → tabel (mode observasi)
```

Modul observasi (berita, sentimen, risiko, pola candle) masuk laporan dan dinilai, tetapi tidak mengubah keputusan
strategi v1.

| Bagian | Isi | Dipakai ulang dari |
|---|---|---|
| `app/paper/config.py` | konfigurasi run, JSON kanonik, hash | - |
| `app/paper/universe.py` | pemilihan 5 aset | konektor Binance, CoinGecko, Indodax |
| `app/paper/prices.py` | harga titik waktu (hanya data yang sudah ada pada waktu itu) | repositori candle |
| `app/paper/accounts.py` | kas, kuantitas, fill, biaya | `CostModel` `ajaib_assumed_v1` (`app/ta/paper.py`), `rebuild` (`app/portfolio/ledger.py`) |
| `app/paper/features.py` | fitur per aset dan timeframe | `app/ta/indicators.py` (ditambah SMA, MACD, Bollinger, ATR), detektor volume (`app/analysis/detectors.py`) |
| `app/paper/strategy.py` | `risk_overlay_v1` sebagai fungsi murni | - |
| `app/paper/engine.py` | loop keputusan, catch-up, idempotensi | pola `app/ta/live.py` |
| `app/paper/metrics.py`, `report.py` | metrik, laporan harian, mingguan, dan akhir | `app/research/stats.py` |
| `app/services/paper.py` | service, heartbeat, watchdog | runtime service yang ada |
| ingestor | loop `USDTIDR` 1m | `CandleSync` (`app/market/sync.py`) |

Service `paper` dipisah dari `analysis` (batas memori 256 MB). Gangguan atau deploy di satu service tidak mengganggu
yang lain, dan "proses paper trading berhenti" punya heartbeat sendiri.

## 3. Run dan pembekuan

Satu baris `paper_runs` per uji. Sebelum T0, konfigurasi dibekukan: disimpan sebagai JSON kanonik beserta SHA-256-nya,
bersama SHA-256 kode strategi dan fitur. Yang dibekukan:
- daftar aset, modal, dan alokasi;
- model biaya, sumber harga, dan aturan fill;
- jadwal keputusan, aturan dan parameter strategi;
- benchmark, definisi metrik, dan kriteria status.

Aturan selama uji:

- Service `paper` menolak mengambil keputusan bila hash kode atau konfigurasi berbeda dari yang dibekukan. Keputusan itu
  dicatat sebagai `skip`, dan alert sistem dikirim. Deploy lain tetap boleh, misalnya berita, laporan, atau perbaikan
  bug di luar strategi.
- Strategi hanya bisa diubah lewat prosedur. Perubahan kode dicatat di `paper_events` (jenis `code_accepted`)
  dengan hash lama dan baru, alasan, waktu berlaku (hanya ke depan), dan persetujuan Anda. Hasil lama tidak
  diubah, dan setiap keputusan menyimpan hash kode yang dipakainya.
- Backtest dijalankan dengan `paper-backtest` dan menghasilkan laporan sendiri berlabel BACKTEST. Hasilnya
  tidak masuk tabel uji forward.

## 4. Pemilihan 5 aset

Pemilihan dijalankan otomatis di laptop 24 jam sebelum T0, karena laptop bisa mengakses CoinGecko dan Indodax. Hasilnya
langsung dibekukan.

1. Ambil 60 aset teratas menurut market cap dari CoinGecko `/coins/markets`.
2. Keluarkan anggota kategori CoinGecko: stablecoin, wrapped, liquid staking dan restaking, bridged, dan tokenized
   (saham, emas, produk). ID kategori diperiksa dulu dari laptop.
3. Syarat lolos:
   - pasangan Binance `<ASET>USDT` aktif dengan volume 24 jam ≥ US$10 juta (ambang keputusan #6 rencana upgrade);
   - pasangan IDR di Indodax ada;
   - histori candle harian Binance ≥ 365 hari sebelum T0.
4. Ambil 5 teratas menurut market cap yang lolos.

Respons mentah setiap sumber disimpan beserta hash-nya, jadi pemilihan bisa diperiksa ulang. Bila satu sumber tidak bisa
diakses, pemilihan ditunda dan diulang. Tidak ada yang ditebak.

Bila hasilnya bukan BTC, ETH, SOL, BNB, dan XRP:
- portofolio memakai hasil data;
- benchmark §9 tetap memakai kelima aset yang disebut brief, ditambah benchmark sama bobot dari 5 aset terpilih;
- aset baru masuk watchlist dan historinya diisi sebelum T0.

## 5. Harga, fill, dan biaya

- **Harga simulasi (BUSD):** open candle 1m Binance `<ASET>USDT` × open candle 1m `USDTIDR` pada menit yang sama.
  Alasannya:
  - data Binance paling lengkap (WebSocket dan perbaikan celah);
  - analisis memakai data yang sama.

  Harga Indodax IDR disimpan sebagai pembanding, dan selisihnya dilaporkan.
- **Waktu fill:** keputusan diambil saat candle tutup (waktu t). Fill memakai open candle 1m pertama yang dimulai setelah
  keputusan selesai diproses.
  - Bila sistem mati dan keputusan baru diproses belakangan, fill memakai harga saat diproses, bukan harga di waktu t.
    Keputusan itu ditandai terlambat. Jadi gangguan sistem tetap ada ongkosnya, seperti di dunia nyata.
  - Bila tidak ada harga dalam 60 menit setelah keputusan, fill dibatalkan (`skip`) dan dicatat sebagai insiden.
- **Biaya:** `ajaib_assumed_v1`, sama dengan backtest sinyal dan valuasi portofolio.

| Sisi | Harga per unit |
|---|---|
| Beli | harga × (1 + 0,10% slippage) × (1 + 0,30% fee) |
| Jual | harga × (1 − 0,10% slippage) × (1 − 0,30% fee − 0,21% PPh) |

- Contoh: beli Rp100.000 lalu jual di harga yang sama menghasilkan Rp98.994,23 (rugi 1,006%). Nilai bruto,
  fee, dan pajak dibulatkan ke sen satu per satu, jadi hasilnya 1 sen di bawah rumus tertutup.
- Fee, pajak, dan slippage disimpan dalam rupiah di setiap fill.
- Angka disimpan dengan `Decimal`: rupiah 2 desimal, kuantitas 18 desimal.
- Ukuran order minimum Ajaib tidak dimodelkan; order di uji ini sekitar Rp100.000.
- Bila fee Ajaib yang sebenarnya diketahui, hasil dihitung ulang sebagai analisis sensitivitas. Hasil resmi tidak
  diubah.

## 6. Strategi keputusan `risk_overlay_v1` (usulan)

Prinsip:

- Pada T0 setiap aset dibeli Rp100.000. Setelah itu keputusan default adalah HOLD.
- Keluar atau masuk lagi hanya bila beberapa syarat dari timeframe 1d dan 4h terpenuhi bersamaan. Tidak ada keputusan
  dari satu indikator atau satu candle.
- Setiap aset punya kantong sendiri: hasil jual BTC hanya dipakai untuk membeli BTC lagi.
  - Tidak ada perpindahan alokasi antar-aset.
  - Tidak ada penambahan posisi saat rugi.
  - Tanpa leverage.
- Parameter memakai nilai baku: EMA 20/50, ATR 14 (Wilder), MACD 12/26/9, fractal 2/2, dan 3 × ATR. Parameter tidak
  disetel pada data kita.

Jadwal keputusan: setiap candle 4h tutup, yaitu pukul 07:00, 11:00, 15:00, 19:00, 23:00, dan 03:00 WIB. Per aset per
jadwal ada satu keputusan:
- `hold`;
- `exit`;
- `enter`;
- `skip` (data tidak cukup).

5 aset × 6 jadwal × 30 hari = 900 keputusan.

Definisi, hanya dari candle yang sudah tutup sebelum t:

- **Tren di satu timeframe:**
  - naik: close > EMA50 dan EMA20 > EMA50;
  - turun: close < EMA50 dan EMA20 < EMA50;
  - selain itu netral.
- **Swing low 4h:** low yang lebih rendah dari 2 candle sebelum dan 2 candle sesudahnya, terkonfirmasi 2 candle kemudian.
  Swing high 4h sebaliknya.
- **Indikator 4h:** histogram MACD dan ATR14.
- **Rasio volume 4h:** volume candle terakhir / median volume 20 candle sebelumnya.

| Aksi | Syarat (semua harus terpenuhi) | Batasan |
|---|---|---|
| Keluar X1 (tren patah) | tren 1d turun; tren 4h turun; close 4h di bawah swing low terakhir; histogram MACD 4h < 0 | ≥ 24 jam sejak masuk terakhir (T0 dihitung masuk) |
| Keluar X2 (pengaman) | close 4h ≤ close 4h tertinggi sejak masuk − 3 × ATR14 4h; tren 4h turun | - |
| Masuk lagi N | tren 1d tidak turun; tren 4h naik; close 4h di atas swing high terakhir; histogram MACD 4h > 0; rasio volume ≥ 1 | ≥ 24 jam sejak keluar; paling banyak 1 kali masuk per aset per 24 jam |

- X2 mirip Chandelier Exit (3 × ATR dari titik tertinggi).
- Batas 24 jam dihitung dari waktu keputusan, jadi lepas di keputusan 4 jam ke-6. Close tertinggi sejak masuk
  dihitung dari candle 4 jam yang tutup setelah fill pembelian.
- Keluar menjual seluruh kantong aset itu; masuk memakai seluruh kas kantong itu.
- Setiap keputusan menyimpan kode alasan: syarat mana yang terpenuhi dan mana yang tidak. Contoh: `hold` dengan
  `X1 3/4 (MACD 4h masih positif)`. Jadi keputusan "hampir keluar tetapi menahan" juga bisa dinilai.
- Risiko awal untuk R/R: saat masuk, jarak ke (swing low 4h − 0,5 × ATR) dicatat sebagai 1R. Ini angka laporan, bukan
  order stop.

Sebelum T0, aturan ini dijalankan pada data 12 bulan (backtest, §13). Hasilnya diberi label backtest, termasuk bila lebih
buruk dari ditahan. Bila hasil itu membuat Anda tidak mau memakainya, aturan boleh direvisi satu kali sebelum
dibekukan. Kedua versi dicatat.

Pembanding opsional `signal_v1`: aturan sinyal v1 yang sudah ada dijalankan sebagai akun terpisah. Akun ini mulai dengan
kas Rp100.000 per aset, membeli saat BELI, dan menjual saat JUAL. Akun ini mengisi "performa per strategi" dengan biaya
kerja kecil.

## 7. Data yang disimpan di setiap keputusan

| Kelompok | Isi | Timeframe |
|---|---|---|
| Harga | close, perubahan 24 jam dan 7 hari | - |
| Tren | EMA 20/50/200, SMA 20/50/200, status tren | 5m, 15m, 1h, 4h, 1d |
| Momentum | RSI14, MACD 12/26/9 | 1h, 4h, 1d |
| Volatilitas | ATR14 (rupiah dan %), lebar Bollinger 20/2, %b | 1h, 4h, 1d |
| Struktur | swing high/low terakhir, pola HH/HL/LH/LL, support/resistance terdekat | 1h, 4h, 1d |
| Volume | rasio terhadap median 20 candle, skor anomali detektor #3 | 1h, 4h |
| Pola candle | 7 pola dengan hasil cek konteks | 15m, 1h, 4h, 1d |
| Likuiditas | spread dan kedalaman ±1% dari order book terakhir | - |
| Kurs dan pembanding | USDT/IDR, harga Indodax (IDX), selisih IDX vs BUSD | - |
| Asal data | waktu tutup candle terakhir yang dipakai (`data_cutoff`); hash input 4h dan 1d (yang menentukan keputusan) dan hash semua timeframe; hash kode | - |

Ringkasan multi-timeframe menyebut penyebab bila timeframe berbeda arah. Contoh: "1d turun, 1h naik: pantulan jangka
pendek dalam tren turun."

Pola candle:
- Pola dicatat bila bentuknya cocok:
  - 6 pola memakai definisi TA-Lib;
  - Pin Bar memakai definisi sendiri: sumbu ≥ 2/3 rentang, badan ≤ 1/3 rentang, dan rentang ≥ ATR.
- Setiap pola mendapat 5 cek konteks:
  - posisi dalam tren;
  - konfirmasi volume (rasio ≥ 1,2);
  - dekat support atau resistance (≤ 0,5 × ATR);
  - timeframe (5m dan 15m dinilai lemah);
  - volatilitas (rentang ≥ 0,5 × ATR).
- Pola tidak dipakai oleh `risk_overlay_v1`. Hasilnya disimpan di kolom `features` setiap keputusan dan dinilai.

## 8. Modul observasi

| Modul | Isi | Cara dinilai |
|---|---|---|
| Berita | Sumber: CoinDesk, Cointelegraph, Decrypt, Federal Reserve, SEC, Bank Indonesia, GDELT. Setiap item punya judul, sumber, waktu terbit, kategori (9 kategori brief), aset terkait, potensi dampak, tingkat kepercayaan, dan status verifikasi | Presisi pada 50–100 judul yang Anda beri label; reaksi harga 4 jam setelah berita berdampak tinggi |
| Sentimen | Fear & Greed harian (Alternative.me, sumber dicantumkan): perubahan 1 dan 7 hari, beda arah dengan harga 7 hari. Volume percakapan Bluesky per aset | Dilaporkan apa adanya; tidak pernah menjadi dasar tunggal |
| Risiko | ATR, volatilitas 30 hari, drawdown, konsentrasi, korelasi 30 hari, likuiditas, perubahan tren, risiko berita, kondisi ekstrem, skenario §8.1 | Dibandingkan dengan kejadian sesudahnya |
| Alert pasar penting | Detektor #2/#3 yang ada | Hari 8–14: presisi alert terhadap gerak harga sesudahnya. Dikirim penuh hanya setelah lolos ambang |

Aturan berita:
- Nama tokoh atau perusahaan saja (misalnya "Elon Musk" atau "Nvidia") tidak membuat berita relevan. Berita relevan bila:
  - menyebut aset atau kripto secara langsung, atau
  - masuk kategori makro yang ditetapkan: suku bunga, inflasi, kebijakan bank sentral, regulasi kripto.
- Terverifikasi berarti berasal dari sumber resmi, atau dimuat ≥ 2 sumber independen dalam 24 jam.
- Duplikat dikenali dari URL kanonik dan kemiripan judul.

### 8.1 Skenario risiko

Skenario dihitung harian untuk portofolio utama, dalam rupiah, dengan biaya keluar.

| Skenario | Cara |
|---|---|
| Harga turun 10/20/30% | per aset sesuai beta terhadap BTC (90 hari) |
| Harga naik 10/20% | sama |
| Volatilitas naik 2× | jarak stop X2 dan slippage dikali 2 |
| Volume turun 50% | slippage dikali 2 |
| Berita negatif | median reaksi 24 jam setelah berita negatif berdampak tinggi di data kita; bila sampel < 10, ditandai asumsi |
| Sentimen ekstrem | sebaran return 7 hari BTC saat Fear & Greed ≤ 10 atau ≥ 90, dari histori sejak 2018 |

Untuk setiap skenario dihitung nilai bila keluar sekarang dan nilai bila tetap memegang. Hasilnya informasi di laporan.
Keputusan v1 tetap mengikuti §6.

## 9. Benchmark dan metrik

Semua akun mulai T0 dengan Rp500.000, memakai aturan fill dan biaya yang sama.

| Akun | Isi |
|---|---|
| `utama` | `risk_overlay_v1` |
| `bh_ew5` | Rp100.000 per aset terpilih, ditahan. Sama dengan posisi awal `utama`, jadi selisihnya adalah nilai keputusan |
| `bh_btc`, `bh_eth`, `bh_sol`, `bh_bnb`, `bh_xrp` | Rp500.000 ke satu aset, ditahan |
| `kas` | Rp500.000 tunai, tanpa bunga |
| `signal_v1` (opsional) | aturan sinyal v1, mulai tunai |

Nilai setiap akun dicatat tiap jam: nilai pasar dan nilai likuidasi (setelah biaya jual). Perbandingan akhir memakai
nilai likuidasi untuk semua akun.

| Metrik | Definisi |
|---|---|
| Total return, laba/rugi bersih | nilai likuidasi akhir / Rp500.000 − 1; nilai likuidasi akhir − Rp500.000 |
| Transaksi | jumlah fill; round trip = masuk sampai keluar per kantong |
| Win rate, rata-rata untung dan rugi, profit factor | per round trip yang sudah ditutup, bersih biaya; profit factor = Σ untung / \|Σ rugi\| |
| Maximum drawdown | dari nilai pasar per jam, juga dari nilai likuidasi |
| Sharpe | return harian pada 00:00 UTC, rf 0, dikali √365; hanya bila ada ≥ 20 return harian; dengan interval bootstrap |
| Fee, pajak, slippage | jumlah rupiah dari semua fill |
| R/R | laba/rugi round trip dibagi 1R |
| Per aset | kantong di `utama` vs kantong yang sama di `bh_ew5` |
| Per strategi | `utama` vs `signal_v1` vs benchmark |
| Keluar vs tetap memegang | untuk setiap keluar: perubahan harga +24 jam, +72 jam, +7 hari, dan sampai akhir uji |
| Disiplin transaksi | whipsaw (keluar lalu masuk lagi di harga lebih tinggi dalam 72 jam), biaya per kantong, keputusan "hampir" |
| Cakupan keputusan | keputusan yang diproses tepat waktu dibagi jadwal |

Metrik diuji terhadap acuan (TA-Lib `SHARPE`, nilai empyrical-reloaded) dan contoh hitung tangan.

## 10. Kriteria status kesiapan

Kriteria dibekukan bersama konfigurasi. Keuntungan bukan syarat.

Syarat wajib. Bila satu gagal, status NOT READY.

| Syarat | Isi |
|---|---|
| H1 Akuntansi | replay semua fill menghasilkan kas, kuantitas, dan nilai yang sama persis; property test lulus |
| H2 Keputusan bisa diulang | 100% keputusan, termasuk HOLD, dihitung ulang dari data tersimpan dengan aksi dan hash input yang sama |
| H3 Tanpa look-ahead | semua `data_cutoff` ≤ waktu keputusan, dan semua fill sesudah keputusan; uji pemotongan data lulus |
| H4 Data | candle 1m untuk 5 aset dan `USDTIDR` lengkap ≥ 99,5% menit; tidak ada keputusan dari data basi |
| H5 Konsisten setelah restart | semua uji pemulihan lulus tanpa transaksi hilang atau ganda |
| H6 Telegram | 0 pesan ganda; laporan harian terkirim ≥ 28 dari 30 hari, dan sisanya tercatat sebagai insiden |
| H7 Keamanan | tidak ada API key exchange atau endpoint order; pemindaian rahasia bersih |

Syarat bukti. Bila satu gagal, status INSUFFICIENT EVIDENCE.
- Periode penuh 30 hari.
- Cakupan keputusan ≥ 95%.
- Tidak ada gangguan tunggal lebih dari 24 jam.

Syarat mutu:
- Semua lulus: READY FOR LIMITED MANUAL REVIEW.
- Ada yang gagal atau tidak terukur: CONDITIONALLY READY FOR FURTHER PAPER TESTING.

| Syarat | Isi |
|---|---|
| Q1 Risiko | drawdown `utama` ≤ drawdown `bh_ew5` + 2 poin persen |
| Q2 Biaya | biaya transaksi strategi (di luar pembelian awal dan nilai likuidasi akhir) ≤ 1% modal (Rp5.000, kira-kira 5 round trip satu kantong); tidak ada kantong dengan lebih dari 4 transaksi |
| Q3 Analisis teknikal | indikator dan pola lulus uji acuan; 20 keputusan acak diperiksa ulang dari data mentah dan sesuai aturan |
| Q4 Berita | presisi label dampak ≥ 70% pada set berlabel Anda |
| Q5 Alert penting | presisi dan jumlah per hari terukur; 0 alert ganda untuk satu pergerakan |
| Q6 Tinjauan pengguna | Anda meninjau contoh laporan dan keputusan, lalu setuju |

READY FOR LIMITED MANUAL REVIEW berarti laporan layak Anda tinjau sebagai bahan keputusan manual. Status itu bukan izin
memakai uang sungguhan secara otomatis.

## 11. Telegram selama uji

| Pesan | Kapan | Isi | Kategori brief |
|---|---|---|---|
| Kesehatan sistem | 07:00 WIB (sudah ada) | service, data, backup, ditambah cakupan keputusan, data basi, dan laporan yang gagal terkirim | E |
| Laporan harian | 07:05 WIB | Briefing pasar: 5 aset, tren 5m–1d, Fear & Greed, paling banyak 3 berita terverifikasi, 3 risiko utama. Paper trading: nilai, P/L, alokasi, keputusan 24 jam dengan alasan, posisi terhadap benchmark | A, C, D |
| Transaksi paper | saat terjadi; antara 23:00 dan 06:00 ditahan sampai 06:00 | aksi, alasan, harga, biaya | D |
| Laporan mingguan | Minggu 19:00 WIB | metrik, benchmark, drawdown, kualitas data | C, D |
| Gangguan | saat terjadi, satu pesan per kejadian ditambah pesan pulih | sumber data, database, service `paper`, keputusan terlambat | E |
| Alert pasar penting | seperti sekarang sampai dinilai di hari 8–14 | | B |
| `/paper` | atas permintaan | ringkasan akun simulasi dan benchmark | C, D |

- Perubahan perilaku yang ada (keputusan 7): digest berita tiap 15 menit (24–96 pesan per hari) dihentikan.
  - Service `news` tetap jalan tanpa mengambil atau mengirim apa pun (`NEWS_DIGEST_ENABLED=false`). Nilai `true` di
    `.env` menyalakannya lagi.
  - Berita masuk laporan harian.
  - Pesan berita langsung hanya untuk berita terverifikasi berdampak tinggi, setelah modul berita lolos penilaian.
- Setiap pesan paper trading berlabel "SIMULASI, bukan uang sungguhan".

## 12. Tabel dan jejak audit

Migrasi `0012_paper_trading` berisi tabel biasa: masuk dump harian dan tanpa retensi.

| Tabel | Kolom utama |
|---|---|
| `paper_runs` | `code`, `kind` (`forward` / `backtest`), `status`, `capital_idr`, `t0`, `t_end`, `config`, `config_sha256`, `code_sha256` |
| `paper_events` | jejak audit: dibuat, pemilihan aset, dibekukan, mulai, perubahan kode yang disetujui, insiden, fill dibatalkan, pemeriksaan harian, ditutup |
| `paper_universe_sources` | respons mentah setiap sumber pemilihan aset beserta SHA-256-nya; hasil pemilihan disimpan di `paper_runs.config` |
| `paper_accounts` | `run_id`, `code`, `kind` (`strategy` / `benchmark`), strategi, kas awal per kantong (`sleeves`) |
| `paper_decisions` | akun, aset, waktu keputusan, waktu diproses, aksi, kode alasan, fitur (jsonb), `data_cutoff`, hash input, hash kode; unik per (akun, aset, waktu keputusan) |
| `paper_fills` | keputusan, sisi, waktu fill, harga USDT, USDT/IDR, harga tengah dan harga fill dalam rupiah, kuantitas, nilai bruto, fee, pajak, slippage, kas sesudahnya; kunci idempotensi unik |
| `paper_equity` | akun, jam, kas, nilai per aset, nilai pasar, nilai likuidasi |

- `paper_decisions`, `paper_fills`, `paper_equity`, `paper_events`, dan `paper_universe_sources` hanya bisa
  ditambah. Role aplikasi tidak punya hak `UPDATE` atau `DELETE` pada tabel itu (diuji).
- Posisi dan kas selalu bisa dihitung ulang dari `paper_fills`. Pemeriksaan harian membandingkannya dengan
  `paper_equity`.
- Keputusan dan fill memakai kunci unik, jadi pemrosesan ulang setelah restart tidak menggandakan apa pun. Polanya sama
  dengan `signal_runner` dan ledger M2.
- Berita dan sentimen memakai tabel yang sudah dirancang untuk M9
  ([`DATABASE_DESIGN.md` §7](../upgrade/DATABASE_DESIGN.md#7-berita-komunitas-llm)): `news_sources`, `news_items`, dan
  `community_metrics` (Fear & Greed dan Bluesky). Tabel itu dipindah ke migrasi `0013`.

## 13. Validasi data dan bias

| Risiko | Penanganan |
|---|---|
| Look-ahead | fitur hanya dari candle yang tutup ≤ t; fill setelah keputusan diproses; uji pemotongan data: keputusan dari data yang dipotong di t harus sama dengan keputusan dari data penuh |
| Data leakage | candle yang belum tutup tidak pernah dipakai; Fear & Greed hari D baru dipakai setelah terbit (≥ 01:00 UTC); berita dipakai sejak `first_seen_at`, bukan `published_at` |
| Survivorship | forward: aset dipilih dari data T0 saja. Backtest 12 bulan memakai 5 aset yang dipilih sekarang, jadi hasilnya bias ke atas; ini dicatat di laporan |
| Timestamp | UTC di database, WIB hanya di tampilan; `close_time` = open + durasi − 1 ms |
| Biaya | sama untuk semua akun dan backtest |
| Backtest vs forward | `kind` berbeda dan laporan terpisah; backtest diberi label di setiap tampilan |

Test otomatis:
- property test kas:
  - kas akhir = kas awal − Σ beli + Σ jual;
  - kas dan kuantitas tidak pernah negatif;
  - nilai = kas + Σ kuantitas × harga;
- benchmark ditahan sama dengan rumus tertutup;
- metrik sama dengan acuan;
- uji pemotongan data;
- restart di tengah fill;
- catch-up setelah mati 12 jam;
- E2E dengan Telegram tiruan.

## 14. Keamanan

- Konektor hanya memanggil endpoint publik `GET`. Sumber baru (CoinGecko, Alternative.me, GDELT, RSS resmi, Bluesky)
  tidak butuh key. Tidak ada API key exchange yang diminta atau disimpan.
- Nama sumber dicantumkan di pesan sesuai syarat penyedia (CoinGecko, Alternative.me, GDELT).
- Masih terbuka dari sebelumnya:
  - rotasi key Gemini;
  - pencabutan token GitHub lama;
  - token bot produksi yang pernah terkirim lewat chat.

## 15. Keputusan yang dibutuhkan

| # | Keputusan | Usulan |
|---|---|---|
| 1 | Pengambil keputusan simulasi | `risk_overlay_v1` (§6); aturan sinyal v1 hanya sebagai pembanding |
| 2 | Berita dan sentimen | mode observasi selama 30 hari, tidak memengaruhi keputusan |
| 3 | Mesin dan waktu mulai | laptop produksi; T0 pukul 07:00 WIB setelah deploy yang memuat engine lulus uji asap; paling cepat Sabtu 19 Des 2026, selesai Senin 18 Jan 2027 |
| 4 | Pemilihan aset | prosedur §4 di laptop; hasil data dipakai walaupun berbeda dari BTC/ETH/SOL/BNB/XRP |
| 5 | Harga simulasi | Binance USDT × USDT/IDR (BUSD); Indodax sebagai pembanding |
| 6 | Biaya | `ajaib_assumed_v1`; fee Ajaib asli hanya untuk analisis sensitivitas |
| 7 | Telegram | jadwal §11; digest berita 15 menit dihentikan |
| 8 | Kriteria status | §10 |
| 9 | Prioritas | uji paper trading didahulukan; M4 (orchestrator) ditunda, kecuali bagian pengendali kebisingan |
| 10 | Uji pemulihan di laptop | hari 22–29, dijadwalkan bersama Anda: restart, database dan Redis mati 2 menit, reboot |
| 11 | Label berita | Anda memberi label 50–100 judul (sekitar 30 menit) untuk Q4; tanpa itu Q4 ditulis "tidak terukur" |

# Menjalankan uji paper trading 30 hari

Semua langkah dijalankan di laptop produksi, dari folder repository. Semua transaksi adalah simulasi dengan uang
virtual: sistem tidak terhubung ke API order dan tidak memakai API key exchange. Rancangan:
[`BLUEPRINT.md`](BLUEPRINT.md). Jadwal: [`IMPLEMENTATION_PLAN.md`](IMPLEMENTATION_PLAN.md). Tahap observasi S6
(berita dan Fear & Greed) dan S7 (risiko) di-deploy selama uji, sebelum hari ke-7
([§6](#6-deploy-s6s7-sebelum-hari-ke-7)).

Perintah `docker compose run --rm --no-deps -T paper python -m app.cli ...` di bawah disingkat `paper-cli ...`.
Perintah berita memakai service `news` dan disingkat `news-cli ...`. Buat singkatannya sekali di shell:

```bash
paper-cli() { docker compose run --rm --no-deps -T paper python -m app.cli "$@"; }
news-cli() { docker compose run --rm --no-deps -T news python -m app.cli "$@"; }
```

## 1. Sebelum mulai (hari 0)

1. Deploy versi yang memuat paper trading ([`DEPLOYMENT.md`](../DEPLOYMENT.md#memperbarui-ke-versi-baru)). Lalu cek:
   - `docker compose ps paper` menampilkan `healthy`;
   - versi skema `0012_paper_trading`:
     `docker compose exec -T timescaledb psql -U postgres -d crypto_intel -t -c "SELECT version_num FROM alembic_version"`;
   - `bash infrastructure/scripts/market-status.sh` menampilkan sumber `binance.fx` (kurs USDT/IDR) dengan umur di
     bawah 2 menit.

   Sejak deploy ini digest berita tiap 15 menit tidak dikirim lagi (keputusan 7). Service `news` tetap `healthy`.
   Untuk menyalakannya lagi: `NEWS_DIGEST_ENABLED=true` di `.env`, lalu `docker compose up -d news`. Sejak deploy
   S6/S7 ([§6](#6-deploy-s6s7-sebelum-hari-ke-7)) service yang sama menyimpan berita untuk laporan harian.
2. Buat run. T0 harus jam tutup candle 4 jam dalam UTC; 00:00 UTC sama dengan 07:00 WIB:

   ```bash
   paper-cli paper-create --t0 2026-12-19T00:00:00Z
   ```

3. Pilih aset, sekitar 24 jam sebelum T0. CoinGecko tanpa key dibatasi sekitar 5 permintaan per menit, jadi perintah
   ini butuh beberapa menit. Key Demo gratis boleh diisi sebagai `PAPER_COINGECKO_API_KEY` di `.env`.

   ```bash
   paper-cli paper-select
   ```

   Bila sumber gagal, tidak ada yang disimpan; ulangi beberapa menit kemudian. Bila hasilnya bukan BTC, ETH, SOL, BNB,
   dan XRP:
   1. tambahkan aset baru ke `config/watchlist.yaml`;
   2. `docker compose run --rm migrate`, lalu `docker compose restart ingestor analysis`;
   3. tunggu sampai histori candle terisi (cek dengan `market-status.sh`).
4. Bekukan konfigurasi dan kode:

   ```bash
   paper-cli paper-freeze
   ```

   Simpan dua hash yang dicetak (konfigurasi dan kode). Keduanya juga ada di `paper_runs` dan di pesan "Paper trading
   dimulai".
5. Service `paper` berjalan sejak deploy. Pada T0 ia membuat akun, membeli Rp100.000 per aset untuk akun `utama` dan
   `bh_ew5`, membeli benchmark, lalu mengirim pesan "Paper trading dimulai".

## 2. Selama uji

| Yang Anda terima | Kapan |
|---|---|
| Laporan harian paper trading. Sejak deploy S6/S7 juga berisi berita terverifikasi, Fear & Greed, dan risiko utama ([§7](#7-berita-sentimen-dan-risiko-di-laporan-harian)) | 07:05 WIB |
| Transaksi simulasi akun `utama` | saat terjadi; antara 23:00 dan 06:00 WIB ditahan sampai 06:00 |
| Laporan mingguan | Minggu 19:00 WIB |
| Insiden paper trading | saat terjadi, satu pesan per kejadian |
| `/paper` | kapan saja dari Telegram |

Pemeriksaan ulang otomatis berjalan setiap hari pukul 06:30 WIB. Bila ada yang gagal, Anda menerima satu pesan insiden.
Pemeriksaan yang sama bisa dijalankan kapan saja:

```bash
paper-cli paper-status
paper-cli paper-check      # keluar dengan kode 1 bila ada masalah; rinciannya JSON
```

Sejak deploy S6/S7, service `paper` juga menyimpan observasi risiko setiap hari pukul 06:45 WIB, dan service `news`
menyimpan berita serta Fear & Greed. Keduanya tidak mengirim pesan sendiri; isinya muncul di laporan 07:05.

Aturan selama uji:

- Jangan mengubah 11 modul yang dibekukan (`RunConfig.frozen_modules`): `config.py`, `accounts.py`, `prices.py`,
  `features.py`, `strategy.py`, dan `engine.py` di `backend/app/paper`, serta `indicators.py`, `structure.py`,
  `patterns.py`, `bars.py`, dan `paper.py` di `backend/app/ta`. Engine menghitung hash file itu. Bila hash berbeda dari
  yang dibekukan, engine berhenti mengambil keputusan dan mengirim satu insiden "frozen_hash_mismatch".
- Perubahan yang memang perlu dicatat secara terbuka setelah deploy:

  ```bash
  paper-cli paper-accept-code --reason "alasan perubahan" --approved-by "Edwin"
  ```

  Perubahan berlaku sejak saat itu. Keputusan lama tetap menyimpan hash kode yang dipakainya.
- Deploy fitur lain, misalnya berita, laporan, atau bot, boleh. Hash kode paper trading tidak berubah karenanya.
  Kode M4–M11 tidak menyentuh 11 modul itu; `backend/tests/unit/test_frozen_code_guard.py` mengunci hash kode
  `d5fac447…`. Selain S6 dan S7, fitur M4–M11 tetap mati selama uji ([§6](#6-deploy-s6s7-sebelum-hari-ke-7)).
- Uji pemulihan di hari 22–29 dijadwalkan bersama ([`IMPLEMENTATION_PLAN.md` §4](IMPLEMENTATION_PLAN.md#4-uji-pemulihan)).

## 3. Hari 30

Engine menutup run otomatis pada T0 + 30 hari, setelah nilai semua akun pada jam itu tercatat, lalu mengirim pesan
penutupan. Laporan akhir dibuat dari database:

```bash
paper-cli paper-report --labels - < labels.csv > docs/paper-trading/PAPER_TRADING_30_DAY_FINAL_REPORT.md
```

Angka di laporan dihasilkan kode. Bagian analisis dilengkapi berdasarkan angka itu, dan status kesiapan ditentukan
oleh kriteria di [`BLUEPRINT.md` §10](BLUEPRINT.md#10-kriteria-status-kesiapan).

Bagian 8 (risiko), 10 (berita), 11 (sentimen), dan kriteria Q5 (alert penting) diisi dari observasi S6/S7 yang
tersimpan. `--labels` membaca `labels.csv` yang sudah Anda isi ([§8](#8-label-berita-untuk-q4); `-` berarti stdin)
dan mengukur Q4 dengan skor yang sama seperti `news-label-score`. Tanpa `--labels`, Q4 tertulis "tidak terukur".

## 4. Bila ada masalah

| Gejala | Tindakan |
|---|---|
| Insiden `markets_missing` saat T0 | market aset atau USDT/IDR belum ada. Cek watchlist dan ingestor; run mulai sendiri begitu market tersedia, dengan keputusan pertama ditandai terlambat |
| Insiden `fill_cancelled` | harga menit fill tidak tersedia dalam 60 menit. Cek sumber `binance.ws` dan `binance.fx` |
| Insiden `daily_check_failed` | jalankan `paper-cli paper-check` dan lihat kode masalahnya |
| Laptop mati beberapa jam | tidak ada tindakan. Keputusan yang terlewat ditandai `skip` (superseded), keputusan terbaru diproses dengan harga saat diproses |
| Uji harus diulang | `paper-cli paper-abort --reason "..."`. Data lama tetap tersimpan; buat run baru dengan T0 yang belum lewat |
| Laporan menulis "Berita terverifikasi 24 jam: belum tersedia (modul berita belum berjalan)." | tidak ada sumber berita yang diambil dalam 24 jam. Cek `docker compose logs --tail 100 news` dan kolom `last_status` di `news_sources` (§6 langkah 4) |
| Laporan menulis "Risiko utama: belum tersedia (belum ada laporan risiko hari ini)." | observasi 06:45 hari itu belum tersimpan. Cek `docker compose logs --tail 100 paper`, lalu `paper-cli paper-observe --kind risk` (§7) |

## 5. Backtest

Backtest memakai kode strategi yang sama pada candle tersimpan. Hasilnya diberi label BACKTEST dan tidak masuk tabel
uji forward:

```bash
paper-cli paper-backtest --start 2025-12-01 --end 2026-12-01 --currency IDR > backtest.md
```

Mode `IDR` butuh histori USDT/IDR (Binance `USDTIDR` tersedia sejak 29 Nov 2025). Tanpa itu pakai `--currency USDT`.

## 6. Deploy S6/S7 (sebelum hari ke-7)

S6 harus aktif sebelum hari ke-7 (Jum 25 Des 2026) dan S7 sebelum hari ke-8 (Sab 26 Des). Target deploy: **Rabu
23 Des 2026 sekitar 13:00 WIB**. Jam itu di luar jam keputusan (candle 4 jam tutup pukul 03:00, 07:00, 11:00, 15:00,
19:00, dan 23:00 WIB) dan jauh dari langkah pagi (06:30, 06:45, 07:05).

Kode sudah di-push 17 Des 2026 (`611a432`), sebelum T0, jadi deploy lebih baik dilakukan **sebelum T0**: paling
lambat Jum 18 Des, sebelum
langkah §1 (`paper-create`, `paper-select`, `paper-freeze`). Hash kode beku tetap `d5fac447…`, dan uji 30 hari berjalan
tanpa deploy di tengahnya. Langkah 2–4 di bawah sama; cek hash di langkah 4 dilakukan setelah `paper-freeze`.

1. ~~Pengguna memberi izin commit dan push kode M4–M11 dan S6/S7~~ Diberikan; di-push 17 Des 2026 (`611a432`).
   Masih menunggu: pengguna mengonfirmasi bahwa deploy ini membawa semua kode sekaligus, termasuk perbaikan alert pasar ([`HANDOFF.md` §7.1](../HANDOFF.md#71-keputusan-yang-menunggu-anda)).
2. Di laptop: `git pull --ff-only`, lalu `bash infrastructure/scripts/deploy.sh` pada jam itu, atau jadwalkan dengan
   `bash infrastructure/scripts/schedule-deploy.sh "2026-12-23 13:00"`
   ([`DEPLOYMENT.md`](../DEPLOYMENT.md#memperbarui-ke-versi-baru)). Selama menunggu jadwal, jangan jalankan
   `docker compose up`, `build`, atau `run`, termasuk `paper-cli`. Deploy membawa migrasi `0013`–`0019`; `migrate`
   membuat backup pra-migrasi lebih dulu.
3. Pastikan saklar di `.env` sesuai tabel di bawah. Mengubah saklar: ubah `.env`, lalu
   `docker compose up -d <service>`. Kode paper trading yang dibekukan tidak tersentuh.
4. Cek setelah deploy:
   - versi skema `0019_intel` (perintah di §1);
   - `docker compose ps news paper` menampilkan `healthy`;
   - `paper-cli paper-status`: hash kode sama dengan yang dibekukan, tanpa insiden `frozen_hash_mismatch`;
   - setiap sumber berita yang aktif sudah diambil:

     ```bash
     docker compose exec -T timescaledb psql -U postgres -d crypto_intel -c \
       "SELECT code, last_status, consecutive_failures, last_fetch_at FROM news_sources WHERE enabled ORDER BY code"
     ```

     `last_status` sebaiknya `200` atau `304`. Nilai `http:<kode>`, `rejected:<alasan>`, atau `error:<jenis>` berarti
     sumber itu gagal; CoinDesk, Cointelegraph, dan Decrypt baru pertama kali dicoba dari laptop.
5. Isi histori Fear & Greed sekali. Skenario sentimen ekstrem S7 memakai histori sejak 1 Feb 2018:

   ```bash
   news-cli fng-backfill
   ```

6. Keesokan paginya: observasi risiko tersimpan pukul 06:45 WIB, dan laporan 07:05 memuat baris berita, Fear & Greed,
   dan risiko utama ([§7](#7-berita-sentimen-dan-risiko-di-laporan-harian)).

| Saklar (`.env`) | Nilai selama uji | Service | Isi |
|---|---|---|---|
| `INTEL_ENABLED` | `true` | `news` | S6: menyimpan berita (RSS, GDELT, siaran pers Bank Indonesia) dan Fear & Greed untuk laporan 07:05. Tidak mengirim pesan |
| (tanpa saklar) | aktif | `paper` | S7: observasi risiko harian pukul `PAPER_OBSERVE_TIME` (default `06:45`) |
| `INTEL_JETSTREAM_ENABLED` | `false` | `news` | Bluesky; bandwidth di jaringan laptop belum diukur |
| `INTEL_LLM_ENABLED` | `false` | `news` | label berita dengan Gemini; key Gemini harus dirotasi dulu |
| `NOTIFY_ORCHESTRATOR_ENABLED` | `false` | `notifier` | orchestrator M4; `false` memakai jalur pengiriman lama |
| `NOTIFY_PUSH_KINDS` | kosong | `notifier` | jenis pesan baru yang boleh dikirim; kosong berarti hanya disimpan |
| `ALERT_ORCHESTRATOR_MODE` | `off` | `analysis` | alert pasar lewat orchestrator (M4b) |
| `TA_ENABLED` | `false` | `analysis` | mesin TA M5 (shadow) |
| `RESEARCH_OUTCOMES_ENABLED` | `false` | `analysis` | outcome live sinyal M6 |
| `RISK_ENABLED` | `false` | `analysis` | agen risiko M7 untuk portofolio nyata |
| `OPPORTUNITY_ENABLED` | `false` | `analysis` | scanner peluang M8 |
| `UNIVERSE_ENABLED` | `false` | `ingestor`, `analysis`, `bot` | universe, reload watchlist, dan `/watchlist` (M8) |
| `BOT_NL_LLM_FALLBACK` | `false` | `bot` | Gemini untuk kalimat bebas (M11) |

Selama orchestrator mati, request jenis pesan baru (misalnya berita penting dari S6/M9) disimpan di `notifications`
dengan status `suppressed` dan tidak pernah dikirim. Jadwal menyalakan fitur lain setelah deploy ini:
[`HANDOFF.md` §6](../HANDOFF.md#6-pekerjaan-berikutnya-uji-paper-trading-30-hari-dan-saklar-m4m11).

## 7. Berita, sentimen, dan risiko di laporan harian

Baris tambahan di laporan 07:05:

```
Berita terverifikasi 24 jam (maks. 3 · {n} terverifikasi dari {m} relevan)
• [{dampak}] {judul} · {sumber 1} + {sumber 2} · {HH:MM} WIB · {aset}
Fear & Greed: {nilai}/100 ({kelas}) · 7 hari lalu {nilai} · sumber Alternative.me
Percakapan Bluesky 24 jam: belum tersedia

Risiko utama (akun simulasi utama · 06:45 WIB)
1. {risiko} {aset}: {nilai} ({tinggi | sedang | rendah})
Skenario −20% (beta ke BTC): jika keluar {Rp} · jika tahan {Rp} · biaya asumsi ajaib_assumed_v1
```

Contoh baris risiko: `1. Konsentrasi BTC: 41,2% (tinggi)`. Bagian yang datanya belum ada ditulis dalam satu baris,
misalnya "Fear & Greed: belum tersedia" atau "Risiko utama: belum tersedia (belum ada laporan risiko hari ini)."

Berita:

- Hanya berita relevan yang terverifikasi: dari sumber resmi, atau dimuat ≥ 2 pemilik media berbeda dalam 24 jam.
  Paling banyak 3 cerita, diurutkan menurut dampak lalu yang terbaru. Satu cerita dari banyak media dihitung sekali.
- Dampak dinilai aturan v1 tanpa LLM: sangat negatif, negatif, netral, positif, sangat positif, atau belum pasti.
  Kategori dan aturannya: [`ARCHITECTURE.md`](../ARCHITECTURE.md#berita-s6-m9-service-news).
- Nama tokoh atau perusahaan saja tidak membuat berita relevan ([`BLUEPRINT.md` §8](BLUEPRINT.md#8-modul-observasi)).

Fear & Greed: nilai hari terakhir yang sudah terbit (paling cepat 1 jam setelah 00:00 UTC) dan nilai 7 hari
sebelumnya, dari Alternative.me. Bluesky tertulis "belum tersedia" selama `INTEL_JETSTREAM_ENABLED=false`.

Risiko utama dihitung untuk akun simulasi `utama` dari data yang sudah tutup pada 06:45 WIB:

| Risiko | Tinggi | Sedang |
|---|---|---|
| Kondisi pasar ekstrem: Fear & Greed ≤ 10 atau ≥ 90, atau persentil ATR% harian 90 hari ≥ 95 | terpenuhi | – |
| Berita negatif terverifikasi tentang aset run dalam 24 jam | sangat negatif | negatif |
| Drawdown `utama` dikurangi drawdown `bh_ew5` | ≥ 2 pp | ≥ 1 pp |
| Likuiditas: nilai posisi terhadap median depth 1% (7 hari) | ≥ 20% | ≥ 5% |
| Konsentrasi: kantong terbesar terhadap nilai akun | ≥ 40% | ≥ 30% |
| Volatilitas: persentil ATR% harian 90 hari | ≥ 95 | ≥ 90 |
| Rugi skenario −20% (nilai keluar dibanding nilai likuidasi sekarang) | ≤ −15% | ≤ −8% |

Tiga risiko teratas ditampilkan, diurutkan menurut level lalu urutan tabel di atas. Skenario harga turun 10/20/30%,
naik 10/20%, volatilitas 2×, volume −50%, berita negatif, dan sentimen ekstrem disimpan untuk laporan akhir
([`BLUEPRINT.md` §8.1](BLUEPRINT.md#81-skenario-risiko)). Beta 90 hari terhadap BTC; bila datanya kurang dari 20 hari,
beta 1 dipakai dan diberi label asumsi. Skenario berita negatif memakai −5% berlabel asumsi selama sampel reaksi
harga kurang dari 10.

Kualitas alert pasar (Q5) disimpan setiap hari di hari 8–14 (26 Des 2026 – 1 Jan 2027): presisi per jenis,
severity, dan status, dengan interval Wilson 95%, alert per hari, dan jumlah alert ganda. Alert benar bila dalam 4 jam
setelah diputuskan harga bergerak searah ≥ 1 × ATR14(1h).

Observasi ditulis sekali per tanggal WIB ke `paper_observations` (hanya tambah). Bila langkah 06:45 terlewat seharian,
isi dengan:

```bash
paper-cli paper-observe --kind risk                       # hari ini (WIB)
paper-cli paper-observe --kind risk --date 2026-12-24     # tanggal tertentu
paper-cli paper-observe --kind alert_quality --date 2026-12-27
```

Perintah ini membangun observasi dari data yang tersimpan sampai 06:45 WIB tanggal itu, lalu mencetak "stored" atau
"already stored, unchanged". Kode keluar 1 bila saat itu belum tiba atau sebelum T0. Tanggal sebelum deploy S6 juga
bisa diisi; risiko berita hari itu tercatat tidak diketahui.

## 8. Label berita untuk Q4

Kriteria Q4 butuh label dari Anda untuk 50–100 judul berita (sekitar 30 menit). Kerjakan setelah S6 mengumpulkan
berita beberapa hari, dan sebelum laporan akhir (18 Jan 2027).

1. Ekspor sampel. Container read-only, jadi CSV ditulis ke stdout dan disimpan di host lewat `>` (catatan jumlah
   baris tampil di stderr):

   ```bash
   docker compose run --rm --no-deps -T news python -m app.cli news-label-export --since 2026-12-19 --n 100 > labels.csv
   ```

   Kolom CSV: `item_id`, `first_seen_at_wib`, `source`, `title`, `url`, `label_impact`, `label_relevant`. Label aturan
   tidak ditampilkan supaya tidak memengaruhi Anda. Sampel diambil merata per kelas dampak (seed tetap 20261219), jadi
   kelas yang jarang tetap muncul.
2. Isi `label_impact` dengan salah satu dari `VERY_NEGATIVE`, `NEGATIVE`, `NEUTRAL`, `POSITIVE`, `VERY_POSITIVE`, atau
   `UNCERTAIN` (penulisan seperti `very negative` juga diterima), dan `label_relevant` dengan penilaian Anda apakah
   berita itu relevan. Baris yang dikosongkan dilewati.
3. Hitung skor:

   ```bash
   docker compose run --rm --no-deps -T news python -m app.cli news-label-score - < labels.csv
   ```

   Output: jumlah baris, akurasi, presisi dan recall per kelas, matriks kebingungan, dan setiap salah kelas VERY_*.
   Q4 lulus bila akurasi ≥ 70%. Target Phase 6 juga meminta 0 salah kelas VERY_*. `label_relevant` belum dinilai.

9 kategori berita masih usulan dan perlu Anda konfirmasi: `rates_central_banks`, `inflation_macro_data`,
`regulation_enforcement`, `geopolitics_sanctions`, `exchange_operations`, `security_exploits`,
`etf_institutional_adoption`, `equities_global_risk`, `crypto_asset_specific`.

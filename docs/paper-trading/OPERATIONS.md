# Menjalankan uji paper trading 30 hari

Semua langkah dijalankan di laptop produksi, dari folder repository. Semua transaksi adalah simulasi dengan uang
virtual: sistem tidak terhubung ke API order dan tidak memakai API key exchange. Rancangan:
[`BLUEPRINT.md`](BLUEPRINT.md). Jadwal: [`IMPLEMENTATION_PLAN.md`](IMPLEMENTATION_PLAN.md).

Perintah `docker compose run --rm --no-deps -T paper python -m app.cli ...` di bawah disingkat `paper-cli ...`.
Buat singkatannya sekali di shell:

```bash
paper-cli() { docker compose run --rm --no-deps -T paper python -m app.cli "$@"; }
```

## 1. Sebelum mulai (hari 0)

1. Deploy versi yang memuat paper trading ([`DEPLOYMENT.md`](../DEPLOYMENT.md#memperbarui-ke-versi-baru)). Lalu cek:
   - `docker compose ps paper` menampilkan `healthy`;
   - versi skema `0012_paper_trading`:
     `docker compose exec -T timescaledb psql -U postgres -d crypto_intel -t -c "SELECT version_num FROM alembic_version"`;
   - `bash infrastructure/scripts/market-status.sh` menampilkan sumber `binance.fx` (kurs USDT/IDR) dengan umur di
     bawah 2 menit.

   Sejak deploy ini digest berita tiap 15 menit tidak dikirim lagi (keputusan 7). Service `news` tetap `healthy`.
   Untuk menyalakannya lagi: `NEWS_DIGEST_ENABLED=true` di `.env`, lalu `docker compose up -d news`.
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
| Laporan harian paper trading | 07:05 WIB |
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
- Uji pemulihan di hari 22–29 dijadwalkan bersama ([`IMPLEMENTATION_PLAN.md` §4](IMPLEMENTATION_PLAN.md#4-uji-pemulihan)).

## 3. Hari 30

Engine menutup run otomatis pada T0 + 30 hari, setelah nilai semua akun pada jam itu tercatat, lalu mengirim pesan
penutupan. Laporan akhir dibuat dari database:

```bash
paper-cli paper-report > docs/paper-trading/PAPER_TRADING_30_DAY_FINAL_REPORT.md
```

Angka di laporan dihasilkan kode. Bagian analisis dilengkapi berdasarkan angka itu, dan status kesiapan ditentukan
oleh kriteria di [`BLUEPRINT.md` §10](BLUEPRINT.md#10-kriteria-status-kesiapan).

## 4. Bila ada masalah

| Gejala | Tindakan |
|---|---|
| Insiden `markets_missing` saat T0 | market aset atau USDT/IDR belum ada. Cek watchlist dan ingestor; run mulai sendiri begitu market tersedia, dengan keputusan pertama ditandai terlambat |
| Insiden `fill_cancelled` | harga menit fill tidak tersedia dalam 60 menit. Cek sumber `binance.ws` dan `binance.fx` |
| Insiden `daily_check_failed` | jalankan `paper-cli paper-check` dan lihat kode masalahnya |
| Laptop mati beberapa jam | tidak ada tindakan. Keputusan yang terlewat ditandai `skip` (superseded), keputusan terbaru diproses dengan harga saat diproses |
| Uji harus diulang | `paper-cli paper-abort --reason "..."`. Data lama tetap tersimpan; buat run baru dengan T0 yang belum lewat |

## 5. Backtest

Backtest memakai kode strategi yang sama pada candle tersimpan. Hasilnya diberi label BACKTEST dan tidak masuk tabel
uji forward:

```bash
paper-cli paper-backtest --start 2025-12-01 --end 2026-12-01 --currency IDR > backtest.md
```

Mode `IDR` butuh histori USDT/IDR (Binance `USDTIDR` tersedia sejak 29 Nov 2025). Tanpa itu pakai `--currency USDT`.

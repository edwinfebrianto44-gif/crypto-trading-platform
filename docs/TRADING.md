# Modul order Indodax

Memasang order spot sungguhan di Indodax lewat Trade API V2. **Mati secara default**, dan belum dipakai oleh
service atau strategi mana pun: satu perintah CLI menghasilkan paling banyak satu order.

## Jangan di-deploy sebelum uji paper trading selesai

Uji `ptv-20261214` selesai 13 Jan 2027 19:00 WIB. Syarat H7 melarang API key exchange dan endpoint order selama
uji. Kode ini ada di `master`, jadi `deploy.sh` sebelum waktu itu akan membawanya ke stack yang diuji. Selain itu
modul menolak order sungguhan sebelum `TRADING_LIVE_NOT_BEFORE` (default 13 Jan 2027 19:00 WIB). Sebelas file yang
dibekukan tidak diubah.

## Perintah

| Perintah (`python -m app.cli ...`) | Fungsi |
|---|---|
| `trade-order buy BTC --idr 20000` | Simulasi dengan harga nyata; butuh `TRADING_MODE=dry_run` atau `live` |
| `trade-order buy BTC --idr 20000 --live` | **Uang sungguhan**; butuh `TRADING_MODE=live` dan API key |
| `trade-order sell BTC [--quantity N] [--live]` | Menjual posisi yang dibeli modul ini (default semuanya) |
| `trade-status` | Mode, status berhenti, posisi, order terakhir. Lokal, tanpa key |
| `trade-reconcile` | Menyelesaikan order sungguhan yang belum jelas: membatalkan sisa, mencatat fill |
| `trade-halt` / `trade-resume` | Tombol darurat: tidak ada order baru sampai `trade-resume`. Posisi tidak dijual |

Exit code `trade-order`: 0 selesai, 1 ditolak, 2 konfigurasi salah, 3 hasil belum pasti (jalankan `trade-reconcile`).

## Batas

| Variabel | Default | Arti |
|---|---|---|
| `TRADING_MODE` | `off` | `off`, `dry_run`, atau `live` |
| `TRADING_STATE_DIR` | `/var/lib/crypto-intel/trading` | Jurnal `orders.sqlite3` dan file `HALT`; harus persisten |
| `TRADING_ASSETS` | `BTC,ETH,BNB,XRP,SOL` | Aset yang boleh diperdagangkan |
| `TRADING_MAX_ORDER_IDR` | `25000` | Nilai satu pembelian, termasuk fee |
| `TRADING_MAX_EXPOSURE_IDR` | `100000` | Modal di semua posisi terbuka |
| `TRADING_MAX_DAILY_LOSS_IDR` | `10000` | Rugi terealisasi hari ini (WIB) ditambah rugi posisi terbuka |
| `TRADING_MAX_BUYS_PER_DAY` | `3` | Jumlah pembelian per hari WIB |
| `TRADING_MAX_SLIPPAGE_PCT` | `0.3` | Jarak harga limit dari ask/bid |
| `TRADING_MAX_SPREAD_PCT` | `0.5` | Spread terbesar |
| `INDODAX_API_KEY`, `INDODAX_API_SECRET` | kosong | Key V2 dengan izin baca dan Spot Trading |

Batas nilai, jumlah, dan rugi hanya menahan pembelian, supaya posisi selalu bisa dijual. Batas rugi menghentikan
pembelian baru; **modul ini tidak punya stop-loss** dan tidak menjual sendiri.

## Cara kerja

- Order berupa limit yang langsung bisa terisi. Sisa yang tidak terisi dalam 20 detik dibatalkan.
- Order ditulis ke jurnal sebelum dikirim, dan tidak pernah dikirim ulang. Bila jawabannya tidak pasti, order
  dicari dengan client order ID, dan order baru ditolak sampai statusnya jelas.
- Fill dan biaya diambil dari riwayat trade exchange, bukan dari perkiraan.
- Key yang bisa withdraw ditolak. Client tidak punya fungsi withdraw.
- `trade-reconcile` hanya bisa menyelesaikan otomatis order yang berumur kurang dari 24 jam (batas riwayat trade).

## Belum ada

- Uji dengan API Indodax sungguhan: format jawaban mengikuti dokumen resmi dan baru diuji dengan exchange tiruan.
- Sambungan ke strategi, konfirmasi Telegram, stop-loss, dan service di `compose.yaml`.
- Strategi yang terbukti untung. Uji paper menilai keandalan sistem dan memakai asumsi biaya Ajaib.

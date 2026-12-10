# Portofolio: mencatat transaksi lewat Telegram

Bot mencatat pembelian dan penjualan yang Anda lakukan sendiri di Ajaib, menghitung posisi per aset, dan
menilainya dengan harga IDR. Ini milestone M2 (ledger) dan M3 (harga dan valuasi) dari
[`IMPLEMENTATION_PLAN.md`](upgrade/IMPLEMENTATION_PLAN.md). Bot tidak pernah mengeksekusi transaksi.
Rancangan lengkap: [`TELEGRAM_COMMAND_DESIGN.md`](upgrade/TELEGRAM_COMMAND_DESIGN.md) §4–7 dan
[`DATABASE_DESIGN.md`](upgrade/DATABASE_DESIGN.md) §2–5.

## Perintah

| Perintah | Contoh | Hasil |
|---|---|---|
| `/beli ASET MODAL [qty=] [harga=] [fee=] [waktu=] [catatan=]` | `/beli BTC 10000` | Pembelian dicatat. Bila jumlah aset belum diisi, bot bertanya |
| `/jual ASET JUMLAH\|PERSEN\|semua [terima=] [harga=] [fee=] [waktu=]` | `/jual BTC 50% terima=6000` | Penjualan dicatat, P/L terealisasi dihitung |
| `/lengkapi ID [qty=] [harga=] [fee=] [terima=]` | `/lengkapi 12 qty=0,00000667` | Mengisi kolom yang masih kosong |
| `/hapus_transaksi ID` | `/hapus_transaksi 12` | Void setelah konfirmasi; transaksi tetap tersimpan sebagai jejak |
| `/riwayat [ASET] [jumlah]` | `/riwayat BTC 20` | Transaksi terakhir dengan ID |
| `/modal` | | Modal terbuka per aset, uang keluar dan masuk |
| `/portfolio` | | Posisi dengan nilai pasar, P/L belum terealisasi, perkiraan "jika dijual sekarang" |
| `/profit` | | P/L terealisasi dan belum terealisasi per aset |
| `/detail ASET` | `/detail BTC` | Posisi, nilai per referensi harga, titik impas, 5 transaksi terakhir, catatan terakhir |
| `/catat ASET teks` | `/catat BTC tetap hold sampai support 1,45 M` | Catatan atau keputusan disimpan |

Tambahkan `sim` di perintah mana pun untuk portofolio latihan, misalnya `/beli BTC 10000 sim`. Portofolio
`utama` (transaksi nyata) dan `simulasi` tidak pernah tercampur.

- `MODAL` adalah seluruh uang yang keluar dari saldo, fee sudah termasuk. `terima=` adalah seluruh uang yang
  masuk setelah fee dan pajak. Karena itu P/L terealisasi tidak butuh rincian fee.
- `qty=` adalah jumlah aset dari rincian order di Ajaib. `harga=` adalah harga eksekusi per unit.
- `waktu=` (WIB): `14:05`, `09/12_14:05`, `09/12/2026_14:05`, `kemarin@20:00`. Tanggal harus disertai jam, dan
  "hari ini" atau "kemarin" dihitung dari saat pesan Anda dikirim. Tanpa `waktu=`, tanggal
  transaksi adalah jam pesan Anda dikirim, juga bila bot baru membacanya belakangan.
- `catatan=` mengambil sisa baris, jadi taruh di akhir.

## Cara angka dibaca

| Ditulis | Dibaca |
|---|---|
| `10000`, `10.000`, `Rp10.000`, `10rb`, `10k` | Rp10.000 |
| `1,5jt`, `1.5jt` | Rp1.500.000 |
| `1,45 M` | Rp1.450.000.000 |
| `1.234.567,89` | Rp1.234.567,89 |
| `0,00012` atau `0.00012` (jumlah aset) | 0,00012 |
| `50%`, `50 persen`, `setengah` | 50% posisi |
| `semua`, `seluruh`, `all` | seluruh posisi |

Angka yang bisa dibaca dua cara tidak ditebak. Bot bertanya, misalnya `1.5` sebagai modal ("Rp1,5 atau
Rp1.500.000?"), `500` sebagai modal (di bawah Rp1.000), atau `1.234` sebagai jumlah aset.

## Tombol dan pertanyaan

- Perintah slash langsung dicatat. Balasannya punya tombol **↩️ Batalkan** selama 10 menit, yang mem-void
  transaksi itu.
- Kalimat bebas, misalnya "Saya membeli BTC Rp10.000" atau "beli eth 25rb di harga 52jt", tidak pernah langsung
  dicatat. Bot menulis tafsirannya dengan tombol **✅ Konfirmasi** dan **❌ Batal**, berlaku 10 menit.
- `/beli` tanpa `qty=` membuka satu pertanyaan: angka berikutnya yang Anda kirim dianggap jumlah aset, misalnya
  `0,00000667`. Tombol **Lewati** menutup pertanyaan itu. Perintah slash lain juga menutupnya, dengan
  pemberitahuan. Pertanyaan berlaku 1 jam.
- Tombol yang ditekan dua kali, atau setelah kedaluwarsa, tidak mengubah apa pun.

## Perhitungan

Metode rata-rata tertimbang per aset dan per portofolio:

- Beli: jumlah dan modal terbuka bertambah.
- Jual sebagian: modal yang keluar = modal terbuka × bagian yang dijual. P/L terealisasi = uang diterima − modal
  yang keluar.
- Jual persen atau semua tetap memberi P/L yang tepat walaupun jumlah aset tidak pernah diisi, selama modal
  setiap pembelian diketahui.
- Penjualan yang melebihi saldo tercatat, penjualan tanpa posisi, atau penjualan per jumlah saat jumlah posisi
  belum diketahui, ditolak dan tidak disimpan.
- Nilai yang belum diketahui ditulis "belum diketahui" atau "menunggu input". Bila hanya modal dan harga yang
  diisi, jumlah aset diperkirakan dari `modal / harga` dan diberi label "perkiraan"; transaksi tetap belum
  lengkap sampai jumlah asli diisi.

Posisi di `portfolio_positions` selalu dihitung ulang dari semua transaksi aset itu, dalam transaksi database
yang sama dengan setiap perubahan. Transaksi bertanggal mundur cukup diurutkan ulang.

## Nilai pasar (M3)

`/portfolio`, `/profit`, dan `/detail` menilai posisi terbuka dengan dua referensi harga IDR:

| Referensi | Sumber | Umur biasa |
|---|---|---|
| `IDX` | Indodax `<ASET>IDR`, close candle 1m terbaru (ingestor mengambilnya tiap menit) | 1–2 menit |
| `BUSD` | Binance `<ASET>USDT` (mid order book terbaru, atau close 1m) × kurs USDT/IDR | beberapa detik |

- Kurs USDT/IDR diambil dari Binance `USDTIDR` (book ticker, tanpa API key) saat ada perintah yang
  membutuhkannya, paling sering sekali per menit, lalu disimpan di `fx_rates`. Bila Binance tidak bisa
  dihubungi, kurs tersimpan yang berumur kurang dari 6 jam dipakai dengan umurnya; bila tidak ada, `BUSD`
  tidak tersedia.
- Referensi utama: `IDX` bila umurnya paling lama 180 detik, lalu `BUSD` bila segar. Bila keduanya basi, yang
  terbaru tetap dipakai dan ditulis "basi, umur …". Aset tanpa harga ditulis "harga tidak tersedia".
- Nilai = jumlah × harga referensi utama. P/L belum terealisasi = nilai − modal terbuka. Posisi yang jumlahnya
  belum diisi tidak dinilai ("nilai belum bisa dihitung").
- "Jika dijual sekarang" memakai asumsi biaya Ajaib, selalu diberi label asumsi: nilai × (1 − slippage 0,10%)
  × (1 − fee 0,30% − PPh 0,21%) − modal. Titik impas = modal / (jumlah × faktor yang sama).
- Selisih `IDX` vs `BUSD` ditampilkan dalam persen bila keduanya ada.
- Setiap harga yang dipakai disimpan di `portfolio_price_history` (dengan waktu di sumber dan umurnya), dan
  setiap perintah menyimpan satu `portfolio_snapshots`. Laporan bisa dihitung ulang dari data itu.

Di PC dev, koneksi TLS ke Indodax dicegat firewall jaringan, jadi hanya `BUSD` yang tersedia. Di laptop
produksi ingestor sudah mengambil candle Indodax, jadi keduanya tersedia.

## Keamanan data

- Ledger hanya bertambah. Koreksi = void (`/hapus_transaksi` atau tombol Batalkan), lalu catat ulang.
  `/lengkapi` hanya boleh mengisi kolom kosong, dan setiap pengisian disimpan di `portfolio_notes` (jenis
  `revision`) dengan nilai lama dan baru.
- Pesan yang sama tidak pernah tercatat dua kali. Kunci transaksi adalah `tg:<chat>:<nomor pesan>` (atau
  `pa:<ID tombol>` untuk kalimat yang dikonfirmasi). Perubahan dan balasannya disimpan dalam satu transaksi
  database; bila bot mati di tengah jalan, update yang datang lagi mendapat balasan yang sama tanpa mengulang
  perubahan.
- Data tombol hanya berisi ID acak, bukan isi transaksi.
- Semua tabel portofolio adalah tabel biasa (bukan hypertable, tanpa retensi) dan masuk backup harian.
  **Sebelum transaksi pertama**, ambil backup penuh: `bash infrastructure/scripts/backup-now.sh full`. Deploy
  lewat `deploy.sh` juga membuat dump penuh sebelum mengganti versi.

## Tabel (migrasi `0010` dan `0011`)

| Tabel | Isi |
|---|---|
| `portfolios` | `utama` (nyata) dan `simulasi`, dibuat oleh migrasi |
| `portfolio_transactions` | Satu baris per beli/jual: modal atau uang diterima, jumlah, harga, fee, waktu, status (`complete` / `incomplete` / `voided`), sumber (`command` / `pattern`), kunci idempotensi |
| `portfolio_positions` | Posisi per aset, dihitung ulang dari ledger |
| `portfolio_notes` | Catatan `/catat` dan riwayat `/lengkapi` |
| `pending_actions` | Tombol dan pertanyaan yang menunggu jawaban, dengan masa berlaku |
| `fx_rates` (migrasi `0011`) | Kurs USDT/IDR yang diambil untuk valuasi |
| `portfolio_price_history` (`0011`) | Harga yang dipakai setiap valuasi |
| `portfolio_snapshots` (`0011`) | Ringkasan nilai portofolio setiap kali dinilai |

## Selisih dengan rancangan

- Kunci idempotensi memakai nomor pesan (`tg:<chat>:<message_id>`), bukan `update_id`, karena Telegram memulai
  ulang `update_id` setelah seminggu sepi ([`BOT.md`](BOT.md)).
- Alias aset ada di kode (`app/portfolio/parser.py`), belum di `config/asset_aliases.yaml`. Simbol yang tidak
  dikenal tetap dicatat dengan peringatan "harga referensi tidak tersedia".
- "Saya menjual sebagian BTC" dijawab dengan contoh perintah lengkap, tanpa percakapan bertahap.
- Fallback Gemini untuk kalimat bebas tidak ada (keputusan: mati).
- Valuasi (M3) belum memakai pasangan IDR Binance (`BIDR`), Indodax `ticker_all`, maupun JISDOR. `fx_rates`
  adalah tabel biasa, bukan hypertable. Snapshot hanya dibuat saat ada perintah, belum per jam atau harian.
  `/detail` belum berisi risiko dan konteks teknikal (M7).
